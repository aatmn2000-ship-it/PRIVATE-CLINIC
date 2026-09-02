"""Pharmacy: products, stock and expiry."""

from __future__ import annotations

from shifa.core.validation import Field, format_money
from shifa.ui.modules._base import RecordModule

__all__ = ["PharmacyModule"]


class PharmacyModule(RecordModule):
    id = "pharmacy"
    service_name = "products"
    permission = "pharmacy"
    columns = {
        "sku": "SKU",
        "name": "Product",
        "generic_name": "Generic",
        "strength": "Strength",
        "category": "Category",
        "stock_qty": "Stock",
        "reorder_level": "Reorder at",
        "sale_price_paisa": "Sale price",
        "requires_rx": "Rx only",
    }
    formatters = {
        "sale_price_paisa": lambda r: format_money(r.get("sale_price_paisa")),
        "stock_qty": lambda r: f"{float(r.get('stock_qty') or 0):g}",
        "requires_rx": lambda r: "Yes" if r.get("requires_rx") else "",
    }
    form_fields = [
        Field("name", "Product name", "name", required=True),
        Field("generic_name", "Generic name", "text", max_len=160),
        Field("category", "Category", "text", max_len=60),
        Field("dosage_form", "Form", "text", max_len=40),
        Field("strength", "Strength", "text", max_len=40),
        Field("unit", "Unit", "text", max_len=20),
        Field("purchase_price_paisa", "Purchase price", "money"),
        Field("sale_price_paisa", "Sale price", "money"),
        Field("tax_pct", "Tax %", "percent"),
        Field("reorder_level", "Reorder level", "integer", maximum=1000000),
        Field("expiry_alert_days", "Expiry alert (days)", "integer", maximum=3650),
        Field("requires_rx", "Requires prescription", "bool"),
        Field("is_controlled", "Controlled substance", "bool"),
        Field("rack_location", "Rack / shelf", "text", max_len=40),
    ]
