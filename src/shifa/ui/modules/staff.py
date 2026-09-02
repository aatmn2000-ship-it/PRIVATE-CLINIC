"""Staff records, attendance and payroll."""

from __future__ import annotations

from shifa.core.validation import MAX_NAME_LEN, Field, format_money
from shifa.services.staff import DESIGNATIONS
from shifa.ui.modules._base import RecordModule

__all__ = ["StaffModule"]


class StaffModule(RecordModule):
    id = "staff"
    service_name = "staff"
    permission = "staff"
    columns = {
        "staff_no": "Staff no",
        "full_name": "Name",
        "designation": "Designation",
        "department": "Department",
        "join_date": "Joined",
        "basic_salary_paisa": "Basic salary",
        "is_active": "Active",
    }
    formatters = {
        "basic_salary_paisa": lambda r: format_money(r.get("basic_salary_paisa")),
        "is_active": lambda r: "Yes" if r.get("is_active") else "No",
    }
    form_fields = [
        Field("full_name", "Full name", "name", required=True, max_len=MAX_NAME_LEN),
        Field("father_name", "Father name", "name"),
        Field("gender", "Gender", "choice", choices=("male", "female", "other")),
        Field("designation", "Designation", "choice", required=True, choices=DESIGNATIONS),
        Field("department", "Department", "text", max_len=80),
        Field("qualification", "Qualification", "text", max_len=160),
        Field("cnic", "CNIC", "cnic"),
        Field("phone", "Phone", "phone"),
        Field("email", "Email", "email"),
        Field("join_date", "Joining date", "date", required=True),
        Field("basic_salary_paisa", "Basic salary", "money"),
        Field("allowances_paisa", "Allowances", "money"),
        Field("deductions_paisa", "Deductions", "money"),
        Field("bank_name", "Bank", "text", max_len=80),
        Field("bank_account", "Bank account", "text", max_len=40),
    ]
