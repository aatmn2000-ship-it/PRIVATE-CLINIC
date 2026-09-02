"""Shared fixtures.

Every test gets an isolated, throwaway clinic: its own data directory, its own
key vault and its own database, with the owner account already bootstrapped.
Nothing touches the real user data directory.
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from shifa.config import load_settings, reset_settings
from shifa.core.database import Database
from shifa.core.logging_setup import LoggingConfig, setup_logging
from shifa.core.migrations import migrate
from shifa.core.paths import reset_paths
from shifa.security.audit import AuditTrail
from shifa.security.keyvault import KeyVault
from shifa.security.session import SessionManager
from shifa.services.app_context import AppContext
from shifa.services.users import bootstrap_installation

OWNER_USERNAME = "dr.noor"
OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"
RECEPTION_PASSWORD = "R3cepti0n-Desk!2026"


@pytest.fixture
def tmp_root(tmp_path: Path) -> Path:
    """A clean data root that is removed after the test."""
    reset_paths()
    reset_settings()
    yield tmp_path
    reset_paths()
    reset_settings()


@pytest.fixture
def settings(tmp_root: Path):
    return load_settings(tmp_root)


@pytest.fixture
def log_dir(tmp_root: Path) -> Path:
    setup_logging(LoggingConfig(tmp_root / "logs", level="DEBUG", quiet=True,
                                json_logs=False))
    return tmp_root / "logs"


class Clinic:
    """A fully wired, isolated clinic installation."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.settings = load_settings(root)
        self.vault = KeyVault(self.settings.paths.vault)
        self.vault.open()
        self.db = Database(self.settings.paths.database)
        migrate(self.db.connection)
        self.audit = AuditTrail(self.db)
        self.sessions = SessionManager(self.db, self.audit, max_attempts=5,
                                       lockout_minutes=15, idle_lock_minutes=10)
        self.context = AppContext(self.db, self.settings, self.vault,
                                  sessions=self.sessions)
        self.context.audit = self.audit
        self.context.service_context.audit = self.audit
        bootstrap_installation(self.context, owner_password=OWNER_PASSWORD,
                               owner_username=OWNER_USERNAME, demo_data=False)

    # -- helpers -----------------------------------------------------------
    def login_owner(self):
        return self.sessions.login(OWNER_USERNAME, OWNER_PASSWORD)

    def login_as(self, username: str, password: str):
        return self.sessions.login(username, password)

    def create_user(self, username: str, role: str, password: str = RECEPTION_PASSWORD):
        from shifa.services.users import UserService

        return UserService(self.context.service_context).create_user(
            username=username, display_name=username.title(), password=password,
            role_key=role, must_change_password=False)

    def close(self) -> None:
        try:
            self.db.close()
        except Exception:
            pass


@pytest.fixture
def clinic(tmp_root: Path, log_dir: Path):
    instance = Clinic(tmp_root)
    instance.login_owner()
    yield instance
    instance.close()


@pytest.fixture
def anonymous_clinic(tmp_root: Path, log_dir: Path):
    """A clinic with no signed-in user (permission tests)."""
    instance = Clinic(tmp_root)
    yield instance
    instance.close()


@pytest.fixture(scope="session")
def qapp():
    """A single QApplication for the whole UI test session."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["shifa-tests"])
    yield app


def make_patient(clinic: Clinic, **overrides) -> int:
    data = {
        "first_name": "Ahmed",
        "last_name": "Khan",
        "father_husband_name": "Muhammad Khan",
        "gender": "male",
        "dob": "1988-04-17",
        "city": "Rawalpindi",
        "cnic": "17301-1234567-1",
        "phone": "03001234567",
        "address": "House 12, Street 4, Satellite Town",
    }
    data.update(overrides)
    return clinic.context.patients.register(data)
