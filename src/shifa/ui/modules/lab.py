"""Laboratory orders and results."""

from __future__ import annotations

from shifa.core.validation import Field, format_money
from shifa.ui.modules._base import RecordModule

__all__ = ["LabModule"]


class LabModule(RecordModule):
    id = "lab"
    service_name = "lab"
    permission = "lab"
    columns = {
        "test_no": "Test no",
        "patient_id": "Patient",
        "test_name": "Test",
        "priority": "Priority",
        "status": "Status",
        "ordered_at": "Ordered",
        "result_value": "Result",
        "result_unit": "Unit",
        "is_abnormal": "Abnormal",
        "price_paisa": "Price",
    }
    formatters = {
        "price_paisa": lambda r: format_money(r.get("price_paisa")),
        "is_abnormal": lambda r: "!" if r.get("is_abnormal") else "",
    }
    form_fields = [
        Field("patient_id", "Patient ID", "integer", required=True),
        Field("test_name", "Test name", "text", required=True, max_len=160),
        Field("sample_type", "Sample type", "text", max_len=40),
        Field("priority", "Priority", "choice", choices=("routine", "urgent", "stat")),
        Field("price_paisa", "Price", "money"),
    ]

    def create(self, data):
        return (self.service.order(data) or [0])[0]
