"""Expenses, chart of accounts and the ledger."""

from __future__ import annotations

from shifa.core.validation import Field, format_money
from shifa.services.accounts import EXPENSE_CATEGORIES
from shifa.ui.modules._base import RecordModule

__all__ = ["AccountsModule"]


class AccountsModule(RecordModule):
    id = "accounts"
    service_name = "expenses"
    permission = "accounts"
    columns = {
        "expense_no": "Expense no",
        "category": "Category",
        "description": "Description",
        "amount_paisa": "Amount",
        "expense_date": "Date",
        "payment_method": "Method",
        "vendor": "Vendor",
    }
    formatters = {"amount_paisa": lambda r: format_money(r.get("amount_paisa"))}
    form_fields = [
        Field("category", "Category", "choice", required=True, choices=EXPENSE_CATEGORIES),
        Field("description", "Description", "text", required=True, max_len=300),
        Field("amount_paisa", "Amount", "money", required=True),
        Field("expense_date", "Date", "date"),
        Field("payment_method", "Payment method", "text", max_len=30),
        Field("vendor", "Vendor", "text", max_len=160),
        Field("notes", "Notes", "multiline"),
    ]

    def create(self, data):
        return self.service.record(data)
