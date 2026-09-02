"""Users, roles and first-run bootstrapping."""

from __future__ import annotations

from typing import Any, ClassVar

from shifa.constants import CLINIC_NAME, CLINIC_OWNER
from shifa.core.exceptions import DuplicateError, ValidationError
from shifa.core.timeutil import to_iso, today
from shifa.core.validation import clean_name, clean_text
from shifa.security.passwords import check_password_strength, hash_password
from shifa.security.rbac import BUILTIN_ROLES, PermissionCatalog, role_from_builtin
from shifa.services.base import BaseService, ServiceContext

__all__ = ["UserService", "bootstrap_installation"]


class UserService(BaseService):
    table: ClassVar[str] = "users"
    permission_prefix: ClassVar[str] = "system"
    title_column: ClassVar[str] = "username"
    search_columns: ClassVar[tuple[str, ...]] = ("username", "display_name", "email")
    default_sort: ClassVar[str] = "username"
    default_sort_dir: ClassVar[str] = "ASC"

    # ------------------------------------------------------------------
    def seed_roles(self) -> int:
        """Install the built-in roles and the permission catalogue."""
        created = 0
        with self.db.transaction():
            for permission in PermissionCatalog.all_permissions():
                self.db.execute(
                    "INSERT OR IGNORE INTO permissions(key, module, description, created_at) "
                    "VALUES (?,?,?,?)",
                    (permission.key, permission.module, permission.description,
                     to_iso(today())))
            for key, spec in BUILTIN_ROLES.items():
                if self.db.exists("roles", "key = ?", (key,)):
                    continue
                role_id = self.db.insert("roles", {
                    "key": key, "name": spec["name"], "description": spec["description"],
                    "is_system": 1 if spec.get("is_system") else 0})
                for permission_key in spec["permissions"]:
                    if permission_key == "*" or not PermissionCatalog.is_valid(permission_key):
                        continue
                    self.db.execute(
                        "INSERT OR IGNORE INTO role_permissions(role_id, permission_key, "
                        "granted_at) VALUES (?,?,?)", (role_id, permission_key, to_iso(today())))
                created += 1
        return created

    # ------------------------------------------------------------------
    def create_user(self, *, username: str, display_name: str, password: str,
                    role_key: str, must_change_password: bool = True,
                    is_owner: bool = False, email: str = "") -> int:
        self.ctx.require("system.users", what="create a user")
        username = clean_text(username, field="username", max_len=40).lower()
        display_name = clean_name(display_name, field="display_name")
        if len(username) < 3:
            raise ValidationError("Username must be at least 3 characters", field="username")
        if not username.isalnum() and not all(c.isalnum() or c in "._-" for c in username):
            raise ValidationError("Username may contain letters, digits, dot, dash, underscore",
                                  field="username")
        self.assert_unique("username", username, message="That username is already taken")
        role_id = self._role_id(role_key)
        strength = check_password_strength(
            password, context=[username, display_name, "shifa", "clinic"])

        row_id = self.db.insert(self.table, {
            "username": username, "display_name": display_name,
            "password_hash": hash_password(strength), "algorithm": "scrypt",
            "role_id": role_id, "is_active": 1, "is_owner": 1 if is_owner else 0,
            "must_change_password": 1 if must_change_password else 0,
            "email": (email or None), "password_changed_at": to_iso(today()),
        })
        self._audit("user_created", row_id, severity="WARNING",
                    summary=f"Created user {username} ({role_key})",
                    details={"role": role_key, "owner": is_owner})
        return row_id

    def _role_id(self, role_key: str) -> int:
        row = self.db.query_one("SELECT id FROM roles WHERE key = ?", (role_key,))
        if row is None:
            self.seed_roles()
            row = self.db.query_one("SELECT id FROM roles WHERE key = ?", (role_key,))
        if row is None:
            raise ValidationError(f"Unknown role {role_key!r}", field="role_key",
                                  user_message="Choose one of the available roles.")
        return int(row["id"])

    def set_role(self, user_id: int, role_key: str) -> int:
        self.ctx.require("system.users", what="change a role")
        target = self.db.get(self.table, int(user_id))
        if target.get("is_owner"):
            raise ValidationError("The clinic owner's role cannot be changed",
                                  user_message="The owner account always keeps full access.")
        role_id = self._role_id(role_key)
        changed = self.db.update(self.table, int(user_id), {"role_id": role_id})
        self._audit("role_changed", user_id, severity="WARNING",
                    summary=f"{target['username']} is now {role_key}")
        return changed

    def set_active(self, user_id: int, active: bool) -> int:
        self.ctx.require("system.users", what="enable or disable a user")
        target = self.db.get(self.table, int(user_id))
        if target.get("is_owner") and not active:
            raise ValidationError("The clinic owner cannot be disabled",
                                  user_message="The owner account cannot be disabled.")
        changed = self.db.update(self.table, int(user_id), {"is_active": 1 if active else 0})
        self._audit("user_toggled", user_id, severity="WARNING",
                    summary=f"{target['username']} {'enabled' if active else 'disabled'}")
        return changed

    def reset_password(self, user_id: int, new_password: str, *,
                       force_change: bool = True) -> None:
        self.ctx.require("system.users", what="reset a password")
        strength = check_password_strength(new_password, field="new_password")
        self.db.update(self.table, int(user_id), {
            "password_hash": hash_password(strength), "algorithm": "scrypt",
            "must_change_password": 1 if force_change else 0,
            "failed_attempts": 0, "locked_until": None,
            "password_changed_at": to_iso(today())})
        target = self.db.get(self.table, int(user_id))
        self._audit("password_reset", user_id, severity="WARNING",
                    summary=f"Password reset for {target['username']}")

    def unlock(self, user_id: int) -> None:
        self.ctx.require("system.users", what="unlock an account")
        self.db.update(self.table, int(user_id), {"failed_attempts": 0, "locked_until": None})
        target = self.db.get(self.table, int(user_id))
        self._audit("user_unlocked", user_id, summary=f"Unlocked {target['username']}")

    def list_users(self) -> list[dict[str, Any]]:
        self.ctx.require("system.view", what="list users")
        return self.db.query(
            "SELECT u.id, u.username, u.display_name, u.is_active, u.is_owner, "
            "u.last_login_at, u.failed_attempts, u.locked_until, u.email, "
            "r.key AS role_key, r.name AS role_name FROM users u "
            "JOIN roles r ON r.id = u.role_id ORDER BY u.username")

    def role_matrix(self) -> dict[str, Any]:
        self.ctx.require("system.view", what="view the role matrix")
        roles = self.db.query("SELECT id, key, name FROM roles ORDER BY key")
        permissions = PermissionCatalog.modules_with_permissions()
        # Resolve the role key once per row from the roles already fetched
        # instead of re-querying for every permission granted.
        key_by_id = {int(r["id"]): str(r["key"]) for r in roles}
        by_role: dict[str, list[str]] = {k: [] for k in key_by_id.values()}
        for r in self.db.query(
            "SELECT role_id, permission_key FROM role_permissions ORDER BY permission_key"):
            by_role.setdefault(key_by_id.get(int(r["role_id"]), ""), []).append(
                str(r["permission_key"]))
        by_role.pop("", None)
        return {"roles": roles, "permissions": permissions, "granted": by_role,
                "owner": ["*"]}


def bootstrap_installation(context: ServiceContext, *,
                           owner_password: str,
                           owner_username: str = "dr.noor",
                           owner_name: str = CLINIC_OWNER,
                           clinic_name: str = CLINIC_NAME,
                           demo_data: bool = False) -> dict[str, Any]:
    """First-run setup: roles, owner account, chart of accounts, clinic settings.

    Idempotent - calling it again only fills in what is missing, so a partially
    completed first run can be retried safely.
    """
    users = UserService(context)
    report: dict[str, Any] = {"roles": 0, "owner_id": 0, "accounts": 0, "created": False}

    report["roles"] = users.seed_roles()

    from shifa.services.accounts import LedgerService
    report["accounts"] = LedgerService(context).seed_chart()

    existing = context.db.query_one("SELECT id FROM users WHERE is_owner = 1 LIMIT 1")
    if existing:
        report["owner_id"] = int(existing["id"])
    else:
        strength = check_password_strength(
            owner_password, context=[owner_username, owner_name, "shifa", "clinic"])
        role_id = users._role_id("owner")
        report["owner_id"] = context.db.insert("users", {
            "username": clean_text(owner_username, field="username", max_len=40).lower(),
            "display_name": clean_name(owner_name, field="display_name"),
            "password_hash": hash_password(strength), "algorithm": "scrypt",
            "role_id": role_id, "is_active": 1, "is_owner": 1,
            "must_change_password": 0, "password_changed_at": to_iso(today()),
        })
        report["created"] = True
        context.audit.record(
            "system.bootstrapped", user_id=report["owner_id"],
            username=owner_username, entity="system", severity="WARNING",
            summary=f"Installation initialised for {clinic_name}")

    context.db.execute(
        "INSERT INTO app_meta(key, value, updated_at) VALUES ('installed_at', ?, ?) "
        "ON CONFLICT(key) DO NOTHING", (to_iso(today()), to_iso(today())))
    context.db.execute(
        "INSERT INTO app_meta(key, value, updated_at) VALUES ('clinic_name', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at", (clinic_name, to_iso(today())))

    if demo_data:
        report["demo"] = _seed_demo(context)
    return report


def _seed_demo(context: ServiceContext) -> dict[str, int]:
    """A small, clearly-labelled demo dataset for evaluation installs."""
    from shifa.services.appointments import DoctorService
    from shifa.services.pharmacy import ProductService, SupplierService

    counts: dict[str, int] = {}
    doctors = DoctorService(context)
    counts["doctors"] = doctors.create({
        "full_name": CLINIC_OWNER, "qualification": "MBBS, FCPS",
        "specialization": "General Physician", "consultation_fee_paisa": 150000,
        "followup_fee_paisa": 80000})
    counts["suppliers"] = SupplierService(context).create({
        "name": "Rawalpindi Medical Suppliers", "phone": "051-1234567",
        "payment_terms_days": 30})
    products = ProductService(context)
    product_id = products.create({
        "name": "Paracetamol 500mg", "generic_name": "Paracetamol",
        "category": "analgesic", "dosage_form": "tablet", "strength": "500mg",
        "unit": "tablet", "purchase_price_paisa": 200, "sale_price_paisa": 500,
        "reorder_level": 100})
    products.receive_stock(product_id, batch_no="DEMO-001", quantity=500,
                           unit_cost=200, expiry="2027-12-31")
    counts["products"] = 1
    return counts


def available_roles() -> list[dict[str, str]]:
    return [{"key": key, "name": str(spec["name"]),
             "description": str(spec["description"])} for key, spec in BUILTIN_ROLES.items()]


def role_permissions(role_key: str) -> list[str]:
    return sorted(role_from_builtin(role_key).permissions)


def find_duplicate_usernames(context: ServiceContext) -> list[str]:
    rows = context.db.query(
        "SELECT username FROM users GROUP BY lower(username) HAVING COUNT(*) > 1")
    return [str(r["username"]) for r in rows]


def ensure_unique_usernames(context: ServiceContext) -> None:
    duplicates = find_duplicate_usernames(context)
    if duplicates:
        raise DuplicateError(f"Duplicate usernames exist: {duplicates}")
