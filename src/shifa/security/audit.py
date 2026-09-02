"""Tamper-evident audit trail.

Every security-relevant action is written to ``audit_log`` with a rolling
SHA-256 chain::

    hash_chain[i] = SHA256( hash_chain[i-1] + canonical(entry[i]) )

Deleting or editing a historical row breaks the chain from that point on, and
:func:`AuditTrail.verify_chain` finds exactly where. This gives a clinic an
evidentiary record without needing a separate WORM store.

Writes never raise into the caller's transaction: if auditing fails the event
is written to the log file instead and surfaced as a warning.
"""

from __future__ import annotations

import hashlib
import json
import socket
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from shifa.core.database import Database
from shifa.core.logging_setup import get_logger, sanitize
from shifa.core.timeutil import now, to_iso

__all__ = ["GENESIS_HASH", "AuditEntry", "AuditTrail", "canonical_json"]


def canonical_json(payload: dict) -> str:
    """Stable JSON used for hashing.

    Sorted keys and compact separators, so the same record always
    produces the same bytes regardless of insertion order.
    """
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)

_LOG = get_logger("audit")
GENESIS_HASH = "0" * 64


@dataclass(slots=True)
class AuditEntry:
    id: int
    at: str
    user_id: int | None
    username: str | None
    action: str
    entity: str | None
    entity_id: str | None
    summary: str | None
    severity: str
    host: str | None
    ip_address: str | None
    module: str | None
    details: dict[str, Any] = field(default_factory=dict)
    hash_chain: str | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> AuditEntry:
        raw = row.get("details")
        try:
            details = json.loads(raw) if raw else {}
        except (TypeError, json.JSONDecodeError):
            details = {"_unparsed": str(raw)[:500]}
        return cls(
            id=int(row["id"]), at=str(row.get("at") or ""),
            user_id=row.get("user_id"), username=row.get("username"),
            action=str(row.get("action") or ""), entity=row.get("entity"),
            entity_id=row.get("entity_id"), summary=row.get("summary"),
            severity=str(row.get("severity") or "INFO"), host=row.get("host"),
            ip_address=row.get("ip_address"), module=row.get("module"),
            details=details, hash_chain=row.get("hash_chain"),
        )

    def canonical(self) -> str:
        """Stable serialisation used for the hash chain."""
        payload = {
            "id": self.id, "at": self.at, "user_id": self.user_id,
            "username": self.username, "action": self.action, "entity": self.entity,
            "entity_id": self.entity_id, "summary": self.summary,
            "severity": self.severity, "host": self.host, "ip": self.ip_address,
            "module": self.module, "details": self.details,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class AuditTrail:
    """Append-only, hash-chained security log."""

    def __init__(self, db: Database, *, hostname: str | None = None) -> None:
        self.db = db
        self._hostname = hostname or socket.gethostname()
        self._last_hash: str | None = None

    # -- writing ------------------------------------------------------------
    def record(
        self,
        action: str,
        *,
        user_id: int | None = None,
        username: str | None = None,
        entity: str | None = None,
        entity_id: Any = None,
        summary: str | None = None,
        severity: str = "INFO",
        module: str | None = None,
        details: dict[str, Any] | None = None,
        ip_address: str | None = None,
    ) -> int:
        """Append one audit entry. Returns the new row id (0 if it failed)."""
        stamp = to_iso(now())
        safe_details = sanitize(details or {})
        try:
            payload = json.dumps(safe_details, ensure_ascii=False, default=str)
        except (TypeError, ValueError):  # pragma: no cover
            payload = "{}"

        try:
            previous = self._head_hash()
            row_id = self.db.insert("audit_log", {
                "at": stamp,
                "user_id": user_id,
                "username": username,
                "action": action,
                "entity": entity,
                "entity_id": None if entity_id is None else str(entity_id),
                "summary": (summary or "")[:500] or None,
                "severity": severity,
                "host": self._hostname,
                "ip_address": ip_address,
                "module": module,
                "details": payload,
                "hash_chain": None,
            })
            digest = self._chain(previous, {
                "id": row_id, "at": stamp, "user_id": user_id, "username": username,
                "action": action, "entity": entity,
                "entity_id": None if entity_id is None else str(entity_id),
                "summary": (summary or "")[:500] or None, "severity": severity,
                "host": self._hostname, "ip": ip_address, "module": module,
                "details": safe_details,
            })
            self.db.execute("UPDATE audit_log SET hash_chain=? WHERE id=?", (digest, row_id))
            self._last_hash = digest
            _LOG.info("audit %s %s/%s by %s", action, entity or "-", entity_id or "-",
                      username or "system",
                      extra={"audit": True, "context": {"action": action, "entity": entity}})
            return int(row_id)
        except Exception as exc:
            _LOG.error("AUDIT WRITE FAILED for %s: %s", action, exc, exc_info=exc)
            return 0

    def _head_hash(self) -> str:
        if self._last_hash:
            return self._last_hash
        value = self.db.scalar(
            "SELECT hash_chain FROM audit_log WHERE hash_chain IS NOT NULL "
            "ORDER BY id DESC LIMIT 1")
        self._last_hash = str(value) if value else GENESIS_HASH
        return self._last_hash

    @staticmethod
    def _chain(previous: str, entry: dict[str, Any]) -> str:
        canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False, default=str)
        return hashlib.sha256(f"{previous}|{canonical}".encode()).hexdigest()

    # -- reading ------------------------------------------------------------
    def query(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        action: str | None = None,
        username: str | None = None,
        entity: str | None = None,
        entity_id: Any = None,
        severity: str | None = None,
        since: str | None = None,
        until: str | None = None,
        search: str | None = None,
    ) -> list[AuditEntry]:
        where: list[str] = []
        params: list[Any] = []
        if action:
            where.append("action LIKE ?")
            params.append(f"%{action}%")
        if username:
            where.append("username LIKE ?")
            params.append(f"%{username}%")
        if entity:
            where.append("entity = ?")
            params.append(entity)
        if entity_id is not None:
            where.append("entity_id = ?")
            params.append(str(entity_id))
        if severity:
            where.append("severity = ?")
            params.append(severity)
        if since:
            where.append("at >= ?")
            params.append(since)
        if until:
            where.append("at <= ?")
            params.append(until)
        if search:
            where.append("(summary LIKE ? OR details LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        params.extend([max(1, min(int(limit), 5000)), max(0, int(offset))])
        rows = self.db.query(
            f"SELECT * FROM audit_log {clause} ORDER BY id DESC LIMIT ? OFFSET ?", params)
        return [AuditEntry.from_row(r) for r in rows]

    def count(self, *, action: str | None = None, username: str | None = None,
              entity: str | None = None, severity: str | None = None) -> int:
        where: list[str] = []
        params: list[Any] = []
        for column, value in (("action", action), ("username", username),
                              ("entity", entity), ("severity", severity)):
            if value is None:
                continue
            where.append(f"{column} = ?")
            params.append(value)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM audit_log {clause}", params, 0))

    def stats(self, days: int = 30) -> dict[str, Any]:
        cutoff = to_iso(now() - timedelta(days=days))
        total = int(self.db.scalar("SELECT COUNT(*) FROM audit_log", default=0))
        recent = int(self.db.scalar(
            "SELECT COUNT(*) FROM audit_log WHERE at >= ?", (cutoff,), 0))
        by_action = self.db.query(
            "SELECT action, COUNT(*) AS n FROM audit_log GROUP BY action "
            "ORDER BY n DESC LIMIT 15")
        by_severity = self.db.query(
            "SELECT severity, COUNT(*) AS n FROM audit_log GROUP BY severity")
        by_user = self.db.query(
            "SELECT COALESCE(username,'system') AS username, COUNT(*) AS n FROM audit_log "
            "GROUP BY username ORDER BY n DESC LIMIT 10")
        return {"total": total, "recent": recent, "days": days,
                "by_action": by_action, "by_severity": by_severity, "by_user": by_user}

    # -- integrity ----------------------------------------------------------
    def verify_chain(self, *, batch: int = 500) -> dict[str, Any]:
        """Recompute the chain. Returns where it first diverges, if anywhere."""
        expected = GENESIS_HASH
        checked = 0
        broken_at: int | None = None
        missing = 0
        for row in self.db.iterate(
                "SELECT * FROM audit_log ORDER BY id ASC", chunk=batch):
            checked += 1
            stored = row.get("hash_chain")
            if not stored:
                missing += 1
                continue
            entry = AuditEntry.from_row(row)
            digest = self._chain(expected, json.loads(entry.canonical()))
            if digest != stored:
                broken_at = int(row["id"])
                break
            expected = str(stored)
        return {
            "checked": checked,
            "intact": broken_at is None and missing == 0,
            "broken_at_id": broken_at,
            "entries_without_hash": missing,
            "head": expected,
        }

    def prune(self, keep_days: int = 730) -> int:
        """Delete entries older than ``keep_days``. Owner permission required by caller."""
        from shifa.core.timeutil import now as _now
        from shifa.core.timeutil import to_iso as _iso

        cutoff = _iso(_now() - timedelta(days=keep_days))
        cursor = self.db.execute("DELETE FROM audit_log WHERE at < ?", (cutoff,))
        removed = int(cursor.rowcount)
        self._last_hash = None
        if removed:
            self.record("audit.pruned", summary=f"Removed {removed} entries older than "
                                                f"{keep_days} days", severity="WARNING")
        return removed

    def export_jsonl(self, path, *, limit: int = 100_000) -> int:
        """Write the trail to a JSON-lines file for external analysis."""
        from pathlib import Path

        target = Path(path)
        count = 0
        with target.open("w", encoding="utf-8") as handle:
            for row in self.db.iterate("SELECT * FROM audit_log ORDER BY id ASC LIMIT ?",
                                       (limit,)):
                entry = AuditEntry.from_row(row)
                handle.write(json.dumps({
                    "id": entry.id, "at": entry.at, "username": entry.username,
                    "action": entry.action, "entity": entry.entity,
                    "entity_id": entry.entity_id, "summary": entry.summary,
                    "severity": entry.severity, "host": entry.host,
                    "module": entry.module, "details": entry.details,
                    "hash_chain": entry.hash_chain,
                }, ensure_ascii=False) + "\n")
                count += 1
        return count
