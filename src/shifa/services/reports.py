"""Reporting and analytics.

Every report is a read-only query returning plain dictionaries so the same code
serves the UI, CSV/PDF export and the LAN API.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from shifa.core.timeutil import month_key, to_db_date, today
from shifa.core.validation import safe_filename
from shifa.services.base import ServiceContext

__all__ = ["REPORTS", "ReportService"]


class ReportService:
    """Named reports with a uniform signature."""

    def __init__(self, context: ServiceContext) -> None:
        self.ctx = context
        self.db = context.db

    # ------------------------------------------------------------------
    def run(self, name: str, **params: Any) -> dict[str, Any]:
        handler: Callable[..., dict[str, Any]] | None = getattr(self, f"report_{name}", None)
        if handler is None:
            from shifa.core.exceptions import NotFoundError

            raise NotFoundError(f"Unknown report {name!r}",
                                user_message="That report does not exist.")
        self.ctx.require("reports.view", what="run a report")
        return handler(**params)

    @staticmethod
    def available() -> list[dict[str, str]]:
        return [{"key": key, "title": title, "permission": permission}
                for key, title, permission in REPORTS]

    # ------------------------------------------------------------------
    def report_daily_summary(self, day: date | str | None = None) -> dict[str, Any]:
        """One clinic day: patients, revenue, stock and lab activity."""
        from shifa.services.appointments import AppointmentService
        from shifa.services.billing import InvoiceService

        day = day if isinstance(day, date) else (day or today().isoformat())
        day_text = day.isoformat() if isinstance(day, date) else str(day)[:10]
        invoices = InvoiceService(self.ctx)
        return {
            "title": f"Daily summary - {day_text}",
            "date": day_text,
            "billing": invoices.daily_summary(day if isinstance(day, date) else None),
            "appointments": AppointmentService(self.ctx).statistics(day_text),
            "patients": {
                "new": int(self.db.scalar(
                    "SELECT COUNT(*) FROM patients "
                    "WHERE date(substr(created_at,1,10)) = ?",
                    (day_text,), 0) or 0),
                "seen": int(self.db.scalar(
                    "SELECT COUNT(DISTINCT patient_id) FROM encounters WHERE visit_date = ?",
                    (day_text,), 0) or 0),
            },
            "lab": int(self.db.scalar(
                "SELECT COUNT(*) FROM lab_tests WHERE date(substr(ordered_at,1,10)) = ?",
                (day_text,), 0) or 0),
            "expenses": int(self.db.scalar(
                "SELECT COALESCE(SUM(amount_paisa),0) FROM expenses WHERE expense_date = ?",
                (day_text,), 0) or 0),
        }

    def report_revenue(self, *, since: date | None = None,
                       until: date | None = None) -> dict[str, Any]:
        self.ctx.require("reports.financial", what="view revenue")
        start = to_db_date(since or (today() - timedelta(days=30)))
        end = to_db_date(until or today())
        rows = self.db.query(
            "SELECT invoice_date AS day, COUNT(*) AS invoices, "
            "COALESCE(SUM(grand_total_paisa),0) AS billed, "
            "COALESCE(SUM(discount_paisa),0) AS discount, "
            "COALESCE(SUM(paid_paisa),0) AS collected FROM invoices "
            "WHERE invoice_date BETWEEN ? AND ? AND status <> 'cancelled' "
            "GROUP BY invoice_date ORDER BY invoice_date", (start, end))
        totals = {
            "invoices": sum(int(r["invoices"]) for r in rows),
            "billed_paisa": sum(int(r["billed"]) for r in rows),
            "discount_paisa": sum(int(r["discount"]) for r in rows),
            "collected_paisa": sum(int(r["collected"]) for r in rows),
        }
        totals["outstanding_paisa"] = totals["billed_paisa"] - totals["collected_paisa"]
        return {"title": f"Revenue {start} to {end}", "since": start, "until": end,
                "rows": rows, "totals": totals,
                "columns": [("day", "Date"), ("invoices", "Invoices"),
                            ("billed", "Billed (PKR)"), ("discount", "Discount (PKR)"),
                            ("collected", "Collected (PKR)")]
                }

    def report_income_statement(self, *, year: int | None = None,
                                month: int | None = None) -> dict[str, Any]:
        self.ctx.require("reports.financial", what="view the income statement")
        period = (f"{year:04d}-{month:02d}" if year and month else month_key())
        income = self.db.query(
            "SELECT COALESCE(SUM(amount_paisa),0) AS total FROM payments "
            "WHERE strftime('%Y-%m', substr(paid_at,1,10)) = ? AND is_refund = 0", (period,))
        expenses = self.db.query(
            "SELECT category, COALESCE(SUM(amount_paisa),0) AS total, COUNT(*) AS n "
            "FROM expenses WHERE strftime('%Y-%m', expense_date) = ? "
            "GROUP BY category ORDER BY total DESC", (period,))
        total_income = int(income[0]["total"] or 0)
        total_expense = sum(int(r["total"]) for r in expenses)
        return {
            "title": f"Income statement - {period}",
            "period": period,
            "income_paisa": total_income,
            "expenses_paisa": total_expense,
            "net_paisa": total_income - total_expense,
            "expense_breakdown": expenses,
            "margin": (round((total_income - total_expense) / total_income, 4)
                       if total_income else 0.0),
        }

    def report_patients(self, *, since: date | None = None,
                        until: date | None = None) -> dict[str, Any]:
        start = to_db_date(since or (today() - timedelta(days=365)))
        end = to_db_date(until or today())
        by_month = self.db.query(
            "SELECT strftime('%Y-%m', substr(created_at,1,10)) AS month, "
            "COUNT(*) AS n FROM patients "
            "WHERE date(substr(created_at,1,10)) BETWEEN ? AND ? "
            "GROUP BY month ORDER BY month",
            (start, end))
        by_gender = self.db.query(
            "SELECT gender, COUNT(*) AS n FROM patients WHERE is_archived = 0 "
            "GROUP BY gender ORDER BY n DESC")
        by_age = self.db.query(
            "SELECT CASE WHEN age_years IS NULL THEN 'unknown' "
            "WHEN age_years < 13 THEN '0-12' WHEN age_years < 20 THEN '13-19' "
            "WHEN age_years < 40 THEN '20-39' WHEN age_years < 60 THEN '40-59' "
            "ELSE '60+' END AS band, COUNT(*) AS n FROM patients WHERE is_archived = 0 "
            "GROUP BY band ORDER BY n")
        return {"title": f"Patient demographics {start} to {end}", "since": start,
                "until": end, "total": int(self.db.scalar(
                    "SELECT COUNT(*) FROM patients WHERE is_archived = 0", default=0) or 0),
                "by_month": by_month, "by_gender": by_gender, "by_age": by_age}

    def report_top_diagnoses(self, *, limit: int = 20,
                             since: date | None = None) -> dict[str, Any]:
        self.ctx.require("reports.clinical", what="view diagnosis statistics")
        start = to_db_date(since or (today() - timedelta(days=90)))
        rows = self.db.query(
            "SELECT COALESCE(NULLIF(TRIM(diagnosis_text), ''), '(not recorded)') "
            "AS diagnosis, COUNT(*) AS n FROM encounters WHERE visit_date >= ? "
            "GROUP BY diagnosis ORDER BY n DESC LIMIT ?", (start, max(1, min(limit, 200))))
        return {"title": f"Top diagnoses since {start}", "since": start, "rows": rows,
                "columns": [("diagnosis", "Diagnosis"), ("n", "Cases")]}

    def report_stock(self) -> dict[str, Any]:
        from shifa.services.pharmacy import ProductService

        products = ProductService(self.ctx)
        return {"title": "Stock report", "low_stock": products.low_stock(limit=200),
                "expiring": products.expiring_soon(days=120, limit=200),
                "valuation": products.valuation()}

    def report_outstanding(self) -> dict[str, Any]:
        self.ctx.require("reports.financial", what="view outstanding balances")
        rows = self.db.query(
            "SELECT p.mr_number, p.first_name, p.last_name, p.balance_paisa, "
            "COUNT(i.id) AS invoices FROM patients p JOIN invoices i ON i.patient_id = p.id "
            "WHERE i.status IN ('unpaid','partial') GROUP BY p.id "
            "ORDER BY p.balance_paisa DESC LIMIT 500")
        return {"title": "Outstanding balances", "rows": rows,
                "total_paisa": sum(int(r["balance_paisa"]) for r in rows),
                "columns": [("mr_number", "MR No"), ("first_name", "First name"),
                            ("last_name", "Last name"), ("invoices", "Invoices"),
                            ("balance_paisa", "Balance (PKR)")]}

    def report_staff_performance(self, *, days: int = 30) -> dict[str, Any]:
        since = (today() - timedelta(days=max(1, days))).isoformat()
        rows = self.db.query(
            "SELECT d.id, d.full_name, COUNT(a.id) AS appointments, "
            "COALESCE(SUM(a.fee_paid_paisa),0) AS fees FROM doctors d "
            "LEFT JOIN appointments a ON a.doctor_id = d.id AND "
            "date(substr(a.scheduled_at,1,10)) >= ? AND a.status = 'completed' "
            "GROUP BY d.id ORDER BY appointments DESC", (since,))
        return {"title": f"Doctor performance - last {days} days", "days": days,
                "rows": rows,
                "columns": [("full_name", "Doctor"), ("appointments", "Completed"),
                            ("fees", "Fees (PKR)")]}

    def report_audit_summary(self) -> dict[str, Any]:
        self.ctx.require("audit.view", what="view the audit summary")
        from shifa.security.audit import AuditTrail

        trail = AuditTrail(self.db)
        return {"title": "Audit summary", **trail.stats(),
                "integrity": trail.verify_chain()}

    # ------------------------------------------------------------------
    def export_csv(self, name: str, directory: Path | str, **params: Any) -> Path:
        """Run a report and write its row data to a CSV file."""
        self.ctx.require("reports.export", what="export a report")
        data = self.run(name, **params)
        rows = data.get("rows") or data.get("low_stock") or data.get("expiring") or []
        columns = [key for key, _label in data.get("columns", [])] or (
            list(rows[0]) if rows else [])
        target_dir = Path(directory)
        target_dir.mkdir(parents=True, exist_ok=True)
        filename = safe_filename(f"{name}_{today().isoformat()}.csv", fallback="report")
        target = target_dir / filename
        with target.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns or ["report", "value"])
            for row in rows:
                if isinstance(row, dict):
                    writer.writerow([row.get(c, "") for c in columns] or list(row.values()))
                else:
                    writer.writerow([row])
        self.ctx.log("reports.exported", entity="report", entity_id=name,
                     summary=f"Exported {name} to {target.name}")
        return target


#: ``(key, display title, required permission)``
REPORTS: tuple[tuple[str, str, str], ...] = (
    ("daily_summary", "Daily summary", "reports.view"),
    ("revenue", "Revenue", "reports.financial"),
    ("income_statement", "Income statement", "reports.financial"),
    ("patients", "Patient demographics", "reports.view"),
    ("top_diagnoses", "Top diagnoses", "reports.clinical"),
    ("stock", "Stock and expiry", "reports.view"),
    ("outstanding", "Outstanding balances", "reports.financial"),
    ("staff_performance", "Doctor performance", "reports.view"),
    ("audit_summary", "Audit summary", "audit.view"),
)
