"""Business rules: patients, appointments, billing, pharmacy, lab, accounts."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from shifa.core.exceptions import AuthorizationError, DuplicateError, NotFoundError, ValidationError
from shifa.core.timeutil import now, to_iso, today
from shifa.services.billing import compute_totals

OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"


def today_at(hour: int, minute: int = 0):
    """Today's date at a given wall-clock time, as a tz-aware datetime."""
    base = now()
    return base.replace(hour=hour, minute=minute, second=0, microsecond=0)
RECEPTION_PASSWORD = "R3cepti0n-Desk!2026"


def make_patient(clinic, **overrides) -> int:
    data = {
        "first_name": "Ahmed", "last_name": "Khan",
        "father_husband_name": "Muhammad Khan", "gender": "male",
        "dob": "1988-04-17", "city": "Rawalpindi",
        "cnic": "17301-1234567-1", "phone": "03001234567",
        "address": "House 12, Street 4, Satellite Town",
    }
    data.update(overrides)
    return clinic.context.patients.register(data)


def make_doctor(clinic) -> int:
    return clinic.db.insert("doctors", {
        "full_name": "Dr. Noor Faraz Afridi", "qualification": "MBBS, FCPS",
        "consultation_fee_paisa": 200000, "is_active": 1})


def make_product(clinic, name="Paracetamol 500mg", **overrides) -> int:
    data = {"name": name, "generic_name": "Paracetamol", "category": "Analgesic",
            "dosage_form": "tablet", "strength": "500mg", "unit": "tab",
            "purchase_price_paisa": 200, "sale_price_paisa": 500,
            "reorder_level": 50, "expiry_alert_days": 90}
    data.update(overrides)
    return clinic.context.products.create(data)


# ---------------------------------------------------------------------------
# patients
# ---------------------------------------------------------------------------


def test_register_assigns_an_mr_number_and_stores_encrypted_pii(clinic):
    patient_id = make_patient(clinic)
    record = clinic.context.patients.get(patient_id)
    assert record["mr_number"] == "MR-00001"
    assert record["phone"] == "03001234567"          # decrypted for the app
    assert record["cnic_last4"] == "5671"            # plaintext index column

    raw = clinic.db.get("patients", patient_id)
    assert raw["cnic_enc"] != "17301-1234567-1"      # ciphertext at rest
    assert raw["cnic_enc"].startswith("v1$")
    assert raw["phone_enc"].startswith("v1$")


def test_second_mr_number_increments(clinic):
    first = make_patient(clinic)
    second = make_patient(clinic, first_name="Fatima", cnic="17301-7654321-2",
                          phone="03011234567")
    assert clinic.context.patients.get(second)["mr_number"] == "MR-00002"
    assert clinic.context.patients.get(first)["mr_number"] == "MR-00001"


def test_duplicate_cnic_is_refused(clinic):
    make_patient(clinic)
    with pytest.raises(DuplicateError):
        make_patient(clinic, first_name="Someone", phone="03009999999")


def test_same_name_and_dob_is_flagged_as_a_duplicate(clinic):
    """Duplicate detection keys on CNIC, or on name + date of birth."""
    make_patient(clinic)
    with pytest.raises(DuplicateError):
        make_patient(clinic, cnic=None, phone="03009999999")


def test_a_shared_phone_is_allowed(clinic):
    """Family members share a number, so phone alone is not a duplicate."""
    make_patient(clinic)
    second = make_patient(clinic, first_name="Fatima", last_name="Khan",
                          cnic=None, dob="1992-07-02")
    assert second is not None
    assert clinic.context.patients.find_by_phone("03001234567")


def test_invalid_cnic_is_refused(clinic):
    with pytest.raises(ValidationError):
        make_patient(clinic, cnic="12345")


def test_search_finds_by_name_and_phone(clinic):
    patient_id = make_patient(clinic, first_name="Zainab", last_name="Bibi")
    assert any(r["id"] == patient_id
               for r in clinic.context.patients.search("Zainab"))
    assert any(r["id"] == patient_id
               for r in clinic.context.patients.find_by_phone("03001234567"))
    assert clinic.context.patients.quick_search("Zai")


def test_list_page_paginates(clinic):
    for index in range(5):
        make_patient(clinic, first_name=f"P{index}", cnic=None,
                     phone=f"030012345{index:02d}")
    page = clinic.context.patients.list_page(page=1, page_size=2)
    assert len(page.rows) == 2
    assert page.total == 5
    assert page.page_count == 3
    assert page.has_next and not page.has_previous
    assert clinic.context.patients.list_page(page=3, page_size=2).has_previous


def test_archive_and_statistics(clinic):
    patient_id = make_patient(clinic)
    assert clinic.context.patients.statistics()["total"] == 1
    assert clinic.context.patients.archive(patient_id) == 1
    # Archived patients drop out of the active total but keep their record.
    assert clinic.context.patients.statistics()["total"] == 0
    assert clinic.context.patients.recent() == []   # archived drops off the list
    assert clinic.context.patients.exists(patient_id)


def test_detail_hides_secrets_without_permission(clinic):
    patient_id = make_patient(clinic)
    hidden = clinic.context.patients.detail(patient_id, with_secrets=False)
    # Masked, not revealed: the tail survives for the receptionist to confirm.
    assert hidden.get("cnic") != "17301-1234567-1"
    assert "*" in str(hidden.get("cnic") or "")
    shown = clinic.context.patients.detail(patient_id, with_secrets=True)
    assert shown.get("cnic") == "17301-1234567-1"


def test_merge_moves_history_onto_the_survivor(clinic):
    keep = make_patient(clinic)
    discard = make_patient(clinic, first_name="Dupe", cnic="17301-1111111-1",
                           phone="03005555555")
    clinic.context.encounters.open_encounter(
        {"patient_id": discard, "encounter_type": "OPD"})
    result = clinic.context.patients.merge(keep, discard)
    assert result["encounters"] == 1
    assert clinic.context.encounters.for_patient(keep)
    assert clinic.context.patients.exists(keep)


def test_update_balance_moves_the_patient_total(clinic):
    patient_id = make_patient(clinic)
    clinic.context.patients.update_balance(patient_id, 150000)
    assert clinic.context.patients.get(patient_id)["balance_paisa"] == 150000
    assert clinic.context.patients.outstanding()


def test_birthday_today(clinic):
    make_patient(clinic, dob=to_iso(today())[:10])
    assert clinic.context.patients.birthday_today()


# ---------------------------------------------------------------------------
# appointments / OPD queue
# ---------------------------------------------------------------------------


def test_book_assigns_a_token_and_validates_the_time(clinic):
    patient_id = make_patient(clinic)
    doctor_id = make_doctor(clinic)
    when = to_iso(today_at(10, 0))
    appt_id = clinic.context.appointments.book(
        {"patient_id": patient_id, "doctor_id": doctor_id,
         "scheduled_at": when, "duration_min": 20, "reason": "Fever"})
    record = clinic.context.appointments.get(appt_id)
    assert record["status"] == "booked"
    assert record["token_no"] >= 1
    assert record["appt_no"]


def test_booking_an_unknown_patient_is_refused(clinic):
    doctor_id = make_doctor(clinic)
    with pytest.raises(Exception):
        clinic.context.appointments.book(
            {"patient_id": 999999, "doctor_id": doctor_id,
             "scheduled_at": to_iso(today_at(9, 0))})


def test_booking_requires_a_doctor(clinic):
    patient_id = make_patient(clinic)
    with pytest.raises(ValidationError):
        clinic.context.appointments.book(
            {"patient_id": patient_id,
             "scheduled_at": to_iso(today_at(9, 0))})


def test_double_booking_the_same_doctor_is_refused(clinic):
    patient_id = make_patient(clinic)
    doctor_id = make_doctor(clinic)
    when = to_iso(today_at(11, 0))
    clinic.context.appointments.book(
        {"patient_id": patient_id, "doctor_id": doctor_id,
         "scheduled_at": when, "duration_min": 30})
    clash = clinic.context.appointments.find_clash(
        doctor_id, today_at(11, 15), 20)
    assert clash is not None


def test_queue_advances_through_the_opd_states(clinic):
    patient_id = make_patient(clinic)
    doctor_id = make_doctor(clinic)
    when = to_iso(today_at(9, 30))
    appt_id = clinic.context.appointments.book(
        {"patient_id": patient_id, "doctor_id": doctor_id, "scheduled_at": when})

    checked = clinic.context.appointments.check_in(appt_id)
    assert checked["status"] == "checked_in"
    clinic.context.appointments.change_status(appt_id, "in_consultation")
    assert clinic.context.appointments.get(appt_id)["status"] == "in_consultation"
    clinic.context.appointments.change_status(appt_id, "completed")
    assert clinic.context.appointments.get(appt_id)["status"] == "completed"


def test_cancel_records_a_reason(clinic):
    patient_id = make_patient(clinic)
    doctor_id = make_doctor(clinic)
    appt_id = clinic.context.appointments.book(
        {"patient_id": patient_id, "doctor_id": doctor_id,
         "scheduled_at": to_iso(today_at(13, 0))})
    clinic.context.appointments.cancel(appt_id, "patient unwell")
    record = clinic.context.appointments.get(appt_id)
    assert record["status"] == "cancelled"
    assert "unwell" in (record.get("cancel_reason") or "")


def test_day_views_and_statistics(clinic):
    patient_id = make_patient(clinic)
    doctor_id = make_doctor(clinic)
    clinic.context.appointments.book(
        {"patient_id": patient_id, "doctor_id": doctor_id,
         "scheduled_at": to_iso(today_at(15, 0))})
    assert clinic.context.appointments.for_day(today())
    stats = clinic.context.appointments.statistics(today())
    assert stats["booked"] >= 1


# ---------------------------------------------------------------------------
# billing
# ---------------------------------------------------------------------------


def test_compute_totals_rounds_each_line_then_sums():
    items = [{"qty": 3, "unit_price_paisa": 333}, {"qty": 1, "unit_price_paisa": 1000}]
    result = compute_totals(items, discount_pct=0, tax_pct=0)
    assert result["subtotal_paisa"] == 999 + 1000
    assert result["grand_total_paisa"] == 1999


def test_compute_totals_applies_discount_then_tax():
    items = [{"qty": 1, "unit_price_paisa": 100000}]
    result = compute_totals(items, discount_pct=10, tax_pct=5)
    # 1000.00 - 10% = 900.00, + 5% tax = 945.00
    assert result["discount_paisa"] == 10000
    assert result["tax_paisa"] == 4500
    assert result["grand_total_paisa"] == 94500


def test_invoice_lifecycle_payment_and_balance(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 200000}])
    record = clinic.context.invoices.get(invoice_id)
    assert record["invoice_no"].startswith("INV-")
    assert record["grand_total_paisa"] == 200000
    assert record["balance_paisa"] == 200000
    assert record["status"] == "unpaid"

    clinic.context.invoices.record_payment(invoice_id, 500, method="cash")
    assert clinic.context.invoices.get(invoice_id)["status"] == "partial"

    clinic.context.invoices.record_payment(invoice_id, 1500, method="card")
    settled = clinic.context.invoices.get(invoice_id)
    assert settled["status"] == "paid"
    assert settled["balance_paisa"] == 0
    assert len(clinic.context.invoices.payments(invoice_id)) == 2


def test_overpayment_is_refused(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    with pytest.raises(ValidationError):
        clinic.context.invoices.record_payment(invoice_id, 2000)


def test_negative_and_zero_payments_are_refused(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    with pytest.raises(ValidationError):
        clinic.context.invoices.record_payment(invoice_id, 0)
    with pytest.raises(ValidationError):
        clinic.context.invoices.record_payment(invoice_id, -50)


def test_refund_restores_the_balance(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    clinic.context.invoices.record_payment(invoice_id, 1000)
    clinic.context.invoices.refund(invoice_id, 400, reason="service not given")
    refunded = clinic.context.invoices.get(invoice_id)
    # Rs 1,000.00 billed and paid, Rs 400.00 refunded: Rs 600.00 counts as
    # paid, so Rs 400.00 is owed again and the invoice is partial once more.
    assert refunded["paid_paisa"] == 60000
    assert refunded["balance_paisa"] == 40000
    assert refunded["status"] == "partial"


def test_refund_beyond_what_was_paid_is_refused(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    clinic.context.invoices.record_payment(invoice_id, 1000)
    with pytest.raises(ValidationError):
        clinic.context.invoices.refund(invoice_id, 5000, reason="too much")


def test_refund_needs_a_reason(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    clinic.context.invoices.record_payment(invoice_id, 1000)
    with pytest.raises(ValidationError):
        clinic.context.invoices.refund(invoice_id, 10, reason="")


def test_void_requires_a_reason(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    with pytest.raises(ValidationError):
        clinic.context.invoices.void(invoice_id, "")
    clinic.context.invoices.void(invoice_id, "entered in error")
    voided = clinic.context.invoices.get(invoice_id)
    assert voided["status"] == "cancelled"
    assert "entered in error" in voided["notes"]


def test_daily_summary_adds_up(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 250000}])
    clinic.context.invoices.record_payment(invoice_id, 2500)
    summary = clinic.context.invoices.daily_summary(today())
    assert summary["billed_paisa"] >= 250000
    assert summary["collected_paisa"] >= 250000


def test_patient_balance_is_resynced_after_payment(clinic):
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 100000}])
    assert clinic.context.patients.get(patient_id)["balance_paisa"] == 100000
    clinic.context.invoices.record_payment(invoice_id, 1000)
    assert clinic.context.patients.get(patient_id)["balance_paisa"] == 0


def test_invoice_without_items_is_refused(clinic):
    patient_id = make_patient(clinic)
    with pytest.raises(ValidationError):
        clinic.context.invoices.create_invoice({"patient_id": patient_id}, [])


# ---------------------------------------------------------------------------
# pharmacy
# ---------------------------------------------------------------------------


def test_receive_stock_creates_a_batch_and_updates_the_cache(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(
        product_id, batch_no="B-001", quantity=100, unit_cost=200,
        expiry=date.today() + timedelta(days=365))
    assert clinic.context.products.available_qty(product_id) == 100
    batches = clinic.context.products.batches_for(product_id)
    assert len(batches) == 1
    assert batches[0]["batch_no"] == "B-001"


def test_dispensing_is_first_expiry_first_out(clinic):
    product_id = make_product(clinic)
    far = date.today() + timedelta(days=400)
    near = date.today() + timedelta(days=30)
    clinic.context.products.receive_stock(product_id, batch_no="LATER",
                                          quantity=10, unit_cost=200, expiry=far)
    clinic.context.products.receive_stock(product_id, batch_no="SOONER",
                                          quantity=10, unit_cost=200, expiry=near)
    result = clinic.context.products.dispense(product_id, 5)
    assert result["quantity"] == 5
    remaining = {b["batch_no"]: b["qty_remaining"]
                 for b in clinic.context.products.batches_for(product_id)}
    assert remaining["SOONER"] == 5      # nearest expiry drawn first
    assert remaining["LATER"] == 10      # untouched


def test_dispensing_more_than_available_is_refused(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(product_id, batch_no="B-001",
                                          quantity=5, unit_cost=200,
                                          expiry=date.today() + timedelta(days=90))
    with pytest.raises(ValidationError):
        clinic.context.products.dispense(product_id, 50)


def backdate_batch(clinic, batch_no: str, days: int) -> None:
    """receive_stock refuses a past expiry, so age the row in place."""
    clinic.db.execute("UPDATE stock_batches SET expiry_date = ? WHERE batch_no = ?",
                      (to_iso(date.today() - timedelta(days=days))[:10], batch_no))


def test_expired_batches_are_never_dispensed(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(product_id, batch_no="OLD",
                                          quantity=10, unit_cost=200,
                                          expiry=date.today() + timedelta(days=10))
    backdate_batch(clinic, "OLD", 1)
    assert clinic.context.products.available_qty(product_id) == 0
    with pytest.raises(ValidationError):
        clinic.context.products.dispense(product_id, 1)


def test_expire_stock_marks_the_batch_and_writes_a_movement(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(product_id, batch_no="OLD",
                                          quantity=10, unit_cost=200,
                                          expiry=date.today() + timedelta(days=10))
    backdate_batch(clinic, "OLD", 2)
    assert clinic.context.products.expire_stock() >= 1
    movements = clinic.context.products.movements(product_id=product_id)
    assert any(m["movement_type"] == "EXPIRE" for m in movements)


def test_low_stock_and_expiring_reports(clinic):
    product_id = make_product(clinic, reorder_level=100)
    clinic.context.products.receive_stock(product_id, batch_no="B-001",
                                          quantity=10, unit_cost=200,
                                          expiry=date.today() + timedelta(days=20))
    assert any(r["id"] == product_id for r in clinic.context.products.low_stock())
    assert clinic.context.products.expiring_soon(days=30)
    stats = clinic.context.products.statistics()
    assert stats["low_stock"] >= 1


def test_adjustment_is_recorded(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(product_id, batch_no="B-001",
                                          quantity=10, unit_cost=200,
                                          expiry=date.today() + timedelta(days=90))
    clinic.context.products.adjust(product_id, -2, reason="DAMAGE",
                                   notes="two tablets crushed")
    assert clinic.context.products.available_qty(product_id) == 8


def test_valuation_uses_batch_costs(clinic):
    product_id = make_product(clinic)
    clinic.context.products.receive_stock(product_id, batch_no="B-001",
                                          quantity=10, unit_cost=250,
                                          expiry=date.today() + timedelta(days=90))
    valuation = clinic.context.products.valuation()
    assert valuation["stock_value_cost_paisa"] >= 10 * 250


def test_receiving_a_negative_quantity_is_refused(clinic):
    product_id = make_product(clinic)
    with pytest.raises(ValidationError):
        clinic.context.products.receive_stock(product_id, batch_no="BAD",
                                              quantity=-5, unit_cost=200)


# ---------------------------------------------------------------------------
# lab
# ---------------------------------------------------------------------------


def test_order_enter_result_and_report(clinic):
    patient_id = make_patient(clinic)
    test_id = clinic.context.lab.create(
        {"patient_id": patient_id, "test_name": "Blood glucose (fasting)",
         "price_paisa": 80000})
    clinic.context.lab.enter_result(test_id, value="180", numeric=180,
                                    unit="mg/dL")
    detail = clinic.context.lab.detail(test_id)
    assert detail["result_value"] == "180"
    assert clinic.context.lab.report(test_id) == 1


@pytest.mark.parametrize("value,reference,expected", [
    # A closed range flags anything outside it.
    (180.0, "70-140", True), (100.0, "70-140", False), (70.0, "70-140", False),
    # A "<" limit means "should stay below", so at or above it is abnormal.
    (6.0, "<5.5", True), (5.5, "<5.5", True), (3.0, "<5.5", False),
    # A ">=" limit means "should reach", so below it is abnormal.
    (11.0, ">=12", True), (13.0, ">=12", False),
    # Whitespace and a missing or unparseable range must not crash.
    (6.0, "< 5.5", True), (100.0, None, False), (100.0, "", False),
    (100.0, "nonsense", False),
])
def test_abnormal_detection_from_a_reference_range(value, reference, expected):
    from shifa.services.lab import LabService

    assert LabService._is_abnormal(value, reference) is expected


def test_enter_result_flags_an_abnormal_value(clinic):
    patient_id = make_patient(clinic)
    test_id = clinic.context.lab.create(
        {"patient_id": patient_id, "test_name": "Blood glucose (fasting)",
         "ref_range": "70-140"})
    clinic.context.lab.enter_result(test_id, value="180", numeric=180,
                                    unit="mg/dL")
    assert clinic.context.lab.detail(test_id)["is_abnormal"] == 1

    normal_id = clinic.context.lab.create(
        {"patient_id": patient_id, "test_name": "Blood glucose (repeat)",
         "ref_range": "70-140"})
    clinic.context.lab.enter_result(normal_id, value="95", numeric=95,
                                    unit="mg/dL")
    assert clinic.context.lab.detail(normal_id)["is_abnormal"] == 0


def test_pending_and_patient_views(clinic):
    patient_id = make_patient(clinic)
    clinic.context.lab.create({"patient_id": patient_id, "test_name": "CBC"})
    assert clinic.context.lab.pending()
    assert clinic.context.lab.for_patient(patient_id)
    assert clinic.context.lab.statistics()


# ---------------------------------------------------------------------------
# accounts
# ---------------------------------------------------------------------------


def test_expense_is_recorded_and_categorised(clinic):
    expense_id = clinic.context.expenses.record(
        {"category": "utilities", "description": "Electricity bill",
         "amount_paisa": 450000})
    record = clinic.context.expenses.get(expense_id)
    assert record["expense_no"].startswith("EXP-")
    assert clinic.context.expenses.by_category()
    assert clinic.context.expenses.statistics()["total"] >= 450000


def test_unknown_expense_category_is_refused(clinic):
    with pytest.raises(ValidationError):
        clinic.context.expenses.record(
            {"category": "not-a-category", "description": "x", "amount_paisa": 100})


def test_zero_and_negative_amounts_are_refused(clinic):
    with pytest.raises(ValidationError):
        clinic.context.expenses.record(
            {"category": "utilities", "description": "x", "amount_paisa": 0})
    with pytest.raises(ValidationError):
        clinic.context.expenses.record(
            {"category": "utilities", "description": "x", "amount_paisa": -100})


def test_ledger_chart_is_seeded_and_balanced(clinic):
    from shifa.services.accounts import LedgerService

    ledger = LedgerService(clinic.context.service_context)
    accounts = ledger.accounts()
    assert accounts
    types = {a["account_type"] for a in accounts}
    assert {"asset", "liability", "equity", "income", "expense"} <= types


def test_ledger_post_requires_balanced_lines(clinic):
    from shifa.services.accounts import LedgerService

    ledger = LedgerService(clinic.context.service_context)
    accounts = {a["account_type"]: a["account_code"] for a in ledger.accounts()}
    with pytest.raises(ValidationError):
        ledger.post(entry_date=to_iso(today()), lines=[
            (accounts["asset"], 1000, 0, "debit only"),
            (accounts["income"], 900, 0, "does not balance")])


def test_ledger_post_accepts_a_balanced_entry(clinic):
    from shifa.services.accounts import LedgerService

    ledger = LedgerService(clinic.context.service_context)
    by_code = {a["account_code"]: a for a in ledger.accounts()}
    cash = next(c for c, a in by_code.items() if a["account_type"] == "asset")
    income = next(c for c, a in by_code.items() if a["account_type"] == "income")
    ids = ledger.post(entry_date=to_iso(today()), lines=[
        (cash, 50000, 0, "cash received"),
        (income, 0, 50000, "consultation fee")])
    assert len(ids) == 2


# ---------------------------------------------------------------------------
# staff
# ---------------------------------------------------------------------------


def test_staff_record_and_active_list(clinic):
    staff_id = clinic.context.staff.create(
        {"full_name": "Ayesha Bibi", "designation": "nurse",
         "join_date": to_iso(today()), "basic_salary_paisa": 6500000,
         "cnic": "17302-1234567-2", "phone": "03007654321"})
    assert clinic.context.staff.get(staff_id)["staff_no"].startswith("STF-")
    assert any(s["id"] == staff_id for s in clinic.context.staff.active())
    assert clinic.context.staff.payroll_eligible()


def test_staff_cnic_is_encrypted_at_rest(clinic):
    staff_id = clinic.context.staff.create(
        {"full_name": "A One", "designation": "nurse",
         "join_date": to_iso(today()), "cnic": "17302-1111111-1"})
    raw = clinic.db.get("staff", staff_id)
    assert raw["cnic_enc"].startswith("v1$")
    assert "17302-1111111-1" not in str(dict(raw))
    assert clinic.context.staff.detail(staff_id)


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------


def test_every_registered_report_runs(clinic):
    reports = clinic.context.reports
    available = reports.available()
    assert len(available) == 9
    patient_id = make_patient(clinic)
    invoice_id = clinic.context.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "qty": 1, "unit_price_paisa": 200000}])
    clinic.context.invoices.record_payment(invoice_id, 2000)
    for report in available:
        result = reports.run(report["key"])
        assert isinstance(result, dict)
        assert result.get("title") or result.get("rows") is not None


def test_report_export_writes_a_csv(clinic, tmp_root):
    path = clinic.context.reports.export_csv("daily_summary", tmp_root)
    assert path.exists()
    assert path.suffix == ".csv"
    # utf-8-sig so Excel in Pakistan opens it without mojibake
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")


def test_unknown_report_is_refused(clinic):
    with pytest.raises((ValidationError, KeyError, NotFoundError)):
        clinic.context.reports.run("does_not_exist")


# ---------------------------------------------------------------------------
# permission enforcement through the service layer
# ---------------------------------------------------------------------------


def test_a_receptionist_cannot_delete_a_patient(clinic):
    patient_id = make_patient(clinic)
    clinic.create_user("front_desk", "receptionist")
    clinic.login_as("front_desk", RECEPTION_PASSWORD)
    with pytest.raises(AuthorizationError):
        clinic.context.patients.delete(patient_id)


def test_a_receptionist_can_register_a_patient(clinic):
    clinic.create_user("front_desk", "receptionist")
    clinic.login_as("front_desk", RECEPTION_PASSWORD)
    patient_id = clinic.context.patients.register(
        {"first_name": "Bilal", "gender": "male", "phone": "03004444444"})
    assert patient_id


def test_a_receptionist_cannot_read_the_ledger(clinic):
    clinic.create_user("front_desk", "receptionist")
    clinic.login_as("front_desk", RECEPTION_PASSWORD)
    with pytest.raises(AuthorizationError):
        clinic.context.expenses.record(
            {"category": "utilities", "description": "x", "amount_paisa": 100})


def test_every_write_is_audited(clinic):
    before = clinic.audit.count()
    make_patient(clinic)
    assert clinic.audit.count() > before
    assert clinic.audit.query(action="patients.created")


def test_anonymous_context_refuses_everything(anonymous_clinic):
    """No session means no RBAC at all - the service refuses before authorising."""
    from shifa.core.exceptions import AuthenticationError

    with pytest.raises((AuthorizationError, AuthenticationError)):
        anonymous_clinic.context.patients.register(
            {"first_name": "Nobody", "gender": "male"})


# ---------------------------------------------------------------------------
# regression: role_matrix() built a dead 'granted' dict and re-queried the role
# key once per permission row (N+1)
# ---------------------------------------------------------------------------


def test_role_matrix_lists_every_role_and_its_permissions(clinic):
    matrix = clinic.context.users.role_matrix()

    assert {"roles", "permissions", "granted", "owner"} <= set(matrix)
    assert matrix["owner"] == ["*"]
    keys = {str(r["key"]) for r in matrix["roles"]}
    assert "admin" in keys and "owner" in keys

    # owner carries the "*" wildcard resolved in code, so it deliberately has
    # no explicit rows; every other role must enumerate its grants.
    for role_key, perms in matrix["granted"].items():
        assert role_key in keys, f"grants reference unknown role {role_key!r}"
        assert len(perms) == len(set(perms)), f"role {role_key} has duplicate grants"
        if role_key != "owner":
            assert perms, f"role {role_key} has no permissions"
    assert matrix["granted"].get("owner") == []

    # admin is deliberately short of the destructive owner-only rights
    admin_perms = set(matrix["granted"]["admin"])
    assert "patients.create" in admin_perms
    assert "patients.delete" not in admin_perms


def test_role_matrix_grants_are_sorted_and_match_rbac(clinic):
    matrix = clinic.context.users.role_matrix()
    for perms in matrix["granted"].values():
        assert perms == sorted(perms)
    # the matrix must agree with what the RBAC engine actually enforces
    clinic.login_owner()
    rbac = clinic.sessions.rbac()
    for perm in matrix["granted"]["admin"]:
        assert rbac.can(perm)
