"""Reports browser with CSV export."""

from __future__ import annotations

from shifa.ui.modules._base import BaseModule

__all__ = ["ReportsModule"]


class ReportsModule(BaseModule):
    id = "reports"
    title = "Reports"

    def build(self):
        from PySide6.QtWidgets import (
            QComboBox,
            QHBoxLayout,
            QLabel,
            QPushButton,
            QTableWidget,
            QVBoxLayout,
            QWidget,
        )

        root = QWidget()
        layout = QVBoxLayout(root)
        title = QLabel("Reports")
        title.setProperty("role", "title")
        bar = QHBoxLayout()
        self.chooser = QComboBox()
        for report in self.context.reports.available():
            self.chooser.addItem(report["title"], report["key"])
        run = QPushButton("Run")
        run.setProperty("role", "primary")
        run.clicked.connect(self.run_report)
        export = QPushButton("Export CSV")
        export.clicked.connect(self.export_csv)
        bar.addWidget(QLabel("Report:"))
        bar.addWidget(self.chooser, 1)
        bar.addWidget(run)
        bar.addWidget(export)
        self.table = QTableWidget(0, 1)
        self.status = QLabel("")
        self.status.setProperty("role", "muted")
        layout.addWidget(title)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._last = {}
        return root

    def run_report(self) -> None:
        from shifa.core.exceptions import ShifaError

        key = self.chooser.currentData()
        try:
            data = self.context.reports.run(key)
        except ShifaError as exc:
            self.status.setText(exc.user_message)
            return
        self._last = data
        rows = data.get("rows") or data.get("low_stock") or data.get("expiring") or []
        headers = [label for _k, label in data.get("columns", [])] or (
            list(rows[0]) if rows else ["result"])
        keys = [k for k, _label in data.get("columns", [])] or headers
        self.table.clear()
        self.table.setColumnCount(len(keys))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, column in enumerate(keys):
                value = row.get(column, "") if isinstance(row, dict) else row
                self.table.setItem(r, c, __import__("PySide6.QtWidgets",
                                                   fromlist=["QTableWidgetItem"]
                                                   ).QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        self.status.setText(f"{data.get('title', key)} - {len(rows)} row(s)")

    def export_csv(self) -> None:
        from shifa.core.exceptions import ShifaError

        key = self.chooser.currentData()
        try:
            path = self.context.reports.export_csv(key, self.context.settings.paths.exports)
        except ShifaError as exc:
            self.status.setText(exc.user_message)
            return
        self.status.setText(f"Exported to {path}")

    def activate(self) -> None:
        if not self.table.rowCount():
            self.run_report()
