"""Sign-in sessions, idle locking and lockout.

A session is a row in ``sessions`` plus an in-memory :class:`Session`. The UI
asks the session whether it is still live before every sensitive action, so an
unattended terminal cannot be used after the idle timeout.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from shifa.core.database import Database
from shifa.core.exceptions import AuthenticationError, LockoutError, NotFoundError
from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import from_iso, now, to_iso
from shifa.security.audit import AuditTrail
from shifa.security.passwords import hash_password, needs_rehash, random_token, verify_password
from shifa.security.rbac import RBAC, Role, role_from_builtin

__all__ = ["CurrentUser", "Session", "SessionManager"]

_LOG = get_logger("session")


@dataclass(slots=True)
class CurrentUser:
    id: int
    username: str
    display_name: str
    role_key: str
    is_owner: bool
    must_change_password: bool
    permissions: set[str] = field(default_factory=set)

    def rbac(self) -> RBAC:
        role = Role(key=self.role_key, name=self.role_key,
                    permissions=set(self.permissions))
        return RBAC(role, user_id=self.id, username=self.username, is_owner=self.is_owner)


@dataclass(slots=True)
class Session:
    """The signed-in user plus liveness bookkeeping."""

    token: str
    user: CurrentUser
    started_at: float
    last_activity: float
    workstation: str = ""
    host_address: str = ""
    db_session_id: str = ""
    idle_timeout_sec: int = 600
    locked: bool = False

    # -- liveness -----------------------------------------------------------
    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_activity

    def is_expired(self) -> bool:
        if self.locked:
            return True
        if self.idle_timeout_sec <= 0:
            return False
        return self.idle_seconds() > self.idle_timeout_sec

    def seconds_until_lock(self) -> float:
        if self.idle_timeout_sec <= 0:
            return float("inf")
        return max(0.0, self.idle_timeout_sec - self.idle_seconds())

    def as_dict(self) -> dict[str, Any]:
        return {
            "username": self.user.username,
            "display_name": self.user.display_name,
            "role": self.user.role_key,
            "workstation": self.workstation,
            "idle_sec": round(self.idle_seconds(), 1),
            "expires_in_sec": (None if self.idle_timeout_sec <= 0
                               else round(self.seconds_until_lock(), 1)),
            "locked": self.locked,
        }


class SessionManager:
    """Owns the current session and enforces lockout / idle policy."""

    def __init__(
        self,
        db: Database,
        audit: AuditTrail,
        *,
        max_attempts: int = 5,
        lockout_minutes: int = 15,
        idle_lock_minutes: int = 10,
        workstation: str = "",
        on_lock: Callable[[], None] | None = None,
    ) -> None:
        self.db = db
        self.audit = audit
        self.max_attempts = max(1, max_attempts)
        self.lockout_minutes = lockout_minutes
        self.idle_timeout_sec = max(0, idle_lock_minutes) * 60
        self.workstation = workstation or _hostname()
        self._on_lock = on_lock
        self._session: Session | None = None
        self._lock = threading.RLock()

    # -- authentication -----------------------------------------------------
    def login(self, username: str, password: str, *, host_address: str = "") -> Session:
        """Authenticate and open a session. Raises on failure."""
        username = (username or "").strip()
        if not username or not password:
            raise AuthenticationError("Username and password are required")

        row = self.db.query_one(
            "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,))
        if row is None:
            # Spend the same time as a real check so the response is not a
            # user-enumeration oracle.
            verify_password(password, _dummy_hash())
            self.audit.record("auth.login_failed", username=username, entity="user",
                              severity="WARNING", summary="Unknown username",
                              ip_address=host_address)
            raise AuthenticationError("Incorrect username or password")

        if not row.get("is_active"):
            self.audit.record("auth.login_failed", user_id=row["id"], username=username,
                              entity="user", entity_id=row["id"], severity="WARNING",
                              summary="Account disabled", ip_address=host_address)
            raise AuthenticationError("This account has been disabled",
                                      user_message="This account is disabled. "
                                                   "Contact the clinic administrator.")

        locked_until = from_iso(row.get("locked_until"))
        if locked_until and locked_until > now():
            remaining = int((locked_until - now()).total_seconds() // 60) + 1
            raise LockoutError(
                f"Account locked until {row['locked_until']}",
                user_message=f"Too many failed attempts. Try again in {remaining} minute(s).")

        if not verify_password(password, str(row["password_hash"])):
            self._register_failure(row, host_address)
            raise AuthenticationError("Incorrect username or password")

        # Success
        self._clear_failures(row["id"])
        if needs_rehash(str(row["password_hash"])):
            self.db.execute("UPDATE users SET password_hash=?, algorithm='scrypt' WHERE id=?",
                            (hash_password(password), row["id"]))
            _LOG.info("rehashed the password for %s with current parameters", username)

        user = self._build_user(row)
        session = self._open_session(user, host_address)
        self.audit.record("auth.login", user_id=user.id, username=user.username,
                          entity="user", entity_id=user.id, summary="Signed in",
                          ip_address=host_address, module="system")
        return session

    def _register_failure(self, row: dict[str, Any], host_address: str) -> None:
        attempts = int(row.get("failed_attempts") or 0) + 1
        locked_until = None
        if attempts >= self.max_attempts:
            locked_until = to_iso(now() + timedelta(minutes=self.lockout_minutes))
            attempts = 0
        self.db.execute(
            "UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?",
            (attempts, locked_until, row["id"]))
        self.audit.record(
            "auth.login_failed", user_id=row["id"], username=row["username"],
            entity="user", entity_id=row["id"], severity="WARNING",
            summary=("Account locked after too many attempts" if locked_until
                     else f"Failed attempt {attempts} of {self.max_attempts}"),
            ip_address=host_address)

    def _clear_failures(self, user_id: int) -> None:
        self.db.execute(
            "UPDATE users SET failed_attempts=0, locked_until=NULL, last_login_at=?, "
            "last_login_host=? WHERE id=?",
            (to_iso(now()), self.workstation, user_id))

    def _build_user(self, row: dict[str, Any]) -> CurrentUser:
        role_row = self.db.query_one("SELECT * FROM roles WHERE id=?", (row["role_id"],))
        role_key = str(role_row["key"]) if role_row else "auditor"
        if role_key == "owner" or row.get("is_owner"):
            permissions = {"*"}
        else:
            permissions = {str(r["permission_key"]) for r in self.db.query(
                "SELECT permission_key FROM role_permissions WHERE role_id=?",
                (row["role_id"],))}
            if not permissions:
                # Fall back to the built-in definition so a freshly created role
                # still behaves predictably.
                try:
                    permissions = set(role_from_builtin(role_key).permissions)
                except Exception:
                    permissions = set()
        return CurrentUser(
            id=int(row["id"]), username=str(row["username"]),
            display_name=str(row["display_name"]), role_key=role_key,
            is_owner=bool(row.get("is_owner")),
            must_change_password=bool(row.get("must_change_password")),
            permissions=permissions,
        )

    # -- session lifecycle --------------------------------------------------
    def _open_session(self, user: CurrentUser, host_address: str) -> Session:
        token = random_token(24)
        session_id = random_token(12)
        stamp = to_iso(now())
        self.db.execute(
            "INSERT INTO sessions(id, user_id, workstation, host_address, started_at, "
            "last_seen_at) VALUES (?,?,?,?,?,?)",
            (session_id, user.id, self.workstation, host_address or None, stamp, stamp))
        session = Session(token=token, user=user, started_at=time.monotonic(),
                          last_activity=time.monotonic(), workstation=self.workstation,
                          host_address=host_address, db_session_id=session_id,
                          idle_timeout_sec=self.idle_timeout_sec)
        with self._lock:
            self._session = session
        return session

    @property
    def session(self) -> Session | None:
        with self._lock:
            if self._session and self._session.is_expired() and not self._session.locked:
                self.lock("idle timeout")
            return self._session

    @property
    def user(self) -> CurrentUser | None:
        session = self.session
        return session.user if session and not session.locked else None

    def require_user(self) -> CurrentUser:
        user = self.user
        if user is None:
            raise AuthenticationError("Not signed in",
                                      user_message="Please sign in again.")
        return user

    def rbac(self) -> RBAC:
        return self.require_user().rbac()

    def require(self, permission: str, *, what: str | None = None) -> None:
        self.rbac().require(permission, what=what)

    def heartbeat(self, *, touch: bool = True) -> bool:
        """Record activity. Returns False when the session has lapsed.

        ``touch=False`` keeps the liveness bookkeeping (the expiry check and
        the ``last_seen_at`` refresh) without resetting the idle clock. A
        timer-driven heartbeat must pass ``touch=False`` unless the user has
        genuinely interacted: touching unconditionally resets
        ``last_activity`` from the timer itself, so ``idle_seconds()`` can
        never reach the timeout and the idle lock never fires.
        """
        with self._lock:
            if self._session is None:
                return False
            if self._session.is_expired():
                self.lock("idle timeout")
                return False
            if touch:
                self._session.touch()
            try:
                self.db.execute(
                    "UPDATE sessions SET last_seen_at=? WHERE id=?",
                    (to_iso(now()), self._session.db_session_id))
            except Exception as exc:
                _LOG.debug("heartbeat update failed: %s", exc)
            return True

    def lock(self, reason: str = "manual") -> None:
        """Lock the session; the UI should show the unlock screen."""
        with self._lock:
            if self._session is None or self._session.locked:
                return
            self._session.locked = True
            _LOG.info("session locked (%s) for %s", reason, self._session.user.username)
            self.audit.record("auth.locked", user_id=self._session.user.id,
                              username=self._session.user.username, entity="session",
                              summary=f"Locked: {reason}")
            if self._on_lock:
                try:
                    self._on_lock()
                except Exception:
                    _LOG.exception("on_lock callback failed")

    def unlock(self, password: str) -> bool:
        with self._lock:
            if self._session is None:
                return False
            username = self._session.user.username
        row = self.db.query_one("SELECT password_hash FROM users WHERE username=? COLLATE NOCASE",
                                (username,))
        if row is None or not verify_password(password, str(row["password_hash"])):
            self.audit.record("auth.unlock_failed", username=username, entity="session",
                              severity="WARNING", summary="Wrong password on unlock")
            return False
        with self._lock:
            assert self._session is not None
            self._session.locked = False
            self._session.touch()
        self.audit.record("auth.unlocked", username=username, entity="session",
                          summary="Unlocked")
        return True

    def logout(self, reason: str = "user") -> None:
        with self._lock:
            session = self._session
            self._session = None
        if session is None:
            return
        self.db.execute("UPDATE sessions SET ended_at=?, end_reason=? WHERE id=?",
                        (to_iso(now()), reason, session.db_session_id))
        self.audit.record("auth.logout", user_id=session.user.id,
                          username=session.user.username, entity="session",
                          summary=f"Signed out ({reason})")

    def change_password(self, current: str, new: str) -> None:
        """Change the signed-in user's password after verifying the current one."""
        from shifa.security.passwords import check_password_strength

        user = self.require_user()
        row = self.db.query_one("SELECT password_hash, display_name, username FROM users WHERE id=?",
                                (user.id,))
        if row is None:
            raise NotFoundError("User record missing")
        if not verify_password(current, str(row["password_hash"])):
            self.audit.record("auth.password_change_failed", user_id=user.id,
                              username=user.username, entity="user", entity_id=user.id,
                              severity="WARNING", summary="Current password incorrect")
            raise AuthenticationError("Current password is incorrect")
        strength = check_password_strength(
            new, context=[row["username"], row["display_name"], "shifa", "clinic"])
        self.db.execute(
            "UPDATE users SET password_hash=?, algorithm='scrypt', must_change_password=0, "
            "password_changed_at=?, failed_attempts=0, locked_until=NULL WHERE id=?",
            (hash_password(strength), to_iso(now()), user.id))
        self.audit.record("auth.password_changed", user_id=user.id, username=user.username,
                          entity="user", entity_id=user.id, summary="Password changed",
                          severity="WARNING")

    # -- reporting ----------------------------------------------------------
    def active_sessions(self) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT s.id, u.username, s.workstation, s.host_address, s.started_at, "
            "s.last_seen_at FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.ended_at IS NULL ORDER BY s.started_at DESC LIMIT 100")

    def close_stale(self, older_than_minutes: int = 1_440) -> int:
        from shifa.core.timeutil import now as _now

        cutoff = to_iso(_now() - timedelta(minutes=older_than_minutes))
        cursor = self.db.execute(
            "UPDATE sessions SET ended_at=?, end_reason='stale' "
            "WHERE ended_at IS NULL AND last_seen_at < ?", (to_iso(_now()), cutoff))
        return int(cursor.rowcount)


def _hostname() -> str:
    import socket

    try:
        return socket.gethostname()
    except OSError:  # pragma: no cover
        return "unknown"


_dummy: str | None = None
_dummy_lock = threading.Lock()


def _dummy_hash() -> str:
    """A real, well-formed scrypt hash of a random string.

    Verifying against it costs the same as verifying a real password, so a
    response time cannot reveal whether a username exists.
    """
    global _dummy
    with _dummy_lock:
        if _dummy is None:
            _dummy = hash_password(random_token(16))
        return _dummy
