"""Sign-in window.

Shown before anything else, so no patient data is loaded into memory until a
user has authenticated. Failed attempts are counted by
:class:`~shifa.security.session.SessionManager`, which locks the account after
the configured number of tries.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from shifa.constants import APP_DISPLAY_NAME, CLINIC_NAME, CLINIC_OWNER
from shifa.core.exceptions import ShifaError
from shifa.core.logging_setup import get_logger
from shifa.ui.i18n import get_translator

__all__ = ["LoginDialog"]

_LOG = get_logger("ui.login")


class LoginDialog(QDialog):
    """Username / password prompt with clinic branding."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.tr = get_translator()
        self.session = None
        self._attempts = 0
        self.setWindowTitle(self.tr.tr("login.title"))
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(12)

        brand = QLabel(self.tr.tr("app.name"))
        brand.setProperty("role", "title")
        brand.setAlignment(Qt.AlignCenter)
        subtitle = QLabel(f"{CLINIC_NAME} \u00b7 {CLINIC_OWNER}")
        subtitle.setProperty("role", "muted")
        subtitle.setAlignment(Qt.AlignCenter)
        version = QLabel(self._version_line())
        version.setProperty("role", "muted")
        version.setAlignment(Qt.AlignCenter)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addWidget(version)
        layout.addSpacing(8)

        form = QFormLayout()
        form.setSpacing(10)
        self.username = QLineEdit()
        self.username.setPlaceholderText(self.tr.tr("login.username"))
        self.username.setMaxLength(40)
        self.password = QLineEdit()
        self.password.setPlaceholderText(self.tr.tr("login.password"))
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setMaxLength(200)
        self.password.returnPressed.connect(self._submit)
        form.addRow(self.tr.tr("login.username"), self.username)
        form.addRow(self.tr.tr("login.password"), self.password)
        layout.addLayout(form)

        self.message = QLabel("")
        self.message.setProperty("role", "danger")
        self.message.setWordWrap(True)
        self.message.setVisible(False)
        layout.addWidget(self.message)

        self.button = QPushButton(self.tr.tr("login.button"))
        self.button.setProperty("role", "primary")
        self.button.setDefault(True)
        self.button.clicked.connect(self._submit)
        layout.addWidget(self.button)

        self.status = QLabel("")
        self.status.setProperty("role", "muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.username.setFocus()

    def _version_line(self) -> str:
        from shifa.environment import cached_env
        from shifa.version import version_string

        environment = cached_env()
        return (f"{APP_DISPLAY_NAME} {version_string()} \u00b7 "
                f"{environment.os_name} \u00b7 {environment.performance_tier} profile")

    # ------------------------------------------------------------------
    def _submit(self) -> None:
        username = self.username.text().strip()
        password = self.password.text()
        if not username or not password:
            self._fail(self.tr.tr("login.failed"))
            return
        self.button.setEnabled(False)
        self.button.setText("\u2026")
        try:
            self.session = self.context.sessions.login(username, password)
        except ShifaError as exc:
            self._fail(exc.user_message)
            return
        except Exception:
            _LOG.exception("login failed unexpectedly")
            self._fail(self.tr.tr("error.unexpected"))
            return
        finally:
            self.button.setEnabled(True)
            self.button.setText(self.tr.tr("login.button"))
        self.password.clear()
        self.accept()

    def _fail(self, message: str) -> None:
        self._attempts += 1
        self.message.setText(message)
        self.message.setVisible(True)
        self.password.clear()
        self.password.setFocus()
        self.status.setText(f"Attempt {self._attempts}")

    # ------------------------------------------------------------------
    @staticmethod
    def ask(context, parent: QWidget | None = None) -> Any:
        """Show the dialog and return the session, or ``None`` if cancelled."""
        dialog = LoginDialog(context, parent)
        if dialog.exec() == QDialog.Accepted:
            return dialog.session
        return None


class UnlockDialog(QDialog):
    """Idle-lock screen: the user re-enters their password to resume."""

    def __init__(self, context, username: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.tr = get_translator()
        self.setWindowTitle(self.tr.tr("action.unlock"))
        self.setModal(True)
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        heading = QLabel(f"{self.tr.tr('login.welcome', name=username)}")
        heading.setProperty("role", "title")
        hint = QLabel(self.tr.tr("login.password"))
        hint.setProperty("role", "muted")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.returnPressed.connect(self._submit)
        self.message = QLabel("")
        self.message.setProperty("role", "danger")
        self.message.setVisible(False)
        button = QPushButton(self.tr.tr("action.unlock"))
        button.setProperty("role", "primary")
        button.clicked.connect(self._submit)
        for widget in (heading, hint, self.password, self.message, button):
            layout.addWidget(widget)
        self.password.setFocus()

    def _submit(self) -> None:
        if self.context.sessions.unlock(self.password.text()):
            self.password.clear()
            self.accept()
            return
        self.message.setText(self.tr.tr("login.failed"))
        self.message.setVisible(True)
        self.password.clear()
