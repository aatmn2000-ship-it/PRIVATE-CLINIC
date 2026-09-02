"""Backup and recovery."""

from __future__ import annotations

from shifa.ui.modules._base import BaseModule

__all__ = ["BackupModule"]


class BackupModule(BaseModule):
    id = "backup"
    title = "Backup & Recovery"

    def build(self):
        from PySide6.QtWidgets import (
            QHBoxLayout,
            QLabel,
            QPushButton,
            QTableWidget,
            QVBoxLayout,
            QWidget,
        )

        root = QWidget()
        layout = QVBoxLayout(root)
        title = QLabel("Backup & Recovery")
        title.setProperty("role", "title")
        bar = QHBoxLayout()
        create = QPushButton(self.tr.tr("backup.create"))
        create.setProperty("role", "primary")
        create.clicked.connect(self.create_backup)
        verify = QPushButton(self.tr.tr("backup.verify"))
        verify.clicked.connect(self.verify_latest)
        refresh = QPushButton(self.tr.tr("action.refresh"))
        refresh.clicked.connect(self.reload)
        bar.addWidget(create)
        bar.addWidget(verify)
        bar.addStretch(1)
        bar.addWidget(refresh)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["File", "Created", "Size", "Kind", "Encrypted"])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.status = QLabel("")
        self.status.setProperty("role", "muted")
        layout.addWidget(title)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._info = self.context.extra.get("backups") if hasattr(self.context, "extra") \
            else None
        return root

    @property
    def manager(self):
        return getattr(self.context, "backups", None)

    def create_backup(self) -> None:
        if self.manager is None:
            self.status.setText("Backup manager is not available.")
            return
        from shifa.core.exceptions import ShifaError

        try:
            info = self.manager.create(kind="manual", trigger="ui", note="Created from the UI")
        except ShifaError as exc:
            self.status.setText(exc.user_message)
            return
        self.status.setText(
            f"Backup created and verified: {info.filename} ({info.size_mb} MB)")
        self.reload()

    def verify_latest(self) -> None:
        if self.manager is None:
            return
        latest = self.manager.latest()
        if latest is None:
            self.status.setText("No backups exist yet.")
            return
        result = self.manager.verify(latest)
        self.status.setText(
            "Verified OK" if result.get("ok")
            else f"Verification FAILED: {result.get('error')}")

    def reload(self) -> None:
        if self.manager is None:
            self.status.setText("Backup manager is not available.")
            return
        from PySide6.QtWidgets import QTableWidgetItem

        entries = self.manager.list()
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            values = [entry.filename, entry.created_at,
                      f"{entry.size_bytes / (1024 * 1024):.2f} MB", entry.kind,
                      "Yes" if entry.encrypted else "No"]
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        self.status.setText(f"{len(entries)} backup(s) in {self.manager.directory}")

    def activate(self) -> None:
        self.reload()
