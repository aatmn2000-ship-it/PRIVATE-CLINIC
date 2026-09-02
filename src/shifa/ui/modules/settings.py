"""Settings, users, network and diagnostics."""

from __future__ import annotations

from shifa.ui.modules._base import BaseModule

__all__ = ["SettingsModule"]


class SettingsModule(BaseModule):
    id = "settings"
    title = "Settings"

    def build(self):
        from PySide6.QtWidgets import QLabel, QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget

        root = QWidget()
        layout = QVBoxLayout(root)
        title = QLabel("Settings")
        title.setProperty("role", "title")
        self.tabs = QTabWidget()
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.users_view = QPlainTextEdit()
        self.users_view.setReadOnly(True)
        self.network_view = QPlainTextEdit()
        self.network_view.setReadOnly(True)
        self.tabs.addTab(self.diagnostics, "Diagnostics")
        self.tabs.addTab(self.users_view, "Users")
        self.tabs.addTab(self.network_view, "Network")
        layout.addWidget(title)
        layout.addWidget(self.tabs, 1)
        return root

    def refresh(self) -> None:
        import json

        ctx = self.context
        try:
            self.diagnostics.setPlainText(json.dumps(ctx.health(), indent=2, default=str))
        except Exception as exc:
            self.diagnostics.setPlainText(f"Could not read diagnostics: {exc}")
        try:
            self.users_view.setPlainText(
                json.dumps(ctx.users.list_users(), indent=2, default=str))
        except Exception as exc:
            self.users_view.setPlainText(f"Could not list users: {exc}")
        server = getattr(ctx, "server", None)
        client = getattr(ctx, "client", None)
        payload = {"server": (server.describe() if server else None),
                   "client": (client.describe() if client else None)}
        self.network_view.setPlainText(json.dumps(payload, indent=2, default=str))

    def activate(self) -> None:
        self.refresh()
