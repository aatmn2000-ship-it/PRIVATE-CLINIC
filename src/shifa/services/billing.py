"""Invoicing, discounts, payments and refunds.

All money is integer paisa. Line totals, discounts and tax are computed here
once, in one place, so the UI, the LAN API and the printed invoice can never
disagree.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any, ClassVar

from shifa.core.exceptions import NotFoundError, ValidationError
from shifa.core.timeutil import to_iso, today
from shifa.core.validation import (
    Field,
    format_money,
    from_paisa,
    to_paisa,
    validate_choice,
    validate_percent,
    validate_range,
)
from shifa.services.base import BaseService

__all__ = ["INVOICE_STATUSES", "PAYMENT_METHODS", "InvoiceService"]

PAYMENT_METHODS = ("cash", "card", "bank_transfer", "mobile_wallet", "cheque",
                   "insurance", "credit", "other")
INVOICE_STATUSES = ("unpaid", "partial", "paid", "cancelled", "refunded")


def _money(item: dict[str, Any], paisa_key: str, rupee_key: str, *,
           field: str) -> int:
    """Read a money value from an invoice line, honouring its unit suffix.

    ``unit_price_paisa`` is already integer paisa and must be used as-is. Only
    the unsuffixed ``unit_price`` is rupees and needs converting. Converting a
    value that is already paisa would multiply the charge by 100.
    """
    if item.get(paisa_key) is not None:
        value = validate_range(item[paisa_key], field=field, allow_empty=True)
        return int(Decimal("0") if value is None else value)
    return to_paisa(item.get(rupee_key, 0), field=field)


def compute_totals(
    items: list[dict[str, Any]],
    *,
    discount_pct: Decimal | float | str = 0,
    tax_pct: Decimal | float | str = 0,
) -> dict[str, int]:
    """Derive subtotal, discount, tax and grand total in paisa.

    Line totals are rounded per line (as a printed invoice shows them), then
    summed - so the header always equals the sum of the printed lines.
    """
    subtotal = 0
    lines: list[dict[str, Any]] = []
    for item in items:
        quantity = validate_range(item.get("quantity", item.get("qty", 1)),
                                  field="quantity", minimum=0, maximum=1_000_000,
                                  allow_empty=True)
        quantity = Decimal("1") if quantity is None else quantity
        unit = _money(item, "unit_price_paisa", "unit_price", field="unit_price")
        line_discount = _money(item, "discount_paisa", "discount", field="discount")
        gross = int((Decimal(unit) * quantity).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
        line_total = max(0, gross - line_discount)
        lines.append({**item, "quantity": quantity, "unit_price_paisa": unit,
                      "discount_paisa": line_discount, "gross_paisa": gross,
                      "line_total_paisa": line_total})
        subtotal += line_total

    discount_percent = validate_percent(discount_pct, field="discount_pct")
    tax_percent = validate_percent(tax_pct, field="tax_pct")
    header_discount = int((Decimal(subtotal) * discount_percent / Decimal(100))
                          .quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
    taxable = max(0, subtotal - header_discount)
    tax = int((Decimal(taxable) * tax_percent / Decimal(100))
              .quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
    grand = taxable + tax
    return {
        "lines": lines,
        "subtotal_paisa": subtotal,
        "discount_paisa": header_discount,
        "tax_paisa": tax,
        "grand_total_paisa": grand,
    }


class InvoiceService(BaseService):
    table: ClassVar[str] = "invoices"
    permission_prefix: ClassVar[str] = "billing"
    title_column: ClassVar[str] = "invoice_no"
    search_columns: ClassVar[tuple[str, ...]] = ("invoice_no", "notes")
    default_sort: ClassVar[str] = "invoice_date"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "invoice_no", "patient_id", "invoice_date", "grand_total_paisa",
        "paid_paisa", "balance_paisa", "status", "created_at",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("patient_id", "Patient", "integer", required=True),
        Field("invoice_date", "Invoice date", "date"),
        Field("due_date", "Due date", "date"),
        Field("notes", "Notes", "text", max_len=500),
    )

    # ------------------------------------------------------------------
    def create_invoice(self, header: dict[str, Any], items: list[dict[str, Any]],
                       *, discount_pct: Any = 0, tax_pct: Any = 0) -> int:
        self._check("create")
        if discount_pct not in (0, "0", None, "", Decimal(0)):
            self.ctx.require("billing.discount", what="apply a discount")
        payload = self._validate(header)
        patient_id = int(payload["patient_id"])
        if not self.db.exists("patients", "id = ?", (patient_id,)):
            raise NotFoundError("That patient does not exist")
        if not items:
            raise ValidationError("An invoice needs at least one line", field="items",
                                  user_message="Add at least one item to the invoice.")

        totals = compute_totals(items, discount_pct=discount_pct, tax_pct=tax_pct)
        payload["invoice_no"] = self._next_invoice_number()
        payload["invoice_date"] = payload.get("invoice_date") or today().isoformat()
        payload.update({k: v for k, v in totals.items() if k.endswith("_paisa")})
        payload["discount_pct"] = float(validate_percent(discount_pct, field="discount_pct"))
        payload["tax_pct"] = float(validate_percent(tax_pct, field="tax_pct"))
        payload["paid_paisa"] = 0
        payload["balance_paisa"] = totals["grand_total_paisa"]
        payload["status"] = "unpaid"
        payload["created_by"] = self.ctx.user_id

        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            for order, line in enumerate(totals["lines"]):
                self.db.insert("invoice_items", {
                    "invoice_id": row_id,
                    "description": str(line.get("description") or "Service")[:300],
                    "category": str(line.get("category") or "service")[:40],
                    "quantity": float(line["quantity"]),
                    "unit_price_paisa": line["unit_price_paisa"],
                    "discount_paisa": line["discount_paisa"],
                    "tax_paisa": 0,
                    "line_total_paisa": line["line_total_paisa"],
                    "ref_type": line.get("ref_type"),
                    "ref_id": line.get("ref_id"),
                    "sort_order": order,
                })
            self._sync_patient_balance(patient_id, totals["grand_total_paisa"])
        self._audit("created", row_id,
                    summary=f"Invoice {payload['invoice_no']} "
                            f"{format_money(totals['grand_total_paisa'])}")
        self._after_write(row_id, {"invoice_no": payload["invoice_no"]}, is_new=True)
        return row_id

    def _next_invoice_number(self) -> str:
        return self.db.next_sequence(
            f"inv_{today().year}", prefix=f"INV-{today().year}-", padding=5)

    def _sync_patient_balance(self, patient_id: int, delta_paisa: int) -> None:
        self.db.execute("UPDATE patients SET balance_paisa = balance_paisa + ? WHERE id = ?",
                        (int(delta_paisa), int(patient_id)))

    # ------------------------------------------------------------------
    def items(self, invoice_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM invoice_items WHERE invoice_id = ? ORDER BY sort_order, id",
            (int(invoice_id),))

    def detail(self, invoice_id: int) -> dict[str, Any]:
        self._check("view")
        row = self.db.query_one(
            "SELECT i.*, p.mr_number, p.first_name, p.last_name, p.cnic_last4, "
            "u.display_name AS cashier_name FROM invoices i "
            "JOIN patients p ON p.id = i.patient_id "
            "LEFT JOIN users u ON u.id = i.created_by WHERE i.id = ?", (int(invoice_id),))
        if row is None:
            raise NotFoundError(f"Invoice #{invoice_id} does not exist")
        row["items"] = self.items(int(invoice_id))
        row["payments"] = self.payments(int(invoice_id))
        row["grand_total"] = format_money(row["grand_total_paisa"])
        row["paid"] = format_money(row["paid_paisa"])
        row["balance"] = format_money(row["balance_paisa"])
        return row

    def payments(self, invoice_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM payments WHERE invoice_id = ? ORDER BY paid_at DESC, id DESC",
            (int(invoice_id),))

    # ------------------------------------------------------------------
    def record_payment(self, invoice_id: int, amount: Any, *, method: str = "cash",
                       txn_ref: str = "", notes: str = "") -> int:
        """Take a payment against an invoice and recompute its status."""
        self._check("payment")
        invoice = self.db.get(self.table, int(invoice_id))
        if invoice["status"] in ("cancelled", "refunded"):
            raise ValidationError(
                f"Cannot pay a {invoice['status']} invoice",
                user_message="This invoice has been cancelled and cannot be paid.")
        paisa = to_paisa(amount, field="amount")
        if paisa <= 0:
            raise ValidationError("Payment must be greater than zero", field="amount",
                                  user_message="Enter an amount greater than zero.")
        if paisa > int(invoice["balance_paisa"]):
            raise ValidationError(
                f"Payment {format_money(paisa)} exceeds the balance "
                f"{format_money(invoice['balance_paisa'])}",
                field="amount",
                user_message=f"The outstanding balance is "
                             f"{format_money(invoice['balance_paisa'])}.")
        method = validate_choice(method, PAYMENT_METHODS, field="method")

        with self.db.transaction():
            receipt = self.db.next_sequence(
                f"rcpt_{today().year}", prefix=f"R{today().strftime('%y%m')}-", padding=5)
            payment_id = self.db.insert("payments", {
                "receipt_no": receipt, "invoice_id": int(invoice_id),
                "amount_paisa": paisa, "method": method,
                "txn_ref": (txn_ref or None), "paid_at": to_iso(today()),
                "received_by": self.ctx.user_id, "notes": (notes or None),
            })
            self._recompute(int(invoice_id))
        row = self.db.get(self.table, int(invoice_id))
        self._audit("payment", invoice_id,
                    summary=f"{format_money(paisa)} by {method} on {row['invoice_no']} "
                            f"(receipt {receipt})",
                    details={"receipt": receipt, "method": method})
        return payment_id

    def refund(self, invoice_id: int, amount: Any, *, reason: str) -> int:
        self._check("refund")
        if not (reason or "").strip():
            raise ValidationError("A refund reason is required", field="reason")
        invoice = self.db.get(self.table, int(invoice_id))
        paisa = to_paisa(amount, field="amount")
        paid = int(invoice["paid_paisa"])
        if paisa <= 0 or paisa > paid:
            raise ValidationError(
                f"Refund must be between 1 and {format_money(paid)}",
                field="amount",
                user_message=f"Only {format_money(paid)} has been paid on this invoice.")
        with self.db.transaction():
            payment_id = self.db.insert("payments", {
                "receipt_no": self.db.next_sequence(
                    f"ref_{today().year}", prefix=f"RF{today().strftime('%y%m')}-",
                    padding=5),
                # Stored positive: the payments table enforces amount_paisa > 0.
                # _recompute() subtracts rows flagged is_refund instead.
                "invoice_id": int(invoice_id), "amount_paisa": paisa,
                "method": "cash", "paid_at": to_iso(today()),
                "received_by": self.ctx.user_id, "notes": reason[:500], "is_refund": 1,
            })
            self._recompute(int(invoice_id))
        self._audit("refunded", invoice_id, severity="WARNING",
                    summary=f"Refunded {format_money(paisa)}: {reason[:120]}")
        return payment_id

    def _recompute(self, invoice_id: int) -> dict[str, Any]:
        """Recalculate paid/balance/status from the payments table (source of truth)."""
        # Receipts add, refunds subtract. Both are stored as positive amounts
        # (the column has a CHECK > 0) and told apart by the is_refund flag.
        paid = int(self.db.scalar(
            "SELECT COALESCE(SUM(CASE WHEN is_refund = 1 THEN -amount_paisa "
            "ELSE amount_paisa END), 0) FROM payments WHERE invoice_id = ?",
            (int(invoice_id),), 0) or 0)
        total = int(self.db.scalar("SELECT grand_total_paisa FROM invoices WHERE id = ?",
                                   (int(invoice_id),), 0) or 0)
        balance = total - paid
        if paid <= 0:
            status = "unpaid"
        elif balance <= 0:
            status = "paid"
        else:
            status = "partial"
        self.db.update(self.table, int(invoice_id), {
            "paid_paisa": paid, "balance_paisa": balance, "status": status})
        # Keep the patient's running balance consistent with unpaid invoices.
        self.db.execute(
            "UPDATE patients SET balance_paisa = ("
            "  SELECT COALESCE(SUM(balance_paisa), 0) FROM invoices "
            "  WHERE patient_id = patients.id AND status IN ('unpaid','partial')"
            ") WHERE id = (SELECT patient_id FROM invoices WHERE id = ?)",
            (int(invoice_id),))
        return {"paid_paisa": paid, "balance_paisa": balance, "status": status}

    def void(self, invoice_id: int, reason: str) -> int:
        self._check("void")
        if not (reason or "").strip():
            raise ValidationError("A reason is required to void an invoice", field="reason")
        invoice = self.db.get(self.table, int(invoice_id))
        if int(invoice["paid_paisa"]) != 0:
            raise ValidationError(
                "Refund the payments before voiding",
                user_message="This invoice has payments recorded. Refund them first.")
        with self.db.transaction():
            changed = self.db.update(self.table, int(invoice_id), {
                "status": "cancelled", "notes": (f"VOID: {reason}")[:500],
                "balance_paisa": 0})
            self.db.execute(
                "UPDATE patients SET balance_paisa = ("
                "  SELECT COALESCE(SUM(balance_paisa), 0) FROM invoices "
                "  WHERE patient_id = patients.id AND status IN ('unpaid','partial')"
                ") WHERE id = ?", (int(invoice["patient_id"]),))
        self._audit("voided", invoice_id, severity="WARNING",
                    summary=f"Invoice {invoice['invoice_no']} voided: {reason[:120]}")
        return changed

    # ------------------------------------------------------------------
    def outstanding_for(self, patient_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT id, invoice_no, invoice_date, grand_total_paisa, paid_paisa, "
            "balance_paisa, status FROM invoices WHERE patient_id = ? "
            "AND status IN ('unpaid','partial') ORDER BY invoice_date",
            (int(patient_id),))

    def statistics(self, *, days: int = 30) -> dict[str, Any]:
        self.ctx.require("reports.financial", what="view billing statistics")
        from shifa.core.timeutil import now

        since = (now() - timedelta(days=max(1, days))).date().isoformat()
        collected = int(self.db.scalar(
            "SELECT COALESCE(SUM(amount_paisa),0) FROM payments WHERE "
            "date(substr(paid_at,1,10)) >= ? AND is_refund = 0", (since,), 0) or 0)
        billed = int(self.db.scalar(
            "SELECT COALESCE(SUM(grand_total_paisa),0) FROM invoices "
            "WHERE invoice_date >= ? AND status <> 'cancelled'", (since,), 0) or 0)
        outstanding = int(self.db.scalar(
            "SELECT COALESCE(SUM(balance_paisa),0) FROM invoices "
            "WHERE status IN ('unpaid','partial')", default=0) or 0)
        by_method = self.db.query(
            "SELECT method, COUNT(*) AS n, COALESCE(SUM(amount_paisa),0) AS total "
            "FROM payments WHERE date(substr(paid_at,1,10)) >= ? AND is_refund = 0 "
            "GROUP BY method ORDER BY total DESC", (since,))
        return {
            "days": days,
            "collected_paisa": collected,
            "billed_paisa": billed,
            "outstanding_paisa": outstanding,
            "collected": format_money(collected),
            "billed": format_money(billed),
            "outstanding": format_money(outstanding),
            "collection_ratio": (round(collected / billed, 4) if billed else 0.0),
            "by_method": by_method,
        }

    def daily_summary(self, day=None) -> dict[str, Any]:
        day_text = (day or today()).isoformat()
        invoices = self.db.query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(grand_total_paisa),0) AS total, "
            "COALESCE(SUM(discount_paisa),0) AS discount FROM invoices "
            "WHERE invoice_date = ? AND status <> 'cancelled'", (day_text,))
        payments = self.db.query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(amount_paisa),0) AS total FROM payments "
            "WHERE date(substr(paid_at,1,10)) = ?", (day_text,))
        return {
            "date": day_text,
            "invoice_count": invoices[0]["n"],
            "billed_paisa": invoices[0]["total"],
            "discount_paisa": invoices[0]["discount"],
            "payment_count": payments[0]["n"],
            "collected_paisa": payments[0]["total"],
            "billed": format_money(invoices[0]["total"]),
            "collected": format_money(payments[0]["total"]),
            "net_paisa": invoices[0]["total"] - invoices[0]["discount"],
        }


def quick_service_line(description: str, price: Any, *, quantity: Any = 1,
                       category: str = "service") -> dict[str, Any]:
    """Convenience builder for a one-line invoice (e.g. a consultation fee)."""
    return {"description": description, "quantity": quantity,
            "unit_price_paisa": to_paisa(price), "category": category}


def money(value: Any) -> str:
    return format_money(to_paisa(value))


def paisa(value: Any) -> int:
    return to_paisa(value)


def to_rupees(value: Any) -> Decimal:
    return from_paisa(to_paisa(value))
