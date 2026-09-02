"""Invoices, payments and refunds."""

from __future__ import annotations

from shifa.core.validation import Field, format_money
from shifa.ui.modules._base import RecordModule

__all__ = ["BillingModule"]


class BillingModule(RecordModule):
    id = "billing"
    service_name = "invoices"
    permission = "billing"
    columns = {
        "invoice_no": "Invoice",
        "patient_id": "Patient",
        "invoice_date": "Date",
        "grand_total_paisa": "Total",
        "paid_paisa": "Paid",
        "balance_paisa": "Balance",
        "status": "Status",
    }
    formatters = {
        "grand_total_paisa": lambda r: format_money(r.get("grand_total_paisa")),
        "paid_paisa": lambda r: format_money(r.get("paid_paisa")),
        "balance_paisa": lambda r: format_money(r.get("balance_paisa")),
    }
    form_fields = [
        Field("patient_id", "Patient ID", "integer", required=True),
        Field("invoice_date", "Invoice date", "date"),
        Field("due_date", "Due date", "date"),
        Field("notes", "Notes", "text", max_len=500),
    ]
