"""Staff records, attendance and payroll."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from typing import Any, ClassVar

from shifa.core.exceptions import ValidationError
from shifa.core.timeutil import month_key, to_db_date, to_iso, today
from shifa.core.validation import MAX_NAME_LEN, Field
from shifa.services.base import BaseService

__all__ = [
    "ATTENDANCE_STATUSES",
    "DESIGNATIONS",
    "AttendanceService",
    "PayrollService",
    "StaffService",
]

DESIGNATIONS = ("doctor", "nurse", "receptionist", "pharmacist", "lab_technician",
                "accountant", "cleaner", "guard", "admin", "other")
ATTENDANCE_STATUSES = ("present", "absent", "leave", "half_day", "holiday")
_STAFF_ENCRYPTED = {"cnic": "cnic_enc", "phone": "phone_enc",
                    "bank_account": "bank_account_enc"}


class StaffService(BaseService):
    table: ClassVar[str] = "staff"
    permission_prefix: ClassVar[str] = "staff"
    title_column: ClassVar[str] = "full_name"
    search_columns: ClassVar[tuple[str, ...]] = ("staff_no", "full_name", "designation",
                                                 "department")
    default_sort: ClassVar[str] = "full_name"
    default_sort_dir: ClassVar[str] = "ASC"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("full_name", "Full name", "name", required=True, max_len=MAX_NAME_LEN),
        Field("father_name", "Father name", "name"),
        Field("gender", "Gender", "choice", choices=("male", "female", "other")),
        Field("dob", "Date of birth", "dob"),
        Field("designation", "Designation", "choice", required=True, choices=DESIGNATIONS),
        Field("department", "Department", "text", max_len=80),
        Field("qualification", "Qualification", "text", max_len=160),
        Field("cnic", "CNIC", "cnic"),
        Field("phone", "Phone", "phone"),
        Field("email", "Email", "email"),
        Field("address", "Address", "multiline"),
        Field("join_date", "Joining date", "date", required=True),
        Field("leave_date", "Leaving date", "date"),
        Field("basic_salary_paisa", "Basic salary", "money"),
        Field("allowances_paisa", "Allowances", "money"),
        Field("deductions_paisa", "Deductions", "money"),
        Field("bank_name", "Bank", "text", max_len=80),
        Field("bank_account", "Bank account", "text", max_len=40),
        Field("emergency_contact", "Emergency contact", "text", max_len=120),
    )

    def _split_secrets(self, data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        payload = {k: v for k, v in data.items() if k not in _STAFF_ENCRYPTED}
        secrets = {k: v for k, v in data.items() if k in _STAFF_ENCRYPTED and v}
        return payload, secrets

    def _encrypt(self, secrets: dict[str, Any], row_id: int | None) -> dict[str, Any]:
        cipher = self.ctx.cipher
        if cipher is None or not secrets:
            return {}
        return {_STAFF_ENCRYPTED[k]: cipher.encrypt(v, associated=row_id)
                for k, v in secrets.items()}

    def create(self, data: dict[str, Any], **kwargs: Any) -> int:
        self._check("create")
        payload, secrets = self._split_secrets(self._validate(data))
        payload["staff_no"] = self.db.next_sequence("staff_no", prefix="STF-", padding=4)
        payload["join_date"] = payload.get("join_date") or today().isoformat()
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            if secrets:
                self.db.update(self.table, row_id, self._encrypt(secrets, row_id), touch=False)
        self._audit("created", row_id, summary=f"Added staff {payload['full_name']}")
        return row_id

    def update(self, row_id: int, data: dict[str, Any], *, audit: bool = True,
               expect_version: int | None = None) -> int:
        self._check("edit")
        payload, secrets = self._split_secrets(self._validate(data, partial=True))
        with self.db.transaction():
            changed = self.db.update(self.table, int(row_id), payload,
                                     expect_version=expect_version) if payload else 0
            if secrets:
                self.db.update(self.table, int(row_id), self._encrypt(secrets, int(row_id)),
                               touch=False)
                changed = max(changed, 1)
        if audit:
            self._audit("updated", row_id, summary=f"Updated staff #{row_id}")
        return changed

    def detail(self, row_id: int) -> dict[str, Any]:
        self._check("view")
        row = self.db.get(self.table, int(row_id))
        cipher = self.ctx.cipher
        if cipher is not None:
            for plain, column in _STAFF_ENCRYPTED.items():
                try:
                    row[plain] = cipher.decrypt(row.get(column), associated=int(row_id))
                except Exception:
                    row[plain] = None
        for column in _STAFF_ENCRYPTED.values():
            row.pop(column, None)
        return row

    def active(self) -> list[dict[str, Any]]:
        """Currently employed staff.

        ``is_active`` alone is not enough: it is a manual toggle that nothing
        derives from ``leave_date``, so on its own this listed people who left
        years ago. ``payroll_eligible`` already excluded them, which meant the
        roster and the payroll run disagreed about who worked here. Both now use
        the same rule.
        """
        self._check("view")
        day = to_db_date(today())
        return self.db.query(
            "SELECT id, staff_no, full_name, designation, department "
            "FROM staff WHERE is_active = 1 "
            "AND (leave_date IS NULL OR leave_date > ?) "
            "ORDER BY full_name", (day,))

    def payroll_eligible(self, *, on: date | None = None) -> list[dict[str, Any]]:
        day = to_db_date(on or today())
        return self.db.query(
            "SELECT id, staff_no, full_name, designation, basic_salary_paisa, "
            "allowances_paisa, deductions_paisa FROM staff WHERE is_active = 1 "
            "AND join_date <= ? AND (leave_date IS NULL OR leave_date > ?) "
            "ORDER BY full_name", (day, day))


class AttendanceService(BaseService):
    table: ClassVar[str] = "staff_attendance"
    permission_prefix: ClassVar[str] = "staff"
    title_column: ClassVar[str] = "id"
    default_sort: ClassVar[str] = "work_date"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("staff_id", "Staff", "integer", required=True),
        Field("work_date", "Date", "date", required=True),
        Field("check_in", "Check in", "text", max_len=10),
        Field("check_out", "Check out", "text", max_len=10),
        Field("status", "Status", "choice", choices=ATTENDANCE_STATUSES),
        Field("notes", "Notes", "text", max_len=300),
    )

    def mark(self, data: dict[str, Any]) -> int:
        self.ctx.require("staff.attendance", what="mark attendance")
        payload = self._validate(data)
        payload["work_date"] = payload.get("work_date") or today().isoformat()
        payload.setdefault("status", "present")
        payload["hours"] = self._hours(payload.get("check_in"), payload.get("check_out"))
        with self.db.transaction():
            existing = self.db.query_one(
                "SELECT id FROM staff_attendance WHERE staff_id = ? AND work_date = ?",
                (int(payload["staff_id"]), payload["work_date"]))
            if existing:
                self.db.update(self.table, int(existing["id"]), payload)
                row_id = int(existing["id"])
            else:
                row_id = self.db.insert(self.table, payload)
        return row_id

    @staticmethod
    def _hours(check_in: str | None, check_out: str | None) -> float | None:
        from datetime import datetime

        from shifa.core.timeutil import from_hhmm

        start, end = from_hhmm(check_in), from_hhmm(check_out)
        if start is None or end is None:
            return None
        base = today()
        delta = (datetime.combine(base, end) - datetime.combine(base, start))
        hours = delta.total_seconds() / 3600
        return round(hours + 24, 2) if hours < 0 else round(hours, 2)

    def for_month(self, staff_id: int, year: int, month: int) -> list[dict[str, Any]]:
        self._check("view")
        prefix = f"{year:04d}-{month:02d}"
        return self.db.query(
            "SELECT * FROM staff_attendance WHERE staff_id = ? AND work_date LIKE ? "
            "ORDER BY work_date", (int(staff_id), f"{prefix}%"))

    def summary(self, staff_id: int, year: int, month: int) -> dict[str, int]:
        rows = self.for_month(staff_id, year, month)
        counts = dict.fromkeys(ATTENDANCE_STATUSES, 0)
        for row in rows:
            counts[str(row["status"])] = counts.get(str(row["status"]), 0) + 1
        counts["overtime_hours"] = int(sum(float(r.get("overtime_h") or 0) for r in rows))
        return counts


class PayrollService(BaseService):
    table: ClassVar[str] = "payroll_runs"
    permission_prefix: ClassVar[str] = "staff"
    title_column: ClassVar[str] = "id"
    default_sort: ClassVar[str] = "id"

    def generate(self, year: int, month: int, *, overwrite: bool = False) -> int:
        self.ctx.require("staff.payroll", what="generate payroll")
        if not (1 <= int(month) <= 12):
            raise ValidationError("Month must be between 1 and 12", field="month")
        if not (1990 <= int(year) <= 2200):
            raise ValidationError("Year is out of range", field="year")
        staff = StaffService(self.ctx)
        attendance = AttendanceService(self.ctx)
        days_in_month = monthrange(int(year), int(month))[0]

        with self.db.transaction():
            existing = self.db.query_one(
                "SELECT id, status FROM payroll_runs WHERE period_year = ? "
                "AND period_month = ?", (int(year), int(month)))
            if existing and not overwrite:
                raise ValidationError(
                    f"Payroll for {year}-{month:02d} already exists",
                    user_message=f"Payroll for {month_key(date(int(year), int(month), 1))} "
                                 f"has already been generated.")
            if existing:
                self.db.execute("DELETE FROM payroll_slips WHERE run_id = ?",
                                (int(existing["id"]),))
                run_id = int(existing["id"])
            else:
                run_id = self.db.insert(self.table, {
                    "period_year": int(year), "period_month": int(month),
                    "generated_at": to_iso(today()), "generated_by": self.ctx.user_id,
                    "status": "draft"})

            gross_total = net_total = 0
            for member in staff.payroll_eligible(on=date(int(year), int(month), days_in_month)):
                summary = attendance.summary(int(member["id"]), int(year), int(month))
                worked = summary.get("present", 0) + summary.get("half_day", 0) * 0.5
                payable_days = min(days_in_month, worked) if worked else days_in_month
                ratio = payable_days / days_in_month if days_in_month else 1.0
                basic = int(int(member["basic_salary_paisa"]) * ratio)
                allowances = int(int(member["allowances_paisa"]) * ratio)
                overtime = int(summary.get("overtime_hours", 0) *
                               (int(member["basic_salary_paisa"]) / (days_in_month * 8) * 1.5))
                deductions = int(member["deductions_paisa"])
                net = max(0, basic + allowances + overtime - deductions)
                self.db.insert("payroll_slips", {
                    "run_id": run_id, "staff_id": int(member["id"]),
                    "basic_paisa": basic, "allowances_paisa": allowances,
                    "overtime_paisa": overtime, "deductions_paisa": deductions,
                    "tax_paisa": 0, "net_paisa": net})
                gross_total += basic + allowances + overtime
                net_total += net
            self.db.update(self.table, run_id, {
                "total_gross_paisa": gross_total, "total_net_paisa": net_total,
                "status": "draft"})
        self._audit("generated", run_id,
                    summary=f"Payroll {year}-{month:02d}: net {net_total}",
                    details={"gross": gross_total, "net": net_total})
        return run_id

    def slips(self, run_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT s.*, st.full_name, st.staff_no, st.designation FROM payroll_slips s "
            "JOIN staff st ON st.id = s.staff_id WHERE s.run_id = ? ORDER BY st.full_name",
            (int(run_id),))

    def approve(self, run_id: int) -> int:
        self.ctx.require("staff.payroll_approve", what="approve payroll")
        run = self.db.get(self.table, int(run_id))
        if run["status"] != "draft":
            raise ValidationError(f"This run is already {run['status']}",
                                  user_message="Only a draft payroll run can be approved.")
        changed = self.db.update(self.table, int(run_id), {
            "status": "approved", "approved_by": self.ctx.user_id,
            "approved_at": to_iso(today())})
        self._audit("approved", run_id, severity="WARNING",
                    summary=f"Approved payroll run #{run_id}")
        return changed

    def history(self, *, limit: int = 24) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM payroll_runs ORDER BY period_year DESC, period_month DESC "
            "LIMIT ?", (max(1, min(limit, 240)),))
