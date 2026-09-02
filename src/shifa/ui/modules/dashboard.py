"""Dashboard: today at a glance."""

from __future__ import annotations

from shifa.core.validation import format_money
from shifa.ui.modules._base import BaseModule

__all__ = ["DashboardModule"]


class DashboardModule(BaseModule):
    id = "dashboard"
    title = "Dashboard"

    def build(self):
        from PySide6.QtWidgets import QGridLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

        root = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        self.title_label = QLabel(self.tr.tr("dash.today"))
        self.title_label.setProperty("role", "title")
        layout.addWidget(self.title_label)

        self.kpi_grid = QGridLayout()
        self.kpi_grid.setSpacing(12)
        layout.addLayout(self.kpi_grid)

        self.alerts_label = QLabel("")
        self.alerts_label.setWordWrap(True)
        self.alerts_label.setObjectName("Card")
        self.alerts_label.setStyleSheet("padding: 12px;")
        layout.addWidget(self.alerts_label)
        layout.addStretch(1)

        scroll.setWidget(inner)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        return root

    def _kpi(self, label: str, value: str, row: int, col: int) -> None:
        from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

        card = QFrame()
        card.setObjectName("Card")
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 12, 14, 12)
        value_label = QLabel(value)
        value_label.setObjectName("KpiValue")
        caption = QLabel(label)
        caption.setObjectName("KpiLabel")
        box.addWidget(value_label)
        box.addWidget(caption)
        self.kpi_grid.addWidget(card, row, col)

    def refresh(self) -> None:
        from shifa.core.timeutil import today

        ctx = self.context
        day = today()
        cards = []
        try:
            appointments = ctx.appointments.statistics(day)
            cards.append(("Appointments today", str(appointments.get("booked", 0))))
            cards.append(("Waiting", str(appointments.get("waiting", 0))))
        except Exception:
            cards.append(("Appointments today", "-"))
        try:
            billing = ctx.invoices.daily_summary(day)
            cards.append(("Billed today", format_money(billing["billed_paisa"])))
            cards.append(("Collected today", format_money(billing["collected_paisa"])))
        except Exception:
            cards.append(("Billed today", "-"))
        try:
            stats = ctx.patients.statistics()
            cards.append(("Total patients", str(stats["total"])))
            cards.append(("New today", str(stats["new_today"])))
        except Exception:
            cards.append(("Total patients", "-"))
        try:
            stock = ctx.products.statistics()
            cards.append(("Low stock items", str(stock["low_stock"])))
            cards.append(("Expiring (90d)", str(stock["expiring_90d"])))
        except Exception:
            pass

        while self.kpi_grid.count():
            item = self.kpi_grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for index, (label, value) in enumerate(cards):
            self._kpi(label, value, index // 4, index % 4)

        alerts = []
        try:
            low = ctx.products.low_stock(limit=5)
            if low:
                names = ", ".join(str(r["name"]) for r in low[:5])
                alerts.append(f"Low stock: {names}")
        except Exception:
            pass
        try:
            outstanding = ctx.patients.outstanding()
            if outstanding:
                alerts.append(f"{len(outstanding)} patient(s) with an unpaid balance")
        except Exception:
            pass
        try:
            for warning in (ctx.settings.environment.warnings if ctx.settings.environment
                            else []):
                alerts.append(warning)
        except Exception:
            pass
        self.alerts_label.setText(
            ("Alerts\n" + "\n".join(f"- {a}" for a in alerts)) if alerts
            else "No alerts. Everything looks normal.")

    def activate(self) -> None:
        self.refresh()
