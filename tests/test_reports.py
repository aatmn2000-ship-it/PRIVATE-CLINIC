"""Reports coverage.

Every report is a hand-written SQL aggregate over tables that other services
own, so a schema or column rename breaks them silently - the module still
imports, the UI still opens, and the number is simply wrong or the query throws
at the moment a doctor asks for it. `reports.py` was at 13% coverage.

These tests run all nine against a seeded clinic, and check the *shape* the UI
relies on (a `columns` list plus `rows`, or named totals) rather than exact
figures wherever the figure depends on today's date.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from shifa.core.exceptions import NotFoundError, ShifaError
from shifa.services.reports import REPORTS, ReportService


def _future(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


@pytest.fixture
def seeded(clinic):
    """A clinic with one billed-and-paid visit and some stock."""
    ctx = clinic.context
    patient_id = ctx.patients.register({
        "first_name": "Zara", "last_name": "Malik", "gender": "female",
        "dob": "1991-02-09", "cnic": "17301-4242424-4", "phone": "03004242424",
    })
    encounter_id = ctx.encounters.open_encounter({
        "patient_id": patient_id, "encounter_type": "OPD",
        "chief_complaint": "Cough", "diagnosis_text": "Acute bronchitis",
    })
    invoice_id = ctx.invoices.create_invoice(
        {"patient_id": patient_id},
        [{"description": "Consultation", "category": "service", "quantity": 1,
          "unit_price_paisa": 200000}],
    )
    ctx.invoices.record_payment(invoice_id, 2000, method="cash")

    product_id = ctx.products.create({
        "name": "Salbutamol Inhaler", "category": "respiratory", "unit": "unit",
        "purchase_price_paisa": 60000, "sale_price_paisa": 95000,
        "reorder_level": 5,
    })
    ctx.products.receive_stock(product_id, batch_no="B-R1", quantity=40,
                               unit_cost="600.00", expiry=_future(120))
    return {"patient_id": patient_id, "encounter_id": encounter_id,
            "invoice_id": invoice_id, "product_id": product_id}


# ---------------------------------------------------------------------------
# the registry itself
# ---------------------------------------------------------------------------


def test_every_declared_report_has_a_handler():
    missing = [key for key, *_ in REPORTS
               if not hasattr(ReportService, f"report_{key}")]
    assert missing == [], f"declared but not implemented: {missing}"


def test_every_handler_is_declared():
    implemented = {m[len("report_"):] for m in dir(ReportService)
                   if m.startswith("report_")}
    declared = {key for key, *_ in REPORTS}
    assert implemented - declared == set(), "handler exists but is not in REPORTS"


def test_available_lists_nine_reports_with_permissions():
    available = ReportService.available()
    assert len(available) == 9
    for entry in available:
        assert {"key", "title", "permission"} <= set(entry)
        assert entry["permission"], f"{entry['key']} has no permission"


def test_an_unknown_report_is_refused(clinic):
    with pytest.raises(NotFoundError):
        clinic.context.reports.run("does_not_exist")


# ---------------------------------------------------------------------------
# each report runs and returns the shape the UI expects
# ---------------------------------------------------------------------------


def test_daily_summary(clinic, seeded):
    report = clinic.context.reports.run("daily_summary")
    assert report["title"].startswith("Daily summary")
    assert report["billing"]["billed_paisa"] == 200000
    assert report["billing"]["collected_paisa"] == 200000
    assert report["patients"]["new"] >= 1


def test_revenue_report_totals_match_the_invoice(clinic, seeded):
    report = clinic.context.reports.run(
        "revenue", since=date.today() - timedelta(days=1),
        until=date.today() + timedelta(days=1))
    assert report["totals"]["billed_paisa"] >= 200000
    assert report["totals"]["collected_paisa"] >= 200000
    assert isinstance(report["rows"], list)
    assert isinstance(report["columns"], list)
    assert report["columns"], "the UI needs column headings to render the table"


def test_income_statement_balances_against_the_ledger(clinic, seeded):
    report = clinic.context.reports.run("income_statement",
                                        year=date.today().year,
                                        month=date.today().month)
    assert {"title", "period", "income_paisa", "expenses_paisa", "net_paisa",
            "margin", "expense_breakdown"} <= set(report)
    # The paid consultation is revenue for this month.
    assert report["income_paisa"] >= 200000
    assert report["expenses_paisa"] >= 0
    assert report["net_paisa"] == report["income_paisa"] - report["expenses_paisa"]
    assert report["period"] == f"{date.today().year}-{date.today().month:02d}"


def test_patient_demographics_report(clinic, seeded):
    report = clinic.context.reports.run("patients")
    assert report["total"] >= 1
    assert "by_gender" in report


def test_top_diagnoses_finds_the_recorded_diagnosis(clinic, seeded):
    report = clinic.context.reports.run("top_diagnoses", limit=10)
    names = [str(r.get("diagnosis_text") or r.get("diagnosis") or "")
             for r in report["rows"]]
    assert any("bronchitis" in n.lower() for n in names), names


def test_stock_report_includes_the_received_batch(clinic, seeded):
    report = clinic.context.reports.run("stock")
    assert {"title", "valuation", "low_stock", "expiring"} <= set(report)
    valuation = report["valuation"]
    assert valuation["product_count"] >= 1
    assert valuation["stock_value_cost_paisa"] > 0
    assert valuation["stock_value_retail_paisa"] >= valuation["stock_value_cost_paisa"]
    # report_stock() calls expiring_soon(days=120), so a batch expiring in 120
    # days IS inside the alert window.
    assert [str(b["batch_no"]) for b in report["expiring"]] == ["B-R1"]
    assert report["low_stock"] == [], "40 units is above the reorder level of 5"


def test_outstanding_report_is_empty_once_paid(clinic, seeded):
    report = clinic.context.reports.run("outstanding")
    assert report["total_paisa"] == 0
    assert report["rows"] == []
    assert report["title"] == "Outstanding balances"


def test_outstanding_report_lists_an_unpaid_invoice(clinic, seeded):
    ctx = clinic.context
    ctx.invoices.create_invoice(
        {"patient_id": seeded["patient_id"]},
        [{"description": "Unpaid service", "category": "service", "quantity": 1,
          "unit_price_paisa": 75000}],
    )
    report = ctx.reports.run("outstanding")
    assert report["total_paisa"] == 75000
    assert len(report["rows"]) == 1
    assert len(report["columns"]) == 5


def test_staff_performance_report(clinic, seeded):
    report = clinic.context.reports.run("staff_performance", days=30)
    assert isinstance(report["rows"], list)
    assert isinstance(report["columns"], list)
    assert report["columns"], "the UI needs column headings to render the table"


def test_audit_summary_counts_the_actions_so_far(clinic, seeded):
    report = clinic.context.reports.run("audit_summary")
    assert report["total"] > 0, "bootstrap, login and the visit were all audited"
    assert report["by_action"], "expected a breakdown by action"


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------


def test_csv_export_writes_a_readable_file(clinic, seeded, tmp_path):
    path = clinic.context.reports.export_csv("stock", tmp_path)
    assert path.exists()
    assert path.suffix == ".csv"

    text = path.read_text(encoding="utf-8-sig")
    lines = [line for line in text.splitlines() if line.strip()]
    assert len(lines) >= 2, "a header plus at least one data row"
    assert "Salbutamol Inhaler" in text


def test_csv_export_of_an_unknown_report_is_refused(clinic, tmp_path):
    with pytest.raises(ShifaError):
        clinic.context.reports.export_csv("no_such_report", tmp_path)


def test_every_report_can_be_exported(clinic, seeded, tmp_path):
    """A report that cannot serialise is as broken as one that will not run."""
    for key, *_ in REPORTS:
        path = clinic.context.reports.export_csv(key, tmp_path)
        assert path.exists(), f"{key} produced no file"
        assert path.stat().st_size > 0, f"{key} produced an empty file"


# ---------------------------------------------------------------------------
# permissions
# ---------------------------------------------------------------------------


def test_reports_require_their_own_permission(anonymous_clinic):
    """A signed-out caller must not be able to read any report."""
    for key, _title, _permission in REPORTS:
        with pytest.raises(ShifaError):
            anonymous_clinic.context.reports.run(key)


# ---------------------------------------------------------------------------
# regression: SQLite's date()/strftime() normalise an ISO-8601 offset to UTC,
# but created_at is stored in Asia/Karachi and compared against a Karachi-local
# date. Between 00:00 and 05:00 local time, "new patients today" read 0.
# ---------------------------------------------------------------------------


def test_a_patient_registered_just_after_local_midnight_counts_as_today(clinic):
    """The bug only bites in the first five hours of the local day, so pin the
    stored timestamp explicitly rather than depending on when the suite runs."""
    from shifa.core.timeutil import today

    patient_id = clinic.context.patients.register({
        "first_name": "Sana", "last_name": "Wazir", "gender": "female",
        "dob": "1995-06-30", "cnic": "17301-3131313-3", "phone": "03003131313",
    })
    day = today().isoformat()
    # 00:01 local == 19:01 UTC the previous day: bare date() would misfile it.
    clinic.db.execute("UPDATE patients SET created_at = ? WHERE id = ?",
                      (f"{day}T00:01:00+05:00", patient_id))

    report = clinic.context.reports.run("daily_summary", day=day)
    assert report["patients"]["new"] == 1, (
        "a patient registered at 00:01 local must count on the local day")

    stats = clinic.context.patients.statistics()
    assert stats["new_today"] >= 1, (
        "patients.statistics() used the same UTC-normalising query")


def test_patients_grouped_by_month_use_the_local_date(clinic):
    from shifa.core.timeutil import today

    patient_id = clinic.context.patients.register({
        "first_name": "Omar", "last_name": "Khattak", "gender": "male",
        "dob": "1980-12-01", "cnic": "17301-9090909-9", "phone": "03009090909",
    })
    day = today()
    # First minute of the local month boundary rolls back a month under UTC.
    clinic.db.execute("UPDATE patients SET created_at = ? WHERE id = ?",
                      (f"{day.isoformat()}T00:01:00+05:00", patient_id))

    report = clinic.context.reports.run(
        "patients", since=day.replace(day=1), until=day)
    months = {str(row["month"]) for row in report["by_month"]}
    assert f"{day.year}-{day.month:02d}" in months, (
        f"expected the patient in {day.year}-{day.month:02d}, got {months}")
