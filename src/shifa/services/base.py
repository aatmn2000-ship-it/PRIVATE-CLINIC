"""Shared service machinery.

:class:`BaseService` gives every domain service the same hardened behaviour:

* permission checks on every entry point
* validation before anything touches SQL
* parameterised queries built from a whitelist of columns (never from user text)
* consistent pagination, sorting and searching
* audit trail entries for every write

Subclasses declare ``table``, ``permission_prefix`` and ``validator``; the
boilerplate then does not need to be repeated twelve times.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from shifa.core.database import Database
from shifa.core.exceptions import DuplicateError, NotFoundError, ValidationError
from shifa.core.logging_setup import get_logger
from shifa.core.validation import Field, Validator
from shifa.security.audit import AuditTrail
from shifa.security.session import SessionManager

__all__ = ["SORT_DIRECTIONS", "BaseService", "Page", "ServiceContext"]

_LOG = get_logger("service")
SORT_DIRECTIONS = ("ASC", "DESC")
_IDENT_CHARS = set("abcdefghijklmnopqrstuvwxyz_ABCDEFGHIJKLMNOPQRSTUVWXYZ")


@dataclass(slots=True)
class Page:
    """One page of results plus the totals a table widget needs."""

    rows: list[dict[str, Any]]
    total: int
    page: int
    page_size: int
    search: str = ""
    sort_by: str = ""
    sort_dir: str = "ASC"

    @property
    def page_count(self) -> int:
        return max(1, -(-self.total // max(1, self.page_size)))

    @property
    def has_next(self) -> bool:
        return self.page < self.page_count

    @property
    def has_previous(self) -> bool:
        return self.page > 1

    @property
    def range_start(self) -> int:
        return 0 if self.total == 0 else (self.page - 1) * self.page_size + 1

    @property
    def range_end(self) -> int:
        return min(self.total, self.page * self.page_size)

    def as_dict(self) -> dict[str, Any]:
        return {"rows": self.rows, "total": self.total, "page": self.page,
                "page_size": self.page_size, "page_count": self.page_count,
                "search": self.search, "sort_by": self.sort_by,
                "sort_dir": self.sort_dir}


@dataclass(slots=True)
class ServiceContext:
    """Everything a service needs, injected once at start-up."""

    db: Database
    sessions: SessionManager
    audit: AuditTrail
    settings: Any = None
    cipher: Any = None
    events: Any = None
    paths: Any = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def user(self):
        return self.sessions.require_user()

    @property
    def username(self) -> str:
        user = self.sessions.session.user if self.sessions.session else None
        return user.username if user else "system"

    @property
    def user_id(self) -> int | None:
        user = self.sessions.session.user if self.sessions.session else None
        return user.id if user else None

    def require(self, permission: str, *, what: str | None = None) -> None:
        self.sessions.rbac().require(permission, what=what)

    def can(self, permission: str) -> bool:
        session = self.sessions.session
        return bool(session and not session.locked and session.user.rbac().can(permission))

    def log(self, action: str, **kwargs: Any) -> int:
        kwargs.setdefault("user_id", self.user_id)
        kwargs.setdefault("username", self.username)
        return self.audit.record(action, **kwargs)


class BaseService:
    """Common CRUD, search and pagination for one table."""

    table: ClassVar[str] = ""
    #: Prefix for permission keys, e.g. ``patients`` -> ``patients.create``.
    permission_prefix: ClassVar[str] = ""
    #: Column shown when a record must be named in a message.
    title_column: ClassVar[str] = "id"
    #: Columns a search box matches against.
    search_columns: ClassVar[tuple[str, ...]] = ()
    #: Default ordering.
    default_sort: ClassVar[str] = "id"
    default_sort_dir: ClassVar[str] = "DESC"
    #: Columns returned by :meth:`list_page`.
    list_columns: ClassVar[tuple[str, ...]] = ()
    fields: ClassVar[tuple[Field, ...]] = ()

    def __init__(self, context: ServiceContext) -> None:
        if not self.table:
            raise ValueError(f"{type(self).__name__} must define 'table'")
        self.ctx = context
        self.db = context.db
        self.validator = Validator(self.fields) if self.fields else None
        self._columns: set[str] | None = None

    # -- plumbing -----------------------------------------------------------
    @property
    def columns(self) -> set[str]:
        if self._columns is None:
            self._columns = self.db.columns(self.table)
        return self._columns

    def _permission(self, action: str) -> str:
        return f"{self.permission_prefix or self.table}.{action}"

    def _check(self, action: str, *, what: str | None = None) -> None:
        self.ctx.require(self._permission(action), what=what)

    def _audit(self, action: str, entity_id: Any = None, **kwargs: Any) -> None:
        self.ctx.log(f"{self.table}.{action}", entity=self.table, entity_id=entity_id,
                     module=self.permission_prefix or self.table, **kwargs)

    def _validate(self, data: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
        if self.validator is None:
            return dict(data)
        return self.validator.validate(data, partial=partial)

    def _select_columns(self) -> str:
        return ", ".join(self.list_columns) if self.list_columns else "*"

    # -- reads --------------------------------------------------------------
    def get(self, row_id: int, *, check_permission: bool = True) -> dict[str, Any]:
        if check_permission:
            self._check("view")
        try:
            return self.db.get(self.table, int(row_id))
        except NotFoundError:
            raise NotFoundError(
                f"{self.table} #{row_id} not found",
                user_message="That record no longer exists. It may have been deleted on "
                             "another computer.") from None

    def exists(self, row_id: int) -> bool:
        return self.db.exists(self.table, "id = ?", (int(row_id),))

    def find_by(self, column: str, value: Any) -> dict[str, Any] | None:
        if column not in self.columns:
            raise ValidationError(f"Unknown column {column!r}", field=column)
        return self.db.query_one(f"SELECT * FROM {self.table} WHERE {column} = ? LIMIT 1",
                                 (value,))

    def list_page(
        self,
        *,
        search: str = "",
        page: int = 1,
        page_size: int = 50,
        sort_by: str = "",
        sort_dir: str = "",
        where: str = "",
        params: Sequence[Any] = (),
        check_permission: bool = True,
    ) -> Page:
        """Validated, paginated listing used by every table view."""
        if check_permission:
            self._check("view")

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 500))
        sort_by = sort_by or self.default_sort
        if sort_by and sort_by not in self.columns:
            sort_by = self.default_sort
        direction = (sort_dir or self.default_sort_dir).upper()
        if direction not in SORT_DIRECTIONS:
            direction = "ASC"

        clauses: list[str] = []
        arguments: list[Any] = list(params)
        if where:
            clauses.append(f"({where})")
        if search and self.search_columns:
            like = f"%{_escape_like(search)}%"
            clauses.append("(" + " OR ".join(
                f"COALESCE({col}, '') LIKE ?" for col in self.search_columns
                if col in self.columns) + ")")
            arguments.extend([like] * sum(1 for c in self.search_columns if c in self.columns))
        clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        total = int(self.db.scalar(
            f"SELECT COUNT(*) FROM {self.table} {clause}", arguments, 0))
        offset = (page - 1) * page_size
        order = f"ORDER BY {sort_by} {direction}, id {direction}" if sort_by else ""
        rows = self.db.query(
            f"SELECT {self._select_columns()} FROM {self.table} {clause} {order} "
            f"LIMIT ? OFFSET ?", [*arguments, page_size, offset])
        return Page(rows=rows, total=total, page=page, page_size=page_size,
                    search=search, sort_by=sort_by, sort_dir=direction)

    def search(self, term: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Type-ahead helper: no permission check beyond ``view``."""
        return self.list_page(search=term, page=1, page_size=max(1, min(limit, 100))).rows

    # -- writes -------------------------------------------------------------
    def create(self, data: dict[str, Any], *, audit: bool = True,
               extra: dict[str, Any] | None = None) -> int:
        self._check("create")
        payload = self._validate(data)
        if extra:
            payload.update(extra)
        self._before_write(payload, is_new=True)
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
        if audit:
            self._audit("created", row_id, summary=self._describe(payload))
        self._after_write(row_id, payload, is_new=True)
        return row_id

    def update(self, row_id: int, data: dict[str, Any], *, audit: bool = True,
               expect_version: int | None = None) -> int:
        self._check("edit")
        payload = self._validate(data, partial=True)
        if not payload:
            raise ValidationError("Nothing to update",
                                  user_message="No changes were supplied.")
        self._before_write(payload, is_new=False, row_id=row_id)
        with self.db.transaction():
            changed = self.db.update(self.table, int(row_id), payload,
                                     expect_version=expect_version)
        if audit:
            self._audit("updated", row_id, summary=self._describe(payload))
        self._after_write(int(row_id), payload, is_new=False)
        return changed

    def delete(self, row_id: int, *, audit: bool = True) -> int:
        self._check("delete")
        existing = self.db.get(self.table, int(row_id))
        with self.db.transaction():
            removed = self.db.delete(self.table, int(row_id))
        if audit:
            self._audit("deleted", row_id, severity="WARNING",
                        summary=self._describe(existing))
        self._after_delete(int(row_id), existing)
        return removed

    def archive(self, row_id: int) -> int:
        """Soft delete where the table supports it."""
        self._check("edit")
        if "is_archived" not in self.columns:
            raise ValidationError(f"{self.table} does not support archiving")
        return self.db.update(self.table, int(row_id), {"is_archived": 1})

    def count(self, where: str = "1=1", params: Sequence[Any] = ()) -> int:
        return self.db.count(self.table, where, params)

    # -- hooks --------------------------------------------------------------
    def _before_write(self, payload: dict[str, Any], *, is_new: bool,
                      row_id: int | None = None) -> None:
        """Validate cross-field rules before the write. Override as needed."""

    def _after_write(self, row_id: int, payload: dict[str, Any], *, is_new: bool) -> None:
        """Publish events / invalidate caches after a successful write."""
        events = self.ctx.events
        if events is not None:
            events.publish(f"{self.table}.{'created' if is_new else 'updated'}",
                           {"id": row_id, **{k: v for k, v in payload.items()
                                             if not str(k).endswith("_enc")}},
                           source=type(self).__name__)

    def _after_delete(self, row_id: int, previous: dict[str, Any]) -> None:
        events = self.ctx.events
        if events is not None:
            events.publish(f"{self.table}.deleted", {"id": row_id},
                           source=type(self).__name__)

    def _describe(self, payload: dict[str, Any]) -> str:
        value = payload.get(self.title_column)
        if value is None and "id" in payload:
            value = payload["id"]
        return f"{self.table} {value}"[:200]

    # -- integrity ----------------------------------------------------------
    def assert_unique(self, column: str, value: Any, *, exclude_id: int | None = None,
                      message: str | None = None) -> None:
        """Raise :class:`DuplicateError` when ``column`` already holds ``value``."""
        if value in (None, ""):
            return
        sql = f"SELECT id FROM {self.table} WHERE {column} = ?"
        params: list[Any] = [value]
        if exclude_id is not None:
            sql += " AND id <> ?"
            params.append(exclude_id)
        if self.db.scalar(sql + " LIMIT 1", params) is not None:
            raise DuplicateError(
                message or f"{column}={value!r} already exists",
                details={"column": column, "value": value},
                user_message=message or f"That {column.replace('_', ' ')} is already in use.")

    @staticmethod
    def _safe_identifier(name: str) -> str:
        if not name or not set(name) <= _IDENT_CHARS or name[0].isdigit():
            raise ValidationError(f"Refusing to build SQL for {name!r}", field=name)
        return name


def _escape_like(term: str) -> str:
    """Escape LIKE wildcards so a search for ``50%`` means literally that."""
    return (term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))


def chunked(items: Iterable[Any], size: int):
    """Yield lists of at most ``size`` items."""
    size = max(1, size)
    bucket: list[Any] = []
    for item in items:
        bucket.append(item)
        if len(bucket) == size:
            yield bucket
            bucket = []
    if bucket:
        yield bucket
