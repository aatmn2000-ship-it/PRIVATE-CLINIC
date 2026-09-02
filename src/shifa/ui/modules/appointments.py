"""Appointments and the OPD queue."""

from __future__ import annotations

from shifa.core.validation import Field, format_money
from shifa.ui.modules._base import RecordModule

__all__ = ["AppointmentsModule"]


class AppointmentsModule(RecordModule):
    id = "appointments"
    service_name = "appointments"
    permission = "appointments"
    columns = {
        "appt_no": "Appointment",
        "token_no": "Token",
        "scheduled_at": "When",
        "status": "Status",
        "reason": "Reason",
        "fee_paisa": "Fee",
        "fee_paid_paisa": "Paid",
        "source": "Source",
    }
    formatters = {
        "fee_paisa": lambda r: format_money(r.get("fee_paisa")),
        "fee_paid_paisa": lambda r: format_money(r.get("fee_paid_paisa")),
        "token_no": lambda r: str(r.get("token_no") or ""),
    }
    form_fields = [
        Field("patient_id", "Patient ID", "integer", required=True),
        Field("doctor_id", "Doctor ID", "integer", required=True),
        Field("scheduled_at", "Appointment time", "datetime", required=True,
              placeholder="2026-08-31 10:30"),
        Field("duration_min", "Duration (minutes)", "integer", minimum=5, maximum=480),
        Field("reason", "Reason", "text", max_len=300),
        Field("source", "Source", "choice",
              choices=("walk_in", "phone", "online", "referral", "followup")),
        Field("fee_paisa", "Fee", "money"),
    ]
