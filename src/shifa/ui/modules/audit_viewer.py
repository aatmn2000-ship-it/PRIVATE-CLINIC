"""Audit trail viewer."""

from __future__ import annotations

from shifa.ui.modules._base import BaseModule

__all__ = ["AuditModule"]


class AuditModule(BaseModule):
    id = "audit"
    title = "Audit Trail"

    def build(self):
        from PySide6.QtWidgets import (
            QHBoxLayout,
            QLabel,
            QLineEdit,
            QPushButton,
            QTableWidget,
            QTableWidgetItem,
            QVBoxLayout,
            QWidget,
        )

        root = QWidget()
        layout = QVBoxLayout(root)
        title = QLabel("Audit Trail")
        title.setProperty("role", "title")
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by action, user or summary")
        self.search.setClearButtonEnabled(True)
        run = QPushButton("Search")
        run.setProperty("role", "primary")
        run.clicked.connect(self.reload)
        verify = QPushButton("Verify integrity")
        verify.clicked.connect(self.verify)
        bar.addWidget(self.search, 1)
        bar.addWidget(run)
        bar.addWidget(verify)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["When", "User", "Action", "Entity", "Summary", "Severity"])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.status = QLabel("")
        self.status.setProperty("role", "muted")
        layout.addWidget(title)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._item = QTableWidgetItem
        return root

    def reload(self) -> None:
        from shifa.security.audit import AuditTrail

        term = self.search.text().strip()
        trail = AuditTrail(self.context.db)
        entries = trail.query(limit=300, search=term or None,
                              action=term or None if False else None)
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            values = [entry.at, entry.username or "system", entry.action,
                      f"{entry.entity or ''} {entry.entity_id or ''}".strip(),
                      entry.summary or "", entry.severity]
            for col, value in enumerate(values):
                self.table.setItem(row, col, self._item(str(value)))
        self.table.resizeColumnsToContents()
        self.status.setText(f"{len(entries)} entr(ies) shown")

    def verify(self) -> None:
        from shifa.security.audit import AuditTrail

        result = AuditTrail(self.context.db).verify_chain()
        if result["intact"]:
            self.status.setText(
                f"Audit chain intact - {result['checked']} entries verified.")
        else:
            self.status.setText(
                f"AUDIT CHAIN BROKEN at entry {result['broken_at_id']} "
                f"({result['entries_without_hash']} without a hash).")

    def activate(self) -> None:
        self.reload()
