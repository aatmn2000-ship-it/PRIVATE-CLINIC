"""Exception taxonomy.

Every error raised deliberately by the application derives from
:class:`ShifaError`, which lets the global handlers distinguish between
"expected, explain to the user" and "unexpected, capture a crash report".

Each error carries a stable ``code`` so that logs, the audit trail and support
tickets can be correlated without matching on message text.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "AuthenticationError",
    "AuthorizationError",
    "AutosaveError",
    "BackupError",
    "ConcurrencyError",
    "ConfigError",
    "CryptoError",
    "DatabaseError",
    "DiscoveryError",
    "DuplicateError",
    "FatalError",
    "IntegrityError",
    "KeyVaultError",
    "LockoutError",
    "MigrationError",
    "ModuleError",
    "ModuleLoadError",
    "ModuleNotRegisteredError",
    "NetworkError",
    "NotFoundError",
    "PairingError",
    "RestoreError",
    "ShifaError",
    "ValidationError",
    "classify",
]


class ShifaError(Exception):
    """Base class for every expected application error."""

    code: str = "E_SHIFA"
    #: Shown to the user. Must be safe to display (no secrets, no SQL).
    user_message: str = "Something went wrong. The event has been logged."
    #: Written to the log/audit trail. Never shown to the user.
    severity: str = "ERROR"

    def __init__(
        self,
        message: str | None = None,
        *,
        user_message: str | None = None,
        details: dict[str, Any] | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.message = message or self.__class__.__doc__ or self.__class__.__name__
        self.details: dict[str, Any] = details or {}
        self.cause = cause
        if user_message is not None:
            self.user_message = user_message
        super().__init__(self.message)
        if cause is not None:
            self.__cause__ = cause

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "details": self.details,
            "cause": repr(self.cause) if self.cause else None,
        }

    def __str__(self) -> str:  # pragma: no cover - trivial
        if self.details:
            return f"[{self.code}] {self.message} :: {self.details}"
        return f"[{self.code}] {self.message}"


# --- Configuration / environment -------------------------------------------
class ConfigError(ShifaError):
    """Configuration is missing, malformed or contradictory."""

    code = "E_CONFIG"
    user_message = "The application configuration is invalid."


# --- Input ------------------------------------------------------------------
class ValidationError(ShifaError):
    """User supplied data failed validation."""

    code = "E_VALIDATION"
    severity = "WARNING"
    user_message = "Please correct the highlighted fields."

    def __init__(
        self,
        message: str | None = None,
        *,
        field: str | None = None,
        user_message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, user_message=user_message, details=details)
        self.field = field


class NotFoundError(ShifaError):
    """The requested record does not exist."""

    code = "E_NOT_FOUND"
    severity = "WARNING"
    user_message = "The record was not found."


class DuplicateError(ShifaError):
    """A uniqueness rule was violated."""

    code = "E_DUPLICATE"
    severity = "WARNING"
    user_message = "That record already exists."


# --- Security ---------------------------------------------------------------
class AuthenticationError(ShifaError):
    """Credentials were rejected."""

    code = "E_AUTHN"
    severity = "WARNING"
    user_message = "Incorrect username or password."


class AuthorizationError(ShifaError):
    """The signed-in user lacks the required permission."""

    code = "E_AUTHZ"
    user_message = "You do not have permission to do that."


class LockoutError(AuthenticationError):
    """Too many failed attempts; the account is temporarily locked."""

    code = "E_LOCKOUT"
    user_message = "Too many failed attempts. Please try again later."


class CryptoError(ShifaError):
    """Encryption, decryption or key derivation failed."""

    code = "E_CRYPTO"
    user_message = "A security operation failed. No data was changed."


class KeyVaultError(CryptoError):
    """The key vault could not be opened or is missing its key."""

    code = "E_KEYVAULT"
    user_message = "The secure key store could not be opened."


# --- Persistence ------------------------------------------------------------
class DatabaseError(ShifaError):
    """A database operation failed."""

    code = "E_DATABASE"
    user_message = "The database is temporarily unavailable. Your work is autosaved."


class MigrationError(DatabaseError):
    """A schema migration failed; the database was left untouched."""

    code = "E_MIGRATION"
    user_message = "The database could not be upgraded. A backup has been taken."


class IntegrityError(DatabaseError):
    """A foreign-key or constraint was violated."""

    code = "E_INTEGRITY"
    user_message = "That change conflicts with existing records."


class ConcurrencyError(DatabaseError):
    """Another workstation changed the record first."""

    code = "E_CONCURRENCY"
    user_message = "This record was changed on another computer. Please reload it."


# --- Resilience -------------------------------------------------------------
class BackupError(ShifaError):
    """A backup could not be created or verified."""

    code = "E_BACKUP"
    user_message = "The backup did not complete successfully."


class RestoreError(ShifaError):
    """A backup could not be restored."""

    code = "E_RESTORE"
    user_message = "The restore was refused. Your current data is unchanged."


class AutosaveError(ShifaError):
    """An autosave flush failed."""

    code = "E_AUTOSAVE"
    severity = "WARNING"
    user_message = "Autosave failed for one record. Saving manually is advised."


# --- Networking -------------------------------------------------------------
class NetworkError(ShifaError):
    """A network operation failed."""

    code = "E_NETWORK"
    user_message = "Could not reach the clinic server."


class DiscoveryError(NetworkError):
    """LAN discovery failed."""

    code = "E_DISCOVERY"
    user_message = "No clinic server could be found on the network."


class PairingError(NetworkError):
    """Pairing this workstation with the server was refused."""

    code = "E_PAIRING"
    user_message = "Pairing with the clinic server was refused."


# --- Modules ----------------------------------------------------------------
class ModuleError(ShifaError):
    """Base class for module lifecycle failures."""

    code = "E_MODULE"


class ModuleLoadError(ModuleError):
    """A module could not be imported or instantiated."""

    code = "E_MODULE_LOAD"
    user_message = "That section could not be opened. The fault has been logged."


class ModuleNotRegisteredError(ModuleError):
    """The requested module id is not registered."""

    code = "E_MODULE_UNKNOWN"
    user_message = "That section is not available in this installation."


class FatalError(ShifaError):
    """Unrecoverable; the application should shut down cleanly."""

    code = "E_FATAL"
    user_message = "A critical error occurred. The application will close safely."


#: Severity ordering used by the report formatter.
_SEVERITY_RANK = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


def classify(exc: BaseException) -> str:
    """Return ``expected`` or ``unexpected`` for an exception.

    Used by the crash guard to decide between "show a friendly message" and
    "write a full crash report and offer safe mode".
    """
    if isinstance(exc, ShifaError):
        return "expected"
    if isinstance(exc, KeyboardInterrupt | SystemExit):
        return "shutdown"
    return "unexpected"


def severity_rank(level: str) -> int:
    return _SEVERITY_RANK.get(level.upper(), 25)
