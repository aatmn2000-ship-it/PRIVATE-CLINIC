"""Patients module: registration, search and the patient record."""

from __future__ import annotations

from shifa.core.validation import MAX_NAME_LEN, Field, format_money
from shifa.ui.modules._base import RecordModule

__all__ = ["PatientsModule"]


class PatientsModule(RecordModule):
    id = "patients"
    service_name = "patients"
    permission = "patients"
    columns = {
        "mr_number": "MR No",
        "first_name": "First name",
        "last_name": "Last name",
        "father_husband_name": "Father / husband",
        "gender": "Gender",
        "age_years": "Age",
        "city": "City",
        "cnic_last4": "CNIC (last 4)",
        "visit_count": "Visits",
        "balance_paisa": "Balance",
    }
    formatters = {
        "balance_paisa": lambda row: format_money(row.get("balance_paisa")),
        "age_years": lambda row: str(row.get("age_years") or ""),
        "visit_count": lambda row: str(row.get("visit_count") or 0),
    }
    form_fields = [
        Field("first_name", "First name", "name", required=True, max_len=MAX_NAME_LEN),
        Field("last_name", "Last name", "name", max_len=MAX_NAME_LEN),
        Field("father_husband_name", "Father / husband name", "name",
              max_len=MAX_NAME_LEN),
        Field("gender", "Gender", "choice", required=True,
              choices=("male", "female", "other", "unknown")),
        Field("dob", "Date of birth", "dob"),
        Field("blood_group", "Blood group", "choice",
              choices=("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown")),
        Field("marital_status", "Marital status", "choice",
              choices=("single", "married", "divorced", "widowed", "unknown")),
        Field("cnic", "CNIC", "cnic", placeholder="17301-1234567-1"),
        Field("phone", "Mobile number", "phone", placeholder="0300-1234567"),
        Field("alt_phone", "Alternate number", "phone"),
        Field("email", "Email", "email"),
        Field("city", "City", "text", max_len=60),
        Field("address", "Address", "multiline"),
        Field("emergency_name", "Emergency contact", "name", max_len=MAX_NAME_LEN),
        Field("emergency_phone", "Emergency phone", "phone"),
        Field("allergies", "Allergies", "multiline"),
        Field("chronic_conditions", "Chronic conditions", "multiline"),
        Field("insurance_provider", "Insurance provider", "text", max_len=100),
        Field("occupation", "Occupation", "text", max_len=80),
    ]

    def create(self, data):
        """Patient registration goes through the dedicated path (MR numbering)."""
        return self.service.register(data)
