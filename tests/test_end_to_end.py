"""End-to-end smoke test: one patient through the whole clinic.

Every other test file exercises a service in isolation. This one walks a real
visit end to end - registration, consultation, vitals, prescription, invoice,
payment, FEFO dispensing, double-entry ledger and the tamper-evident audit
chain - so a change that breaks the *seams* between modules gets caught.

Money note: invoice line items are in paisa; ``record_payment`` takes rupees.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

OWNER_USERNAME = "dr.noor"
OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"


def _future(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# the full visit
# ---------------------------------------------------------------------------


def test_a_complete_patient_visit_balances_end_to_end(clinic):
    ctx = clinic.context

    # -- 1. registration ---------------------------------------------------
    patient_id = ctx.patients.register({
        "first_name": "Ayesha", "last_name": "Bibi", "gender": "female",
        "dob": "1988-03-14", "cnic": "17301-2345678-4", "phone": "03007654321",
    })
    assert patient_id > 0
    # The owner holds patients.view_sensitive, so the default view is plaintext.
    assert ctx.patients.detail(patient_id)["cnic"] == "17301-2345678-4"
    # Asking for the masked view keeps only the last four digits.
    masked = ctx.patients.detail(patient_id, with_secrets=False)["cnic"]
    assert masked == "*****-*******-6784"
    assert "17301" not in masked
    # ...and the stored value really is ciphertext, not the plaintext we passed in
    stored = clinic.db.get("patients", patient_id)
    assert stored["cnic_enc"] != "17301-2345678-4"
    assert stored["cnic_last4"] == "6784"

    # -- 2. consultation ---------------------------------------------------
    encounter_id = ctx.encounters.open_encounter({
        "patient_id": patient_id, "encounter_type": "OPD",
        "chief_complaint": "Fever and sore throat for three days",
        "diagnosis_text": "Acute pharyngitis", "fee_paisa": 150000,
    })
    assert encounter_id > 0

    # -- 3. vitals, with an abnormal reading flagged -----------------------
    vitals_id = ctx.vitals.record({
        "encounter_id": encounter_id, "temperature_c": "39.4", "pulse": 104,
        "bp_systolic": 118, "bp_diastolic": 76, "weight_kg": "62.5",
    })
    assert vitals_id > 0
    latest = ctx.vitals.latest_for_patient(patient_id)
    assert float(latest["temperature_c"]) == pytest.approx(39.4)
    assert ctx.vitals.flags(latest), "a 39.4C temperature must be flagged"

    # -- 4. prescription ---------------------------------------------------
    rx_id = ctx.prescriptions.issue(
        {"patient_id": patient_id, "encounter_id": encounter_id,
         "diagnosis": "Acute pharyngitis", "instructions": "After meals"},
        [{"medicine_name": "Paracetamol 500mg", "quantity": 10,
          "dosage": "1 tablet", "frequency": "TDS", "duration_days": 5}])
    assert rx_id > 0
    assert len(ctx.prescriptions.items(rx_id)) == 1

    # -- 5. stock in, then FEFO dispense -----------------------------------
    product_id = ctx.products.create({
        "name": "Paracetamol 500mg", "category": "analgesic",
        "unit": "tablet", "purchase_price_paisa": 200,
        "sale_price_paisa": 500, "reorder_level": 20,
    })
    # Two batches, deliberately received out of expiry order.
    ctx.products.receive_stock(product_id, batch_no="B-FAR", quantity=100,
                               unit_cost="2.00", expiry=_future(400))
    ctx.products.receive_stock(product_id, batch_no="B-NEAR", quantity=100,
                               unit_cost="2.00", expiry=_future(60))
    assert ctx.products.available_qty(product_id) == 200

    dispensed = ctx.products.dispense(product_id, 10, reference="prescription",
                                      reference_id=rx_id)
    # FEFO: the batch expiring in 60 days must be consumed before the 400-day one
    assert dispensed["batches"][0]["batch_no"] == "B-NEAR"
    assert ctx.products.available_qty(product_id) == 190

    # -- 6. invoice and payment --------------------------------------------
    invoice_id = ctx.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "category": "service", "quantity": 1,
          "unit_price_paisa": 150000},
         {"description": "Paracetamol 500mg", "category": "medicine",
          "quantity": 10, "unit_price_paisa": 500}],
        discount_pct=0, tax_pct=0)

    invoice = ctx.invoices.detail(invoice_id)
    # 1500.00 + (10 x 5.00) = Rs 1550.00 -> 155000 paisa
    assert invoice["grand_total_paisa"] == 155000
    assert invoice["balance_paisa"] == 155000
    assert invoice["status"] == "unpaid"

    # record_payment takes RUPEES, not paisa
    ctx.invoices.record_payment(invoice_id, 1550, method="cash", txn_ref="SMOKE-1")
    invoice = ctx.invoices.detail(invoice_id)
    assert invoice["paid_paisa"] == 155000
    assert invoice["balance_paisa"] == 0
    assert invoice["status"] == "paid"
    assert ctx.invoices.outstanding_for(patient_id) == []

    # -- 7. double-entry ledger stays balanced -----------------------------
    ctx.ledger.post(entry_date=date.today().isoformat(), lines=[
        ("1000", 155000, 0, "Cash received - invoice"),
        ("4000", 0, 155000, "Consultation and medicine revenue"),
    ], ref_type="invoice", ref_id=invoice_id)

    balance = ctx.ledger.verify_balance()
    assert balance["balanced"] is True, balance
    assert ctx.ledger.balance("1000") == 155000

    # -- 8. the audit chain still verifies ---------------------------------
    chain = clinic.audit.verify_chain()
    assert chain["intact"] is True, chain
    assert chain["broken_at_id"] is None
    assert chain["entries_without_hash"] == 0
    assert chain["checked"] > 0

    # -- 9. reports agree with the transactions ----------------------------
    from shifa.core.timeutil import today

    daily = ctx.invoices.daily_summary(today())
    assert daily["billed_paisa"] == 155000
    assert daily["collected_paisa"] == 155000


def test_the_visit_leaves_a_consistent_trace(clinic):
    """The same visit seen from the audit side."""
    ctx = clinic.context
    patient_id = ctx.patients.register({
        "first_name": "Bilal", "last_name": "Khan", "gender": "male",
        "dob": "1975-11-02", "cnic": "17301-9999999-1", "phone": "03012345678",
    })
    encounter_id = ctx.encounters.open_encounter(
        {"patient_id": patient_id, "encounter_type": "OPD",
         "chief_complaint": "Follow-up"})
    ctx.encounters.complete(encounter_id, {"plan": "Review in two weeks"})

    encounters = ctx.encounters.for_patient(patient_id)
    assert len(encounters) == 1
    assert encounters[0]["status"] == "completed"

    chain = clinic.audit.verify_chain()
    assert chain["intact"] is True, chain


def test_dispensing_more_than_available_stock_is_refused(clinic):
    ctx = clinic.context
    product_id = ctx.products.create({
        "name": "Amoxicillin 250mg", "category": "antibiotic", "unit": "capsule",
        "purchase_price_paisa": 800, "sale_price_paisa": 1500,
    })
    ctx.products.receive_stock(product_id, batch_no="B-1", quantity=5,
                               unit_cost="8.00", expiry=_future(200))

    from shifa.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        ctx.products.dispense(product_id, 50)

    # the failed dispense must not have moved any stock
    assert ctx.products.available_qty(product_id) == 5


def test_expired_stock_is_never_dispensed(clinic):
    ctx = clinic.context
    product_id = ctx.products.create({
        "name": "Ibuprofen 400mg", "category": "analgesic", "unit": "tablet",
        "purchase_price_paisa": 300, "sale_price_paisa": 700,
    })
    batch_id = ctx.products.receive_stock(product_id, batch_no="B-OLD", quantity=50,
                                          unit_cost="3.00", expiry=_future(30))
    # Backdate the batch so it is already expired; receive_stock refuses a past date.
    clinic.db.execute("UPDATE stock_batches SET expiry_date = ? WHERE id = ?",
                      (_future(-1), batch_id))

    from shifa.core.exceptions import ValidationError

    assert ctx.products.available_qty(product_id) == 0
    with pytest.raises(ValidationError):
        ctx.products.dispense(product_id, 1)
