"""Laboratory: panels, test orders, results and reporting."""

from __future__ import annotations

from typing import Any, ClassVar

from shifa.core.exceptions import NotFoundError, ValidationError
from shifa.core.timeutil import to_iso, today
from shifa.core.validation import Field, validate_range
from shifa.services.base import BaseService, ServiceContext

__all__ = ["LAB_STATUSES", "LabPanelService", "LabService"]

LAB_STATUSES = ("ordered", "collected", "in_process", "reported", "cancelled")


class LabPanelService(BaseService):
    table: ClassVar[str] = "lab_panels"
    permission_prefix: ClassVar[str] = "lab"
    title_column: ClassVar[str] = "name"
    search_columns: ClassVar[tuple[str, ...]] = ("code", "name", "category")
    default_sort: ClassVar[str] = "name"
    default_sort_dir: ClassVar[str] = "ASC"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("code", "Code", "text", required=True, max_len=30),
        Field("name", "Test name", "name", required=True),
        Field("category", "Category", "text", max_len=60),
        Field("sample_type", "Sample type", "text", max_len=40),
        Field("price_paisa", "Price", "money"),
        Field("turnaround_h", "Turnaround (hours)", "integer", minimum=1, maximum=720),
        Field("unit", "Unit", "text", max_len=30),
        Field("ref_range", "Reference range", "text", max_len=120),
        Field("components", "Components", "multiline"),
    )

    def create(self, data: dict[str, Any], **kwargs: Any) -> int:
        payload = self._validate(data)
        self.assert_unique("code", payload.get("code"), message="That test code exists")
        return super().create({**data, **payload}, **kwargs)

    def active(self) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM lab_panels WHERE is_active = 1 ORDER BY category, name")


class LabService(BaseService):
    table: ClassVar[str] = "lab_tests"
    permission_prefix: ClassVar[str] = "lab"
    title_column: ClassVar[str] = "test_no"
    search_columns: ClassVar[tuple[str, ...]] = ("test_no", "test_name", "interpretation")
    default_sort: ClassVar[str] = "ordered_at"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "test_no", "patient_id", "test_name", "status", "priority",
        "ordered_at", "reported_at", "result_value", "result_unit", "is_abnormal",
        "price_paisa",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("patient_id", "Patient", "integer", required=True),
        Field("encounter_id", "Encounter", "integer"),
        Field("panel_id", "Panel", "integer"),
        Field("test_name", "Test name", "text", required=True, max_len=160),
        Field("sample_type", "Sample type", "text", max_len=40),
        Field("priority", "Priority", "choice", choices=("routine", "urgent", "stat")),
        Field("price_paisa", "Price", "money"),
        # ref_range drives the abnormal flag in enter_result(), so it has to be
        # an accepted field or validation drops it and nothing is ever flagged.
        Field("ref_range", "Reference range", "text", max_len=120),
        Field("unit", "Unit", "text", max_len=30),
    )

    def __init__(self, context: ServiceContext) -> None:
        super().__init__(context)
        self.panels = LabPanelService(context)

    # ------------------------------------------------------------------
    def _new_test_no(self) -> str:
        return self.db.next_sequence(
            f"lab_{today().year}{today().month:02d}",
            prefix=f"LAB{today().strftime('%y%m')}-", padding=4)

    def create(self, data: dict[str, Any], *, audit: bool = True,
               extra: dict[str, Any] | None = None) -> int:
        """Create one test directly, allocating the tracking number.

        ``test_no`` is not a declared form field, so it has to be passed
        through ``extra`` - anything merged into ``data`` is stripped by
        validation and would hit the NOT NULL constraint.
        """
        payload = {
            "test_no": self._new_test_no(),
            "ordered_at": to_iso(today()),
            "ordered_by": self.ctx.user_id,
            "status": "ordered",
            "priority": "routine",
        }
        payload.update(extra or {})
        return super().create(data, audit=audit, extra=payload)

    # ------------------------------------------------------------------
    def order(self, header: dict[str, Any], *, panel_ids: list[int] | None = None,
              bill: bool = False) -> list[int]:
        """Order one test, or a whole set of panels at once."""
        self.ctx.require("lab.order", what="order a lab test")
        patient_id = int(header.get("patient_id") or 0)
        if not self.db.exists("patients", "id = ?", (patient_id,)):
            raise NotFoundError("That patient does not exist")

        orders: list[dict[str, Any]] = []
        if panel_ids:
            for panel_id in panel_ids:
                panel = self.db.query_one("SELECT * FROM lab_panels WHERE id = ?",
                                          (int(panel_id),))
                if panel is None:
                    raise NotFoundError(f"Lab panel #{panel_id} does not exist")
                orders.append({**header, "panel_id": panel["id"],
                               "test_name": panel["name"],
                               "sample_type": panel.get("sample_type"),
                               "price_paisa": panel["price_paisa"]})
        else:
            orders.append(header)

        created: list[int] = []
        with self.db.transaction():
            for entry in orders:
                payload = self._validate(entry)
                payload["test_no"] = self._new_test_no()
                payload["ordered_at"] = to_iso(today())
                payload["ordered_by"] = self.ctx.user_id
                payload["status"] = "ordered"
                payload.setdefault("priority", "routine")
                created.append(self.db.insert(self.table, payload))
        if bill and created:
            self._bill(created)
        self._audit("ordered", created[0] if created else None,
                    summary=f"Ordered {len(created)} test(s) for patient #{patient_id}")
        return created

    def _bill(self, test_ids: list[int]) -> int:
        """Add ordered tests to a new invoice for the patient."""
        from shifa.services.billing import InvoiceService

        rows = self.db.query(
            "SELECT id, patient_id, test_name, price_paisa FROM lab_tests "
            f"WHERE id IN ({','.join('?' * len(test_ids))})", test_ids)
        if not rows:
            return 0
        items = [{"description": r["test_name"], "quantity": 1,
                  "unit_price_paisa": r["price_paisa"], "category": "lab",
                  "ref_type": "lab_test", "ref_id": r["id"]} for r in rows]
        invoice_id = InvoiceService(self.ctx).create_invoice(
            {"patient_id": rows[0]["patient_id"], "notes": "Laboratory charges"}, items)
        self.db.execute(
            f"UPDATE lab_tests SET billed = 1, invoice_id = ? "
            f"WHERE id IN ({','.join('?' * len(test_ids))})", [invoice_id, *test_ids])
        return invoice_id

    # ------------------------------------------------------------------
    def collect(self, test_id: int, *, sample_type: str = "") -> int:
        self.ctx.require("lab.enter_result", what="mark a sample collected")
        return self.db.update(self.table, int(test_id), {
            "status": "collected", "sample_collected_at": to_iso(today()),
            **({"sample_type": sample_type[:40]} if sample_type else {})})

    def enter_result(self, test_id: int, *, value: str = "", numeric: Any = None,
                     unit: str = "", interpretation: str = "",
                     abnormal: bool | None = None) -> int:
        """Record a result. Abnormality is derived from the reference range when
        the caller does not state it explicitly."""
        self.ctx.require("lab.enter_result", what="enter a lab result")
        row = self.db.get(self.table, int(test_id))
        if row["status"] in ("reported", "cancelled"):
            raise ValidationError(f"Cannot edit a {row['status']} test",
                                  user_message="This test has already been reported.")
        if not str(value).strip() and numeric is None:
            raise ValidationError("Enter a result value", field="result_value")
        number = None
        if numeric is not None:
            number = validate_range(numeric, field="result_numeric", minimum=-1_000_000,
                                    maximum=1_000_000, allow_empty=True)
        flag = abnormal
        if flag is None and number is not None:
            flag = self._is_abnormal(float(number), row.get("ref_range"))
        return self.db.update(self.table, int(test_id), {
            "status": "in_process",
            "result_value": str(value)[:200] or None,
            "result_numeric": None if number is None else float(number),
            "result_unit": (unit or row.get("result_unit") or "")[:30] or None,
            "interpretation": (interpretation or "")[:1000] or None,
            "is_abnormal": 1 if flag else 0,
        })

    @staticmethod
    def _is_abnormal(value: float, ref_range: str | None) -> bool:
        """Parse ranges such as ``70-140``, ``< 5.5``, ``> 12`` or ``4.5 - 11.0``."""
        if not ref_range:
            return False
        text = str(ref_range).strip().lower().replace(" ", "")
        try:
            if text.startswith("<="):
                return value > float(text[2:])
            if text.startswith("<"):
                return value >= float(text[1:])
            if text.startswith(">="):
                return value < float(text[2:])
            if text.startswith(">"):
                return value <= float(text[1:])
            if "-" in text[1:] or (text.startswith("-") and "-" in text[1:]):
                low_text, _, high_text = text.partition("-")
                return not (float(low_text) <= value <= float(high_text))
        except ValueError:
            return False
        return False

    def report(self, test_id: int) -> int:
        self.ctx.require("lab.report", what="release a lab report")
        row = self.db.get(self.table, int(test_id))
        if not row.get("result_value") and row.get("result_numeric") is None:
            raise ValidationError("Enter a result before reporting",
                                  field="result_value",
                                  user_message="A result must be entered first.")
        changed = self.db.update(self.table, int(test_id), {
            "status": "reported", "reported_at": to_iso(today()),
            "reported_by": self.ctx.user_id})
        self._audit("reported", test_id, summary=f"Reported {row['test_no']}")
        return changed

    def cancel(self, test_id: int, reason: str) -> int:
        self.ctx.require("lab.delete", what="cancel a lab test")
        if not (reason or "").strip():
            raise ValidationError("A reason is required", field="reason")
        return self.db.update(self.table, int(test_id), {
            "status": "cancelled", "interpretation": f"Cancelled: {reason}"[:1000]})

    # ------------------------------------------------------------------
    def detail(self, test_id: int) -> dict[str, Any]:
        self._check("view")
        row = self.db.query_one(
            "SELECT t.*, p.mr_number, p.first_name, p.last_name, p.gender, p.dob, "
            "o.display_name AS ordered_by_name, r.display_name AS reported_by_name, "
            "l.ref_range AS panel_ref_range, l.unit AS panel_unit "
            "FROM lab_tests t JOIN patients p ON p.id = t.patient_id "
            "LEFT JOIN users o ON o.id = t.ordered_by "
            "LEFT JOIN users r ON r.id = t.reported_by "
            "LEFT JOIN lab_panels l ON l.id = t.panel_id WHERE t.id = ?", (int(test_id),))
        if row is None:
            raise NotFoundError(f"Lab test #{test_id} does not exist")
        row.setdefault("ref_range", row.pop("panel_ref_range", None) or row.get("ref_range"))
        return row

    def for_patient(self, patient_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM lab_tests WHERE patient_id = ? ORDER BY ordered_at DESC, id DESC "
            "LIMIT ?", (int(patient_id), max(1, min(limit, 500))))

    def pending(self, *, limit: int = 200) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT t.*, p.mr_number, p.first_name, p.last_name FROM lab_tests t "
            "JOIN patients p ON p.id = t.patient_id WHERE t.status IN "
            "('ordered','collected','in_process') ORDER BY "
            "CASE t.priority WHEN 'stat' THEN 0 WHEN 'urgent' THEN 1 ELSE 2 END, "
            "t.ordered_at LIMIT ?", (max(1, min(limit, 1000)),))

    def statistics(self) -> dict[str, Any]:
        by_status = {r["status"]: r["n"] for r in self.db.query(
            "SELECT status, COUNT(*) AS n FROM lab_tests GROUP BY status")}
        return {
            "total": int(self.db.scalar("SELECT COUNT(*) FROM lab_tests", default=0)),
            "pending": sum(by_status.get(s, 0)
                           for s in ("ordered", "collected", "in_process")),
            "reported": by_status.get("reported", 0),
            "abnormal": int(self.db.scalar(
                "SELECT COUNT(*) FROM lab_tests WHERE is_abnormal = 1", default=0)),
            "revenue_paisa": int(self.db.scalar(
                "SELECT COALESCE(SUM(price_paisa),0) FROM lab_tests "
                "WHERE status = 'reported'", default=0) or 0),
            "by_status": by_status,
        }
