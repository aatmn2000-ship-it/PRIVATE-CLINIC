"""Logging and diagnostics.

Produces three correlated outputs:

* ``logs/shifa.log``          - human readable, rotating
* ``logs/shifa.jsonl``        - structured, one JSON object per line (greppable,
                                importable into any log tool)
* ``logs/shifa-audit.log``    - security relevant events only

Every record is passed through :func:`sanitize` first so that passwords,
encryption keys, CNIC numbers and full card-like numbers never reach disk.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import sys
import threading
from logging import Logger
from pathlib import Path
from typing import Any

from shifa.constants import APP_ID, LOG_DATE_FORMAT, LOG_FORMAT

__all__ = [
    "LoggingConfig",
    "get_logger",
    "log_exception",
    "sanitize",
    "setup_logging",
    "shutdown_logging",
]

_ROOT_LOGGER = APP_ID
_configured = False
_lock = threading.RLock()

# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------
_SENSITIVE_KEYS = re.compile(
    r"(password|passwd|passphrase|secret|token|api[_-]?key|private[_-]?key|"
    r"key_material|master_key|salt|hash|cnic|nicop|credit[_-]?card|"
    r"card_number|otp|pin|session_key|cookie|authorization|"
    # Columns this application deliberately encrypts at rest. The stored value
    # is ciphertext, but it is still personal data and never belongs in a log.
    r"phone|mobile|address|bank_account|_enc\b|_enc$)",
    re.IGNORECASE,
)
_CNIC_RE = re.compile(r"\b(\d{5})-?(\d{7})-?(\d)\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{12,19}\b")
_BASIC_AUTH_RE = re.compile(r"(?i)(authorization\s*[:=]\s*)[^\s,;]+")
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----.*?"
    r"-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    re.DOTALL,
)

REDACTED = "***REDACTED***"


def sanitize(value: Any, *, key: str = "") -> Any:
    """Recursively scrub secrets from a value destined for a log record."""
    if _SENSITIVE_KEYS.search(key or ""):
        return REDACTED
    if isinstance(value, str):
        text = value
        if _PRIVATE_KEY_RE.search(text):
            return REDACTED
        text = _BASIC_AUTH_RE.sub(r"\1" + REDACTED, text)
        text = _CNIC_RE.sub(r"\1-*******-*", text)
        text = _LONG_DIGITS_RE.sub(REDACTED, text)
        return text
    if isinstance(value, dict):
        return {k: sanitize(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(v) for v in value]
    if isinstance(value, BaseException):
        return sanitize(f"{type(value).__name__}: {value}")
    return value


class SanitizingFormatter(logging.Formatter):
    """Formatter that scrubs the message and any ``extra`` payload."""

    def format(self, record: logging.LogRecord) -> str:
        try:
            record.msg = sanitize(record.msg if isinstance(record.msg, str) else str(record.msg))
            if record.args:
                record.args = tuple(
                    sanitize(a) if not isinstance(a, BaseException) else a for a in
                    (record.args if isinstance(record.args, tuple) else (record.args,))
                )
        except Exception:
            pass
        return super().format(record)


class JsonFormatter(logging.Formatter):
    """One JSON object per line, stable key order, safe for ``jq``."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, LOG_DATE_FORMAT),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "line": record.lineno,
            "process": record.process,
            "thread": record.threadName,
        }
        extra = getattr(record, "context", None)
        if isinstance(extra, dict):
            payload["context"] = sanitize(extra)
        if record.exc_info:
            payload["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            payload["exc"] = self.formatException(record.exc_info)
        if getattr(record, "code", None):
            payload["code"] = record.code
        return json.dumps(sanitize(payload), ensure_ascii=False, default=str)


class LoggingConfig:
    """Where logging writes and how much it keeps."""

    __slots__ = (
        "backup_count",
        "console",
        "directory",
        "json_logs",
        "level",
        "max_bytes",
        "quiet",
    )

    def __init__(
        self,
        directory: Path,
        *,
        level: str = "INFO",
        max_bytes: int = 10,
        backup_count: int = 10,
        json_logs: bool = True,
        console: bool = False,
        quiet: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.level = level.upper()
        self.max_bytes = max(1, max_bytes) * 1024 * 1024
        self.backup_count = max(0, backup_count)
        self.json_logs = json_logs
        self.console = console
        self.quiet = quiet


def setup_logging(config: LoggingConfig | None = None) -> Logger:
    """Install handlers on the application root logger. Safe to call twice."""
    global _configured
    with _lock:
        root = logging.getLogger(_ROOT_LOGGER)
        if _configured:
            return root

        if config is None:
            config = LoggingConfig(Path("logs"))
        config.directory.mkdir(parents=True, exist_ok=True)

        root.setLevel(getattr(logging, config.level, logging.INFO))
        root.propagate = False
        # Remove anything a library installed before us.
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()

        text_handler = logging.handlers.RotatingFileHandler(
            config.directory / "shifa.log",
            maxBytes=config.max_bytes,
            backupCount=config.backup_count,
            encoding="utf-8",
            delay=True,
        )
        text_handler.setFormatter(SanitizingFormatter(LOG_FORMAT, LOG_DATE_FORMAT))
        root.addHandler(text_handler)

        if config.json_logs:
            json_handler = logging.handlers.RotatingFileHandler(
                config.directory / "shifa.jsonl",
                maxBytes=config.max_bytes,
                backupCount=config.backup_count,
                encoding="utf-8",
                delay=True,
            )
            json_handler.setFormatter(JsonFormatter())
            root.addHandler(json_handler)

        audit_handler = logging.handlers.RotatingFileHandler(
            config.directory / "shifa-audit.log",
            maxBytes=config.max_bytes,
            backupCount=max(2, config.backup_count),
            encoding="utf-8",
            delay=True,
        )
        audit_handler.setLevel(logging.INFO)
        audit_handler.setFormatter(SanitizingFormatter(LOG_FORMAT, LOG_DATE_FORMAT))
        audit_handler.addFilter(lambda r: bool(getattr(r, "audit", False)))
        root.addHandler(audit_handler)

        if config.console or os.environ.get("SHIFA_LOG_CONSOLE") == "1":
            stream = logging.StreamHandler(sys.stderr)
            stream.setFormatter(SanitizingFormatter(LOG_FORMAT, LOG_DATE_FORMAT))
            stream.setLevel(logging.DEBUG if config.level == "DEBUG" else logging.INFO)
            root.addHandler(stream)

        if not config.quiet:
            # Third-party noise: keep it out of the clinic log.
            for noisy in ("urllib3", "asyncio", "PIL", "fontTools"):
                logging.getLogger(noisy).setLevel(logging.WARNING)

        _configured = True
        return root


def get_logger(name: str = "") -> Logger:
    """Return a child of the application root logger."""
    if not _configured:  # pragma: no cover - depends on call order
        setup_logging()
    if not name:
        return logging.getLogger(_ROOT_LOGGER)
    if name.startswith(_ROOT_LOGGER):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_LOGGER}.{name}")


def log_exception(logger: Logger, exc: BaseException, *, level: int = logging.ERROR,
                  context: dict[str, Any] | None = None) -> None:
    """Log an exception with a sanitised context payload."""
    logger.log(
        level,
        sanitize(f"{type(exc).__name__}: {exc}"),
        exc_info=exc,
        extra={"context": sanitize(context or {})},
    )


def shutdown_logging() -> None:
    """Flush and close every handler (called during orderly shutdown)."""
    global _configured
    with _lock:
        root = logging.getLogger(_ROOT_LOGGER)
        for handler in list(root.handlers):
            try:
                handler.flush()
                handler.close()
            except Exception:
                pass
            root.removeHandler(handler)
        _configured = False


def log_file_paths(config: LoggingConfig) -> dict[str, Path]:  # pragma: no cover - convenience
    return {
        "text": config.directory / "shifa.log",
        "json": config.directory / "shifa.jsonl",
        "audit": config.directory / "shifa-audit.log",
    }
