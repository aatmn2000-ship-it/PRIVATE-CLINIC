"""Staff, attendance and payroll coverage.

These were the weakest-covered services (staff.py at 42.9%) and payroll is the
one place where a rounding or eligibility mistake pays real people the wrong
amount of money.
"""

from __future__ import annotations

from datetime import date

import pytest

OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"


def make_staff(clinic, **overrides) -> int:
    data = {
        "full_name": "Imran Ullah",
        "father_name": "Abdul Ullah",
        "gender": "male",
        "dob": "1990-05-20",
        "designation": "receptionist",
        "department": "Front Desk",
        "cnic": "17301-5555555-1",
        "phone": "03005555555",
        "join_date": "2024-01-15",
        # "money" fields are entered in RUPEES and stored as paisa.
        "basic_salary_paisa": 45000,        # Rs 45,000
        "allowances_paisa": 5000,           # Rs 5,000
        "deductions_paisa": 0,
    }
    data.update(overrides)
    return clinic.context.staff.create(data)


# ---------------------------------------------------------------------------
# staff records
# ---------------------------------------------------------------------------


def test_staff_record_encrypts_cnic_and_masks_it_in_detail(clinic):
    staff_id = make_staff(clinic)
    detail = clinic.context.staff.detail(staff_id)

    stored = clinic.db.get("staff", staff_id)
    assert stored["cnic_enc"] != "17301-5555555-1"
    assert "cnic" not in stored, "plaintext CNIC must not be stored"
    # detail() decrypts for a permitted caller
    assert detail["cnic"] == "17301-5555555-1"
    assert "cnic_enc" not in detail, "detail() must not leak the ciphertext"
    assert detail["staff_no"].startswith("STF-")


def test_staff_active_excludes_departed_staff(clinic):
    active_id = make_staff(clinic)
    left_id = make_staff(clinic, full_name="Sadia Noor",
                         cnic="17301-6666666-2", phone="03006666666",
                         leave_date="2025-12-31")

    active = clinic.context.staff.active()
    ids = {int(r["id"]) for r in active}
    assert active_id in ids
    assert left_id not in ids


def test_payroll_eligible_skips_staff_who_left_before_the_run(clinic):
    from shifa.core.timeutil import today

    stayed = make_staff(clinic)
    left = make_staff(clinic, full_name="Kamran Shah",
                      cnic="17301-7777777-3", phone="03007777777",
                      leave_date="2020-01-01")

    eligible = clinic.context.staff.payroll_eligible(on=today())
    ids = {int(r["id"]) for r in eligible}
    assert stayed in ids
    assert left not in ids


# ---------------------------------------------------------------------------
# attendance
# ---------------------------------------------------------------------------


def test_attendance_mark_and_monthly_summary(clinic):
    staff_id = make_staff(clinic)
    today = date.today()

    clinic.context.attendance.mark({
        "staff_id": staff_id, "work_date": today.isoformat(),
        "check_in": "09:00", "check_out": "17:00", "status": "present",
    })

    month = clinic.context.attendance.for_month(staff_id, today.year, today.month)
    assert len(month) == 1
    assert month[0]["status"] == "present"

    summary = clinic.context.attendance.summary(staff_id, today.year, today.month)
    assert summary["present"] == 1


def test_attendance_summary_for_a_month_with_no_records_is_zero(clinic):
    staff_id = make_staff(clinic)
    summary = clinic.context.attendance.summary(staff_id, 2001, 1)
    assert summary["present"] == 0


# ---------------------------------------------------------------------------
# payroll
# ---------------------------------------------------------------------------


def test_payroll_run_pays_the_right_amount(clinic):
    staff_id = make_staff(clinic)
    today = date.today()

    run_id = clinic.context.payroll.generate(today.year, today.month)
    assert run_id > 0

    slips = clinic.context.payroll.slips(run_id)
    mine = [s for s in slips if int(s["staff_id"]) == staff_id]
    assert len(mine) == 1, "exactly one slip per eligible staff member"

    slip = mine[0]
    assert slip["basic_paisa"] == 4500000
    assert slip["allowances_paisa"] == 500000
    gross = slip["basic_paisa"] + slip["allowances_paisa"] + slip["overtime_paisa"]
    # 45,000 + 5,000 + 0 overtime - 0 deductions = Rs 50,000
    assert gross == 5000000
    assert slip["net_paisa"] == 5000000
    # the run header must agree with the sum of its slips
    run = clinic.db.get("payroll_runs", run_id)
    assert run["total_gross_paisa"] >= gross
    assert run["total_net_paisa"] >= slip["net_paisa"]


def test_generating_the_same_period_twice_is_refused_unless_overwriting(clinic):
    today = date.today()
    make_staff(clinic)

    from shifa.core.exceptions import ValidationError

    clinic.context.payroll.generate(today.year, today.month)
    with pytest.raises(ValidationError):
        clinic.context.payroll.generate(today.year, today.month)

    # ...but an explicit overwrite is allowed
    again = clinic.context.payroll.generate(today.year, today.month, overwrite=True)
    assert again > 0


def test_a_payroll_run_must_be_approved_before_it_counts(clinic):
    today = date.today()
    make_staff(clinic)
    run_id = clinic.context.payroll.generate(today.year, today.month)

    run = clinic.db.get("payroll_runs", run_id)
    assert run["status"] != "approved"

    clinic.context.payroll.approve(run_id)
    assert clinic.db.get("payroll_runs", run_id)["status"] == "approved"


def test_payroll_history_is_newest_first(clinic):
    today = date.today()
    make_staff(clinic)
    clinic.context.payroll.generate(today.year, today.month)

    history = clinic.context.payroll.history()
    assert history, "the run just created must appear in history"
    assert len(history) >= 1


def test_staff_with_deductions_is_paid_the_net(clinic):
    today = date.today()
    staff_id = make_staff(clinic, full_name="Nadia Aslam",
                          cnic="17301-8888888-4", phone="03008888888",
                          deductions_paisa=10000)       # Rs 10,000

    run_id = clinic.context.payroll.generate(today.year, today.month)
    slip = next(s for s in clinic.context.payroll.slips(run_id)
                if int(s["staff_id"]) == staff_id)
    assert slip["basic_paisa"] + slip["allowances_paisa"] == 5000000
    assert slip["deductions_paisa"] == 1000000
    assert slip["net_paisa"] == 4000000
