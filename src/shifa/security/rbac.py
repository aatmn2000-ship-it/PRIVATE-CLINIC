"""Role based access control.

Permissions are ``module.action`` strings checked in the *service* layer, not
the UI. Hiding a button is a convenience; refusing the write is the control.

Built-in roles:

============  ==========================================================
owner         Dr. Noor Faraz Afridi - every permission, cannot be deleted
admin         Practice manager - everything except destroying the vault
doctor        Clinical work; sees clinical and patient data
receptionist  Registration, appointments, invoicing, payments
pharmacist    Products, stock, dispensing, suppliers
lab           Lab orders and results
accountant    Invoices, payments, expenses, ledger, payroll
auditor       Read-only plus the audit trail
============  ==========================================================
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from shifa.core.exceptions import AuthorizationError
from shifa.core.logging_setup import get_logger

__all__ = [
    "BUILTIN_ROLES",
    "MODULES",
    "RBAC",
    "Permission",
    "PermissionCatalog",
    "Role",
    "all_builtin_roles",
    "role_from_builtin",
]

_LOG = get_logger("rbac")

#: Every module that can own permissions.
MODULES: tuple[str, ...] = (
    "dashboard", "patients", "clinical", "appointments", "billing", "pharmacy",
    "lab", "accounts", "staff", "reports", "settings", "audit", "backup", "system",
)

#: ``module -> actions``. Expanded into ``module.action`` permission keys.
_ACTIONS: dict[str, tuple[str, ...]] = {
    "dashboard": ("view",),
    "patients": ("view", "create", "edit", "delete", "export", "view_sensitive", "merge"),
    "clinical": ("view", "create", "edit", "delete", "prescribe", "sign"),
    "appointments": ("view", "create", "edit", "delete", "checkin", "cancel"),
    "billing": ("view", "create", "edit", "delete", "payment", "refund", "discount", "void"),
    "pharmacy": ("view", "create", "edit", "delete", "dispense", "adjust_stock", "purchase"),
    "lab": ("view", "order", "enter_result", "report", "delete", "configure"),
    "accounts": ("view", "create", "edit", "delete", "approve", "export"),
    "staff": ("view", "create", "edit", "delete", "attendance", "payroll", "payroll_approve"),
    "reports": ("view", "export", "financial", "clinical"),
    "settings": ("view", "edit", "clinic", "security", "network"),
    "audit": ("view", "export"),
    "backup": ("view", "create", "restore", "configure", "delete"),
    "system": ("view", "users", "roles", "shutdown", "diagnostics", "vacuum"),
}


@dataclass(slots=True, frozen=True)
class Permission:
    key: str
    module: str
    action: str
    description: str


@dataclass(slots=True)
class Role:
    key: str
    name: str
    description: str = ""
    is_system: bool = False
    permissions: set[str] = field(default_factory=set)

    @property
    def grants_all(self) -> bool:
        return "*" in self.permissions

    def has(self, permission: str) -> bool:
        return self.grants_all or permission in self.permissions


class PermissionCatalog:
    """Static catalogue of every permission the application knows about."""

    @staticmethod
    def all_permissions() -> list[Permission]:
        result: list[Permission] = []
        for module, actions in _ACTIONS.items():
            for action in actions:
                result.append(Permission(
                    key=f"{module}.{action}", module=module, action=action,
                    description=f"{action.replace('_', ' ').title()} in {module.title()}",
                ))
        return sorted(result, key=lambda p: p.key)

    @staticmethod
    def keys() -> list[str]:
        return [p.key for p in PermissionCatalog.all_permissions()]

    @staticmethod
    def expand(*modules: str) -> list[str]:
        """Every permission key belonging to the given modules."""
        wanted = set(modules)
        return [p.key for p in PermissionCatalog.all_permissions() if p.module in wanted]

    @staticmethod
    def is_valid(key: str) -> bool:
        return key == "*" or key in PermissionCatalog.keys()

    @staticmethod
    def modules_with_permissions() -> dict[str, list[str]]:
        return {module: [f"{module}.{a}" for a in actions]
                for module, actions in _ACTIONS.items()}


# ---------------------------------------------------------------------------
# Built-in role definitions (defined after the catalogue they draw from)
# ---------------------------------------------------------------------------
def _all_except(*excluded: str) -> list[str]:
    blocked = set(excluded)
    return [key for key in PermissionCatalog.keys() if key not in blocked]


def _builtin_role_specs() -> dict[str, dict[str, Any]]:
    return {
        "owner": {
            "name": "Clinic Owner",
            "description": "Full, unrestricted control of the installation.",
            "permissions": ["*"],
            "is_system": True,
        },
        "admin": {
            "name": "Administrator",
            "description": "Runs the practice; cannot destroy the key vault or delete backups.",
            "permissions": _all_except(
                "backup.delete", "backup.configure", "system.shutdown", "system.roles",
                "settings.security", "patients.delete",
            ),
            "is_system": True,
        },
        "doctor": {
            "name": "Doctor",
            "description": "Clinical care: patients, encounters, prescriptions, lab orders.",
            "permissions": [
                "dashboard.view",
                "patients.view", "patients.create", "patients.edit", "patients.view_sensitive",
                "clinical.view", "clinical.create", "clinical.edit", "clinical.prescribe",
                "clinical.sign",
                "appointments.view", "appointments.create", "appointments.edit",
                "appointments.checkin",
                "lab.view", "lab.order", "lab.report",
                "pharmacy.view",
                "billing.view",
                "reports.view", "reports.clinical",
            ],
            "is_system": True,
        },
        "receptionist": {
            "name": "Receptionist",
            "description": "Front desk: registration, appointments, billing and payments.",
            "permissions": [
                "dashboard.view",
                "patients.view", "patients.create", "patients.edit",
                "appointments.view", "appointments.create", "appointments.edit",
                "appointments.checkin", "appointments.cancel",
                "billing.view", "billing.create", "billing.edit", "billing.payment",
                "lab.view", "lab.order",
                "pharmacy.view",
                "clinical.view",
                "reports.view",
            ],
            "is_system": True,
        },
        "pharmacist": {
            "name": "Pharmacist",
            "description": "Stock, dispensing, purchasing and expiry control.",
            "permissions": [
                "dashboard.view",
                "patients.view",
                "clinical.view",
                "pharmacy.view", "pharmacy.create", "pharmacy.edit", "pharmacy.dispense",
                "pharmacy.adjust_stock", "pharmacy.purchase",
                "billing.view",
                "reports.view",
            ],
            "is_system": True,
        },
        "lab": {
            "name": "Lab Technician",
            "description": "Sample handling, result entry and reporting.",
            "permissions": [
                "dashboard.view",
                "patients.view",
                "lab.view", "lab.enter_result", "lab.report", "lab.order",
                "reports.view",
            ],
            "is_system": True,
        },
        "accountant": {
            "name": "Accountant",
            "description": "Money: invoices, payments, expenses, ledger, payroll.",
            "permissions": [
                "dashboard.view",
                "patients.view",
                "billing.view", "billing.create", "billing.edit", "billing.payment",
                "billing.refund", "billing.discount",
                "accounts.view", "accounts.create", "accounts.edit", "accounts.export",
                "staff.view", "staff.payroll",
                "reports.view", "reports.export", "reports.financial",
                "audit.view",
            ],
            "is_system": True,
        },
        "auditor": {
            "name": "Auditor",
            "description": "Read-only access to records and the audit trail.",
            "permissions": [
                "dashboard.view", "patients.view", "clinical.view", "appointments.view",
                "billing.view", "pharmacy.view", "lab.view", "accounts.view", "staff.view",
                "reports.view", "reports.export", "reports.financial", "reports.clinical",
                "audit.view", "audit.export", "backup.view", "system.view",
            ],
            "is_system": True,
        },
    }


BUILTIN_ROLES: dict[str, dict[str, Any]] = _builtin_role_specs()


class RBAC:
    """Resolves permissions for the signed-in user."""

    def __init__(self, role: Role, *, user_id: int = 0, username: str = "",
                 is_owner: bool = False) -> None:
        self.role = role
        self.user_id = user_id
        self.username = username
        self.is_owner = is_owner

    # -- checks -------------------------------------------------------------
    def can(self, permission: str) -> bool:
        if self.is_owner:
            return True
        if self.role.has(permission):
            return True
        # A bare module name means "any action in that module".
        if "." not in permission:
            prefix = f"{permission}."
            return any(p.startswith(prefix) for p in self.role.permissions)
        return False

    def can_any(self, *permissions: str) -> bool:
        return any(self.can(p) for p in permissions)

    def can_all(self, *permissions: str) -> bool:
        return all(self.can(p) for p in permissions)

    def require(self, permission: str, *, what: str | None = None) -> None:
        """Raise :class:`AuthorizationError` unless the user holds ``permission``."""
        if not self.can(permission):
            _LOG.warning("permission denied: %s needs %s", self.username, permission,
                         extra={"context": {"audit": True, "action": "authz.denied",
                                            "permission": permission}})
            raise AuthorizationError(
                f"{self.username or 'user'} lacks {permission}",
                details={"permission": permission, "requested_for": what or ""},
                user_message=(f"You need the '{permission}' permission"
                              + (f" to {what}." if what else ".")),
            )

    def filter_visible(self, permissions: Iterable[str]) -> list[str]:
        return [p for p in permissions if self.can(p)]

    def modules(self) -> list[str]:
        if self.is_owner or self.role.grants_all:
            return list(MODULES)
        visible = []
        for module in MODULES:
            prefix = f"{module}."
            if any(p.startswith(prefix) for p in self.role.permissions):
                visible.append(module)
        return visible

    def as_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role.key,
            "role_name": self.role.name,
            "is_owner": self.is_owner,
            "grants_all": self.role.grants_all,
            "permission_count": len(self.role.permissions),
            "visible_modules": self.modules(),
        }

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"RBAC(user={self.username!r}, role={self.role.key!r})"


def role_from_builtin(key: str) -> Role:
    """Build a :class:`Role` from the built-in definitions."""
    spec = BUILTIN_ROLES.get(key)
    if spec is None:
        raise AuthorizationError(f"Unknown role {key!r}", details={"role": key})
    return Role(key=key, name=str(spec["name"]), description=str(spec["description"]),
                is_system=bool(spec.get("is_system")),
                permissions={str(p) for p in spec["permissions"]})


def all_builtin_roles() -> list[Role]:
    return [role_from_builtin(key) for key in BUILTIN_ROLES]
