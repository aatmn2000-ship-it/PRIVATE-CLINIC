"""The application context: one place that owns every service.

Services are created **lazily** and cached, so a workstation that only ever
opens the billing screen never imports the pharmacy or payroll code. That is
the mechanism behind the "only the working module is active" requirement.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from shifa.config import Settings, get_settings
from shifa.core.database import Database
from shifa.core.events import EventBus, get_event_bus
from shifa.core.logging_setup import get_logger
from shifa.security.audit import AuditTrail
from shifa.security.keyvault import KeyVault
from shifa.security.session import SessionManager
from shifa.services.base import ServiceContext

__all__ = ["AppContext"]

_LOG = get_logger("context")


class AppContext:
    """Wires configuration, security and services together.

    Constructed once at start-up and handed to the UI shell and the LAN server.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        vault: KeyVault,
        *,
        sessions: SessionManager | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.vault = vault
        self.events = events or get_event_bus()
        self.audit = AuditTrail(db)
        self.sessions = sessions or SessionManager(
            db, self.audit,
            max_attempts=settings.security.max_login_attempts,
            lockout_minutes=settings.security.lockout_minutes,
            idle_lock_minutes=settings.security.idle_lock_minutes,
        )
        self.service_context = ServiceContext(
            db=db, sessions=self.sessions, audit=self.audit, settings=settings,
            cipher=vault.cipher(), events=self.events, paths=settings.paths)
        self._services: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._loaded: list[str] = []

    # ------------------------------------------------------------------
    # Session and permission facade
    #
    # The UI and the LAN server talk to the context, not to the session
    # manager, so the checks they need are exposed here. Everything delegates
    # to the same SessionManager the services use, so there is one source of
    # truth for who is signed in and what they may do.
    # ------------------------------------------------------------------
    def rbac(self):
        """The signed-in user's RBAC view, or an empty one when signed out."""
        try:
            return self.sessions.rbac()
        except Exception:
            from shifa.security.rbac import RBAC, role_from_builtin

            return RBAC(role_from_builtin("anonymous"))

    def can(self, permission: str) -> bool:
        """True when the signed-in user holds ``permission``."""
        return self.service_context.can(permission)

    def require(self, permission: str, *, what: str | None = None) -> None:
        """Raise :class:`AuthorizationError` unless ``permission`` is held."""
        self.service_context.require(permission, what=what)

    @property
    def user(self):
        """The signed-in user, or ``None``."""
        return self.sessions.session.user if self.sessions.session else None

    @property
    def user_id(self) -> int | None:
        return self.service_context.user_id

    @property
    def username(self) -> str:
        return self.service_context.username

    # ------------------------------------------------------------------
    def _service(self, name: str, factory: Callable[[], Any]) -> Any:
        with self._lock:
            if name not in self._services:
                self._services[name] = factory()
                self._loaded.append(name)
                _LOG.debug("service ready: %s", name)
            return self._services[name]

    # -- clinical -------------------------------------------------------
    @property
    def patients(self):
        from shifa.services.patients import PatientService

        return self._service("patients", lambda: PatientService(self.service_context))

    @property
    def encounters(self):
        from shifa.services.clinical import EncounterService

        return self._service("encounters", lambda: EncounterService(self.service_context))

    @property
    def vitals(self):
        from shifa.services.clinical import VitalsService

        return self._service("vitals", lambda: VitalsService(self.service_context))

    @property
    def prescriptions(self):
        from shifa.services.clinical import PrescriptionService

        return self._service("prescriptions",
                             lambda: PrescriptionService(self.service_context))

    # -- scheduling -----------------------------------------------------
    @property
    def appointments(self):
        from shifa.services.appointments import AppointmentService

        return self._service("appointments",
                             lambda: AppointmentService(self.service_context))

    @property
    def doctors(self):
        from shifa.services.appointments import DoctorService

        return self._service("doctors", lambda: DoctorService(self.service_context))

    # -- money ----------------------------------------------------------
    @property
    def invoices(self):
        from shifa.services.billing import InvoiceService

        return self._service("invoices", lambda: InvoiceService(self.service_context))

    @property
    def expenses(self):
        from shifa.services.accounts import ExpenseService

        return self._service("expenses", lambda: ExpenseService(self.service_context))

    @property
    def ledger(self):
        from shifa.services.accounts import LedgerService

        return self._service("ledger", lambda: LedgerService(self.service_context))

    # -- pharmacy -------------------------------------------------------
    @property
    def products(self):
        from shifa.services.pharmacy import ProductService

        return self._service("products", lambda: ProductService(self.service_context))

    @property
    def suppliers(self):
        from shifa.services.pharmacy import SupplierService

        return self._service("suppliers", lambda: SupplierService(self.service_context))

    @property
    def purchases(self):
        from shifa.services.pharmacy import PurchaseOrderService

        return self._service("purchases",
                             lambda: PurchaseOrderService(self.service_context))

    # -- laboratory -----------------------------------------------------
    @property
    def lab(self):
        from shifa.services.lab import LabService

        return self._service("lab", lambda: LabService(self.service_context))

    @property
    def lab_panels(self):
        from shifa.services.lab import LabPanelService

        return self._service("lab_panels", lambda: LabPanelService(self.service_context))

    # -- people ---------------------------------------------------------
    @property
    def staff(self):
        from shifa.services.staff import StaffService

        return self._service("staff", lambda: StaffService(self.service_context))

    @property
    def attendance(self):
        from shifa.services.staff import AttendanceService

        return self._service("attendance",
                             lambda: AttendanceService(self.service_context))

    @property
    def payroll(self):
        from shifa.services.staff import PayrollService

        return self._service("payroll", lambda: PayrollService(self.service_context))

    @property
    def users(self):
        from shifa.services.users import UserService

        return self._service("users", lambda: UserService(self.service_context))

    # -- reporting ------------------------------------------------------
    @property
    def reports(self):
        from shifa.services.reports import ReportService

        return self._service("reports", lambda: ReportService(self.service_context))

    # ------------------------------------------------------------------
    def loaded_services(self) -> list[str]:
        with self._lock:
            return list(self._loaded)

    def release(self, *names: str) -> int:
        """Drop cached services so their modules can be garbage collected."""
        with self._lock:
            released = 0
            for name in names or tuple(self._services):
                if self._services.pop(name, None) is not None:
                    released += 1
                    if name in self._loaded:
                        self._loaded.remove(name)
            return released

    def release_all(self) -> int:
        return self.release()

    # ------------------------------------------------------------------
    def health(self) -> dict[str, Any]:
        from shifa.core.migrations import verify_schema

        return {
            "database": self.db.stats(),
            "schema": verify_schema(self.db.connection),
            "vault": self.vault.info.as_dict(),
            "services_loaded": self.loaded_services(),
            "events": self.events.stats(),
            "session": (self.sessions.session.as_dict() if self.sessions.session else None),
        }

    def shutdown(self) -> None:
        self.release_all()
        self.events.shutdown()
        self.db.close()
        _LOG.info("application context shut down")


def build_context(settings: Settings | None = None) -> AppContext:
    """Create the database, key vault and context - the normal start-up path."""
    from shifa.core.migrations import migrate

    settings = settings or get_settings()
    vault = KeyVault(settings.paths.vault)
    vault.open()
    db = Database(
        settings.paths.database,
        busy_timeout_ms=settings.env_int("DB_BUSY_TIMEOUT_MS", 5_000),
        cache_size_kb=max(2_000, settings.performance.cache_max_items // 2),
    )
    migrate(db.connection)
    return AppContext(db, settings, vault)
