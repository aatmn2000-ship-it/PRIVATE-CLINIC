"""Pharmacy: products, batches, stock movements, dispensing and purchasing.

Stock is tracked per batch so expiry can be enforced and the cheapest stock can
be consumed first (FEFO - first expired, first out). ``products.stock_qty`` is
a cache maintained by :meth:`ProductService._refresh_stock`; the batch table is
the source of truth.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, ClassVar

from shifa.core.exceptions import NotFoundError, ValidationError
from shifa.core.timeutil import from_db_date, to_db_date, to_iso, today
from shifa.core.validation import Field, validate_range
from shifa.services.base import BaseService

__all__ = ["STOCK_REASONS", "ProductService", "PurchaseOrderService", "SupplierService"]

STOCK_REASONS = {
    "IN": "Received", "OUT": "Dispensed", "ADJUST": "Stock adjustment",
    "EXPIRE": "Expired stock", "RETURN": "Customer return", "DAMAGE": "Damaged",
    "TRANSFER": "Transfer",
}
MOVEMENT_TYPES = tuple(STOCK_REASONS)


class SupplierService(BaseService):
    table: ClassVar[str] = "suppliers"
    permission_prefix: ClassVar[str] = "pharmacy"
    title_column: ClassVar[str] = "name"
    search_columns: ClassVar[tuple[str, ...]] = ("name", "contact_person", "phone", "email")
    default_sort: ClassVar[str] = "name"
    default_sort_dir: ClassVar[str] = "ASC"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("name", "Supplier name", "name", required=True),
        Field("contact_person", "Contact person", "name"),
        Field("phone", "Phone", "phone"),
        Field("email", "Email", "email"),
        Field("address", "Address", "multiline"),
        Field("ntn", "NTN", "ntn"),
        Field("drug_license_no", "Drug licence no.", "text", max_len=60),
        Field("payment_terms_days", "Payment terms (days)", "integer", minimum=0, maximum=365),
    )

    def create(self, data: dict[str, Any], **kwargs: Any) -> int:
        payload = self._validate(data)
        self.assert_unique("name", payload.get("name"),
                           message="That supplier already exists")
        return super().create({**data, **payload}, **kwargs)

    def active(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM suppliers WHERE is_active = 1 ORDER BY name")


class ProductService(BaseService):
    table: ClassVar[str] = "products"
    permission_prefix: ClassVar[str] = "pharmacy"
    title_column: ClassVar[str] = "name"
    search_columns: ClassVar[tuple[str, ...]] = ("sku", "name", "generic_name",
                                                 "category", "barcode")
    default_sort: ClassVar[str] = "name"
    default_sort_dir: ClassVar[str] = "ASC"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "sku", "name", "generic_name", "category", "strength", "dosage_form",
        "unit", "sale_price_paisa", "purchase_price_paisa", "stock_qty",
        "reorder_level", "requires_rx", "is_active",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("name", "Product name", "name", required=True),
        Field("generic_name", "Generic name", "text", max_len=160),
        Field("category", "Category", "text", max_len=60),
        Field("dosage_form", "Form", "text", max_len=40),
        Field("strength", "Strength", "text", max_len=40),
        Field("pack_size", "Pack size", "integer", minimum=1, maximum=100000),
        Field("unit", "Unit", "text", max_len=20),
        Field("purchase_price_paisa", "Purchase price", "money"),
        Field("sale_price_paisa", "Sale price", "money"),
        Field("tax_pct", "Tax %", "percent"),
        Field("reorder_level", "Reorder level", "integer", minimum=0, maximum=1000000),
        Field("expiry_alert_days", "Expiry alert (days)", "integer", minimum=0, maximum=3650),
        Field("requires_rx", "Requires prescription", "bool"),
        Field("is_controlled", "Controlled substance", "bool"),
        Field("rack_location", "Rack / shelf", "text", max_len=40),
        Field("barcode", "Barcode", "text", max_len=60),
    )

    # ------------------------------------------------------------------
    def create(self, data: dict[str, Any], **kwargs: Any) -> int:
        payload = self._validate(data)
        sku = (data.get("sku") or "").strip() or self._next_sku(payload["name"])
        self.assert_unique("sku", sku, message="That SKU is already in use")
        # `extra` is applied after validation; merging into `data` would have
        # the SKU stripped again because it is not a declared form field.
        return super().create(data, extra={"sku": sku}, **kwargs)

    def _next_sku(self, name: str) -> str:
        import re

        letters = re.sub(r"[^A-Za-z]", "", str(name))[:3].upper() or "PRD"
        return self.db.next_sequence("product_sku", prefix=f"{letters}-", padding=4)

    def lookup(self, term: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Search by name, generic or barcode - used by the dispensing screen."""
        self._check("view")
        term = (term or "").strip()
        if len(term) < 2:
            return []
        like = f"%{term}%"
        return self.db.query(
            "SELECT id, sku, name, generic_name, strength, dosage_form, unit, "
            "sale_price_paisa, stock_qty, requires_rx, is_controlled FROM products "
            "WHERE is_active = 1 AND (name LIKE ? OR generic_name LIKE ? OR sku LIKE ? "
            "OR barcode = ?) ORDER BY name LIMIT ?",
            (like, like, like, term, max(1, min(limit, 100))))

    # ------------------------------------------------------------------
    def receive_stock(self, product_id: int, *, batch_no: str, quantity: Any,
                      unit_cost: Any, expiry: date | str | None = None,
                      supplier_id: int | None = None, grn_no: str = "",
                      reference: str = "", reference_id: int | None = None) -> int:
        """Record stock arriving, creating or topping up a batch."""
        self.ctx.require("pharmacy.purchase", what="receive stock")
        qty = validate_range(quantity, field="quantity", minimum=0.0001, maximum=1_000_000,
                             allow_empty=False)
        cost = validate_range(unit_cost, field="unit_cost", minimum=0, maximum=10_000_000,
                              allow_empty=True)
        if qty is None or float(qty) <= 0:
            raise ValidationError("Quantity must be greater than zero", field="quantity")
        batch = (batch_no or "").strip()
        if not batch:
            raise ValidationError("A batch number is required", field="batch_no")
        expiry_text = to_db_date(expiry) if expiry else None
        if expiry_text:
            expiry_date = from_db_date(expiry_text)
            if expiry_date and expiry_date <= today():
                raise ValidationError("Expiry date must be in the future", field="expiry_date",
                                      user_message="That batch has already expired.")
        if not self.exists(int(product_id)):
            raise NotFoundError("That product does not exist")

        with self.db.transaction():
            batch_id = self.db.insert("stock_batches", {
                "product_id": int(product_id), "batch_no": batch[:60],
                "expiry_date": expiry_text, "qty_received": float(qty),
                "qty_remaining": float(qty),
                "unit_cost_paisa": int(cost or 0), "supplier_id": supplier_id,
                "grn_no": (grn_no or None), "received_at": to_iso(today()),
            })
            self._movement(int(product_id), batch_id, "IN", float(qty), int(cost or 0),
                           reference or "purchase", reference_id,
                           f"Received batch {batch}")
            self._refresh_stock(int(product_id))
        self._audit("stock_received", product_id,
                    summary=f"+{qty} of product #{product_id} (batch {batch})")
        return batch_id

    def dispense(self, product_id: int, quantity: Any, *, reference: str = "prescription",
                 reference_id: int | None = None, notes: str = "") -> dict[str, Any]:
        """Take stock out, oldest-expiring batch first (FEFO)."""
        self.ctx.require("pharmacy.dispense", what="dispense medicine")
        qty = validate_range(quantity, field="quantity", minimum=0.0001, maximum=1_000_000,
                             allow_empty=False)
        if qty is None or float(qty) <= 0:
            raise ValidationError("Quantity must be greater than zero", field="quantity")
        needed = float(qty)
        product = self.db.get(self.table, int(product_id))
        available = self.available_qty(int(product_id))
        if needed > available:
            raise ValidationError(
                f"Only {available:g} of {product['name']} in stock",
                field="quantity",
                user_message=f"Insufficient stock. Only {available:g} "
                             f"{product['unit']} available.")

        consumed: list[dict[str, Any]] = []
        with self.db.transaction():
            for batch in self.db.query(
                    "SELECT * FROM stock_batches WHERE product_id = ? AND qty_remaining > 0 "
                    "AND is_quarantined = 0 "
                    # Expired stock must not be dispensed even before the nightly
                    # expiry job has zeroed the batch.
                    "AND (expiry_date IS NULL OR expiry_date >= ?) "
                    "ORDER BY (expiry_date IS NULL), expiry_date, received_at",
                    (int(product_id), to_db_date(today()))):
                if needed <= 0:
                    break
                take = min(needed, float(batch["qty_remaining"]))
                self.db.execute(
                    "UPDATE stock_batches SET qty_remaining = qty_remaining - ? WHERE id = ?",
                    (take, batch["id"]))
                self._movement(int(product_id), batch["id"], "OUT", -take,
                               int(batch["unit_cost_paisa"]), reference, reference_id,
                               notes or f"Dispensed from batch {batch['batch_no']}")
                consumed.append({"batch_no": batch["batch_no"], "quantity": take,
                                 "expiry": batch["expiry_date"]})
                needed -= take
            self._refresh_stock(int(product_id))
        self._audit("dispensed", product_id,
                    summary=f"-{qty} of {product['name']}",
                    details={"batches": consumed, "reference_id": reference_id})
        return {"product_id": int(product_id), "quantity": float(qty), "batches": consumed}

    def adjust(self, product_id: int, delta: Any, *, reason: str = "ADJUST",
               notes: str = "", batch_id: int | None = None) -> int:
        """Manual correction (breakage, count error). Requires an explicit reason."""
        self.ctx.require("pharmacy.adjust_stock", what="adjust stock")
        delta_value = validate_range(delta, field="quantity", minimum=-1_000_000,
                                     maximum=1_000_000, allow_empty=False)
        if delta_value is None or float(delta_value) == 0:
            raise ValidationError("Adjustment cannot be zero", field="quantity")
        if reason not in MOVEMENT_TYPES:
            raise ValidationError(f"Unknown adjustment type {reason!r}", field="reason")
        if not (notes or "").strip():
            raise ValidationError("A reason note is required for a stock adjustment",
                                  field="notes")
        with self.db.transaction():
            if batch_id:
                self.db.execute(
                    "UPDATE stock_batches SET qty_remaining = MAX(0, qty_remaining + ?) "
                    "WHERE id = ?", (float(delta_value), int(batch_id)))
            elif delta_value < 0:
                # A write-down with no batch named still has to leave stock,
                # otherwise the movement is recorded but the count never moves.
                # Draw down first-expiry-first-out, skipping quarantined stock.
                remaining = abs(float(delta_value))
                for batch in self.db.query(
                        "SELECT id, qty_remaining FROM stock_batches WHERE product_id = ? "
                        "AND qty_remaining > 0 AND is_quarantined = 0 ORDER BY "
                        "(expiry_date IS NULL), expiry_date", (int(product_id),)):
                    take = min(remaining, float(batch["qty_remaining"]))
                    self.db.execute(
                        "UPDATE stock_batches SET qty_remaining = qty_remaining - ? "
                        "WHERE id = ?", (take, int(batch["id"])))
                    remaining -= take
                    if remaining <= 0:
                        break
                if remaining > 0:
                    raise ValidationError(
                        f"Only {float(delta_value) + remaining:g} of the "
                        f"{abs(float(delta_value)):g} written off is in stock",
                        field="quantity")
            else:
                # A write-up is credited to the newest usable batch.
                batch = self.db.query_one(
                    "SELECT id FROM stock_batches WHERE product_id = ? "
                    "AND is_quarantined = 0 ORDER BY received_at DESC, id DESC LIMIT 1",
                    (int(product_id),))
                if batch is None:
                    raise ValidationError(
                        "Receive the stock into a batch before adjusting it upwards",
                        field="quantity")
                batch_id = int(batch["id"])
                self.db.execute(
                    "UPDATE stock_batches SET qty_remaining = qty_remaining + ? "
                    "WHERE id = ?", (float(delta_value), int(batch_id)))
            self._movement(int(product_id), batch_id, reason, float(delta_value), 0,
                           "adjustment", None, notes[:300])
            self._refresh_stock(int(product_id))
        self._audit("stock_adjusted", product_id, severity="WARNING",
                    summary=f"{delta_value:+g} on product #{product_id}: {notes[:120]}")
        return int(delta_value)

    def expire_stock(self, *, as_of: date | None = None) -> int:
        """Zero out batches past their expiry date. Run nightly by the scheduler."""
        self.ctx.require("pharmacy.adjust_stock", what="expire stock")
        cutoff = to_db_date(as_of or today())
        batches = self.db.query(
            "SELECT id, product_id, batch_no, qty_remaining FROM stock_batches "
            "WHERE expiry_date IS NOT NULL AND expiry_date < ? AND qty_remaining > 0",
            (cutoff,))
        with self.db.transaction():
            for batch in batches:
                self.db.execute("UPDATE stock_batches SET qty_remaining = 0 WHERE id = ?",
                                (batch["id"],))
                self._movement(batch["product_id"], batch["id"], "EXPIRE",
                               -float(batch["qty_remaining"]), 0, "expiry", None,
                               f"Batch {batch['batch_no']} expired")
            for product_id in {b["product_id"] for b in batches}:
                self._refresh_stock(int(product_id))
        if batches:
            self._audit("stock_expired", None, severity="WARNING",
                        summary=f"Expired {len(batches)} batch(es)")
        return len(batches)

    # ------------------------------------------------------------------
    def _movement(self, product_id: int, batch_id: int | None, movement_type: str,
                  quantity: float, unit_cost: int, reference: str,
                  reference_id: int | None, reason: str) -> None:
        self.db.insert("stock_movements", {
            "product_id": product_id, "batch_id": batch_id,
            "movement_type": movement_type, "quantity": float(quantity),
            "unit_cost_paisa": int(unit_cost), "ref_type": reference,
            "ref_id": reference_id, "reason": reason[:300],
            "moved_at": to_iso(today()), "moved_by": self.ctx.user_id,
        })

    def _refresh_stock(self, product_id: int) -> float:
        total = float(self.db.scalar(
            "SELECT COALESCE(SUM(qty_remaining), 0) FROM stock_batches WHERE product_id = ?",
            (int(product_id),), 0) or 0)
        self.db.execute("UPDATE products SET stock_qty = ? WHERE id = ?",
                        (total, int(product_id)))
        return total

    def available_qty(self, product_id: int) -> float:
        """Stock that can actually be dispensed right now.

        Quarantined batches and batches already past their expiry date are
        excluded, so this matches what :meth:`dispense` is willing to draw and
        the counter never promises medicine it cannot hand over.
        """
        return float(self.db.scalar(
            "SELECT COALESCE(SUM(qty_remaining), 0) FROM stock_batches "
            "WHERE product_id = ? AND is_quarantined = 0 "
            "AND (expiry_date IS NULL OR expiry_date >= ?)",
            (int(product_id), to_db_date(today())), 0) or 0)

    def batches_for(self, product_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT b.*, s.name AS supplier_name FROM stock_batches b "
            "LEFT JOIN suppliers s ON s.id = b.supplier_id WHERE b.product_id = ? "
            "ORDER BY (b.expiry_date IS NULL), b.expiry_date", (int(product_id),))

    # ------------------------------------------------------------------
    def low_stock(self, *, limit: int = 100) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT id, sku, name, unit, stock_qty, reorder_level, sale_price_paisa "
            "FROM products WHERE is_active = 1 AND stock_qty <= reorder_level "
            "ORDER BY (stock_qty - reorder_level), name LIMIT ?",
            (max(1, min(limit, 500)),))

    def expiring_soon(self, *, days: int = 90, limit: int = 100) -> list[dict[str, Any]]:
        self._check("view")
        cutoff = (today() + timedelta(days=max(1, days))).isoformat()
        return self.db.query(
            "SELECT b.id, b.batch_no, b.expiry_date, b.qty_remaining, b.unit_cost_paisa, "
            "p.id AS product_id, p.name, p.sku, p.unit FROM stock_batches b "
            "JOIN products p ON p.id = b.product_id WHERE b.qty_remaining > 0 "
            "AND b.expiry_date IS NOT NULL AND b.expiry_date <= ? "
            "ORDER BY b.expiry_date LIMIT ?", (cutoff, max(1, min(limit, 500))))

    def valuation(self) -> dict[str, Any]:
        self.ctx.require("reports.financial", what="view stock valuation")
        at_cost = int(self.db.scalar(
            "SELECT COALESCE(SUM(b.qty_remaining * b.unit_cost_paisa), 0) "
            "FROM stock_batches b", default=0) or 0)
        at_retail = int(self.db.scalar(
            "SELECT COALESCE(SUM(b.qty_remaining * p.sale_price_paisa), 0) "
            "FROM stock_batches b JOIN products p ON p.id = b.product_id", default=0) or 0)
        return {
            "stock_value_cost_paisa": at_cost,
            "stock_value_retail_paisa": at_retail,
            "potential_margin_paisa": at_retail - at_cost,
            "product_count": self.count("is_active = 1"),
            "batch_count": int(self.db.scalar("SELECT COUNT(*) FROM stock_batches", default=0)),
        }

    def movements(self, *, product_id: int | None = None, limit: int = 200,
                  movement_type: str | None = None) -> list[dict[str, Any]]:
        self._check("view")
        clauses: list[str] = []
        params: list[Any] = []
        if product_id:
            clauses.append("m.product_id = ?")
            params.append(int(product_id))
        if movement_type:
            clauses.append("m.movement_type = ?")
            params.append(movement_type)
        clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 2000)))
        return self.db.query(
            "SELECT m.*, p.name AS product_name, p.sku, u.display_name AS user_name "
            "FROM stock_movements m JOIN products p ON p.id = m.product_id "
            f"LEFT JOIN users u ON u.id = m.moved_by {clause} "
            "ORDER BY m.moved_at DESC, m.id DESC LIMIT ?", params)

    def statistics(self) -> dict[str, Any]:
        return {
            "low_stock": int(self.db.scalar(
                "SELECT COUNT(*) FROM products WHERE is_active = 1 "
                "AND stock_qty <= reorder_level", default=0)),
            "expiring_90d": len(self.expiring_soon(days=90, limit=500)),
            "out_of_stock": int(self.db.scalar(
                "SELECT COUNT(*) FROM products WHERE is_active = 1 AND stock_qty <= 0",
                default=0)),
            **self.valuation(),
        }


class PurchaseOrderService(BaseService):
    table: ClassVar[str] = "purchase_orders"
    permission_prefix: ClassVar[str] = "pharmacy"
    title_column: ClassVar[str] = "po_no"
    search_columns: ClassVar[tuple[str, ...]] = ("po_no", "notes")
    default_sort: ClassVar[str] = "order_date"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("supplier_id", "Supplier", "integer", required=True),
        Field("order_date", "Order date", "date"),
        Field("expected_date", "Expected date", "date"),
        Field("notes", "Notes", "text", max_len=500),
    )

    def create_order(self, header: dict[str, Any],
                     items: list[dict[str, Any]]) -> int:
        self.ctx.require("pharmacy.purchase", what="raise a purchase order")
        payload = self._validate(header)
        if not items:
            raise ValidationError("Add at least one product to the order", field="items")
        payload["po_no"] = self.db.next_sequence(
            f"po_{today().year}", prefix=f"PO-{today().year}-", padding=4)
        payload["order_date"] = payload.get("order_date") or today().isoformat()
        payload["status"] = "ordered"
        payload["created_by"] = self.ctx.user_id
        subtotal = 0
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            for item in items:
                product_id = int(item["product_id"])
                qty = float(validate_range(item.get("quantity"), field="quantity",
                                           minimum=0.0001, maximum=1_000_000) or 0)
                cost = int(validate_range(item.get("unit_cost_paisa", 0), field="unit_cost",
                                          minimum=0, maximum=10_000_000,
                                          allow_empty=True) or 0)
                line = int(round(qty * cost))
                subtotal += line
                self.db.insert("purchase_order_items", {
                    "po_id": row_id, "product_id": product_id, "quantity": qty,
                    "unit_cost_paisa": cost, "line_total_paisa": line,
                })
            self.db.update(self.table, row_id, {"subtotal_paisa": subtotal,
                                                "total_paisa": subtotal})
        self._audit("po_created", row_id, summary=f"Purchase order {payload['po_no']}")
        return row_id

    def receive(self, po_id: int, items: list[dict[str, Any]]) -> dict[str, int]:
        """Receive goods against a purchase order and put them into stock."""
        self.ctx.require("pharmacy.purchase", what="receive a purchase order")
        order = self.db.get(self.table, int(po_id))
        if order["status"] in ("received", "cancelled"):
            raise ValidationError(f"This order is already {order['status']}",
                                  user_message="This purchase order is already closed.")
        products = ProductService(self.ctx)
        received: dict[str, int] = {}
        with self.db.transaction():
            for item in items:
                product_id = int(item["product_id"])
                qty = float(validate_range(item.get("quantity"), field="quantity",
                                           minimum=0.0001, maximum=1_000_000) or 0)
                cost = int(validate_range(item.get("unit_cost_paisa", 0), field="unit_cost",
                                          minimum=0, maximum=10_000_000,
                                          allow_empty=True) or 0)
                products.receive_stock(
                    product_id, batch_no=str(item.get("batch_no") or order["po_no"]),
                    quantity=qty, unit_cost=cost, expiry=item.get("expiry_date"),
                    supplier_id=order["supplier_id"], grn_no=order["po_no"],
                    reference="purchase_order", reference_id=int(po_id))
                self.db.execute(
                    "UPDATE purchase_order_items SET received_qty = received_qty + ? "
                    "WHERE po_id = ? AND product_id = ?", (qty, int(po_id), product_id))
                received[str(product_id)] = received.get(str(product_id), 0) + int(qty)
            pending = self.db.scalar(
                "SELECT COUNT(*) FROM purchase_order_items WHERE po_id = ? "
                "AND received_qty < quantity", (int(po_id),), 0)
            self.db.update(self.table, int(po_id),
                           {"status": "received" if not pending else "partial"})
        self._audit("po_received", po_id, summary=f"Received goods on {order['po_no']}",
                    details={"received": received})
        return received

    def items(self, po_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT i.*, p.name, p.sku, p.unit FROM purchase_order_items i "
            "JOIN products p ON p.id = i.product_id WHERE i.po_id = ? ORDER BY i.id",
            (int(po_id),))
