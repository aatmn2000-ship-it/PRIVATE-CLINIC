"""Base class for the UI modules.

Every section of the application is a :class:`BaseModule` subclass exposing
``widget``, ``activate()``, ``deactivate()`` and ``shutdown()``. Those three
lifecycle hooks are what :class:`~shifa.core.lazy.ModuleHost` calls, so a module
can free its own resources before it is dropped from memory.

:class:`RecordModule` adds the standard "searchable table + side form" screen
that most sections need: paging, sorting, autosave of the half-typed record,
permission-aware buttons and inline validation errors.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from shifa.core.exceptions import ShifaError, ValidationError
from shifa.core.logging_setup import get_logger
from shifa.core.validation import Field, Validator
from shifa.ui.i18n import get_translator
from shifa.ui.widgets.forms import FormBuilder

__all__ = ["BaseModule", "ModuleErrorCard", "RecordModule"]

_LOG = get_logger("ui.module")


def _interactive() -> bool:
    """True when a person can dismiss a modal dialog.

    A headless or automated run has nobody to click "OK", and a modal dialog
    with no event loop to serve it blocks the thread indefinitely.
    """
    import os

    if os.environ.get("QT_QPA_PLATFORM", "").lower() in ("offscreen", "minimal"):
        return False
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                or sys.platform.startswith(("win", "darwin")))


class BaseModule:
    """Contract every module implements."""

    id: str = ""
    title: str = ""

    def __init__(self, context, spec=None) -> None:
        self.context = context
        self.spec = spec
        self.tr = get_translator()
        self._widget: QWidget | None = None
        #: Set by subclasses that show a status line; used by report_error().
        self.status_label = None

    # -- lifecycle ----------------------------------------------------------
    @property
    def widget(self) -> QWidget:
        if self._widget is None:
            self._widget = self.build()
        return self._widget

    def build(self) -> QWidget:
        raise NotImplementedError

    def activate(self) -> None:
        """Called when the module becomes visible. Refresh data here."""

    def deactivate(self) -> None:
        """Called when the user navigates away. Flush pending edits here."""

    def shutdown(self) -> None:
        """Called just before the module is unloaded from memory."""

    # -- helpers ------------------------------------------------------------
    def report_error(self, exc: BaseException, *, title: str = "") -> None:
        """Log the failure and surface it to the user.

        The dialog is modal, which would block forever if nobody is there to
        dismiss it, so it is skipped entirely in a non-interactive session
        (tests, or a run with no display). The log entry is written either way,
        so nothing is ever silently swallowed.
        """
        message = exc.user_message if isinstance(exc, ShifaError) else str(exc)
        _LOG.error("module %s error: %s", self.id, exc, exc_info=exc)
        if self.status_label is not None:
            self.status_label.setText(message)
        if not _interactive():
            return
        box = QMessageBox(self._widget)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(title or self.tr.tr("error.title"))
        box.setText(message)
        if isinstance(exc, ShifaError):
            box.setInformativeText(f"Reference: {exc.code}")
        box.exec()

    def can(self, permission: str) -> bool:
        return self.context.can(permission)


class ModuleErrorCard(QWidget):
    """Shown in place of a module that failed to load."""

    def __init__(self, module_id: str, message: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        title = QLabel(self.tr("error.title") if hasattr(self, "tr") else "Error")
        title.setProperty("role", "danger")
        body = QLabel(f"The '{module_id}' section could not be opened.\n\n{message}")
        body.setWordWrap(True)
        hint = QLabel("The full traceback is in the application log "
                      "(logs/shifa.log). Other sections still work normally.")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(body)
        layout.addWidget(hint)
        layout.addStretch(1)

    @staticmethod
    def tr(key: str) -> str:
        return get_translator().tr(key)


class RecordModule(BaseModule):
    """Table + form CRUD screen driven by declarative configuration."""

    #: Column key -> header label.
    columns: dict[str, str] = {}
    #: Fields used to build the side form.
    form_fields: list[Field] = []
    #: Permission prefix, e.g. ``patients``.
    permission: str = ""
    #: Service accessor on the context, e.g. ``patients``.
    service_name: str = ""
    page_size: int = 25
    #: Formats a raw row for display: ``{column: callable(row) -> str}``.
    formatters: dict[str, Callable[[dict[str, Any]], str]] = {}

    searchChanged = Signal(str)

    def __init__(self, context, spec=None) -> None:
        super().__init__(context, spec)
        self.current_id: int | None = None
        self.validator = Validator(self.form_fields) if self.form_fields else None
        self._autosave_timer: QTimer | None = None
        self._dirty = False

    # ------------------------------------------------------------------
    @property
    def service(self):
        return getattr(self.context, self.service_name)

    def build(self) -> QWidget:
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel(self.spec.title if self.spec else self.title)
        title.setProperty("role", "title")
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText(self.tr.tr("action.search"))
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setMaximumWidth(320)
        self.search_box.textChanged.connect(self._on_search)
        refresh = QPushButton(self.tr.tr("action.refresh"))
        refresh.clicked.connect(self.reload)
        self.new_button = QPushButton(self.tr.tr("action.new"))
        self.new_button.setProperty("role", "primary")
        self.new_button.clicked.connect(self.new_record)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.search_box)
        header.addWidget(refresh)
        header.addWidget(self.new_button)
        layout.addLayout(header)

        splitter = QSplitter(Qt.Horizontal)
        self.table = QTableWidget(0, max(1, len(self.columns)))
        self.table.setHorizontalHeaderLabels(list(self.columns.values()))
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_select)
        splitter.addWidget(self.table)

        self.form_panel = QWidget()
        self.form_panel.setObjectName("Card")
        form_layout = QVBoxLayout(self.form_panel)
        form_layout.setContentsMargins(12, 12, 12, 12)
        form_layout.setSpacing(8)
        if self.form_fields:
            self.form = FormBuilder(self.form_fields, translator=self.tr)
            # Typing must start the periodic autosave; nothing else observes it.
            self.form.on_change(self.mark_dirty)
            form_layout.addWidget(self.form)
        buttons = QHBoxLayout()
        self.save_button = QPushButton(self.tr.tr("action.save"))
        self.save_button.setProperty("role", "primary")
        self.save_button.clicked.connect(self.save)
        self.delete_button = QPushButton(self.tr.tr("action.delete"))
        self.delete_button.setProperty("role", "danger")
        self.delete_button.clicked.connect(self.delete)
        cancel = QPushButton(self.tr.tr("action.cancel"))
        cancel.clicked.connect(self.new_record)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        form_layout.addLayout(buttons)
        splitter.addWidget(self.form_panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        footer = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setProperty("role", "muted")
        self.pager = QHBoxLayout()
        self.prev_button = QPushButton(self.tr.tr("action.previous"))
        self.next_button = QPushButton(self.tr.tr("action.next"))
        self.prev_button.clicked.connect(lambda: self._page(-1))
        self.next_button.clicked.connect(lambda: self._page(1))
        self.page_label = QLabel("")
        self.pager.addWidget(self.prev_button)
        self.pager.addWidget(self.page_label)
        self.pager.addWidget(self.next_button)
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        footer.addLayout(self.pager)
        layout.addLayout(footer)

        self._apply_permissions()
        self.page = 1
        self.reload()
        return root

    def _apply_permissions(self) -> None:
        self.new_button.setEnabled(self.can(f"{self.permission}.create"))
        self.save_button.setEnabled(self.can(f"{self.permission}.edit"))
        self.delete_button.setEnabled(self.can(f"{self.permission}.delete"))

    # ------------------------------------------------------------------
    def reload(self) -> None:
        try:
            result = self.service.list_page(
                search=self.search_box.text().strip(), page=getattr(self, "page", 1),
                page_size=self.page_size)
        except ShifaError as exc:
            self.status_label.setText(exc.user_message)
            return
        keys = list(self.columns)
        self.table.setRowCount(len(result.rows))
        self.table.setColumnCount(max(1, len(keys)))
        for row_index, row in enumerate(result.rows):
            for col_index, key in enumerate(keys):
                formatter = self.formatters.get(key)
                text = formatter(row) if formatter else str(row.get(key) if row.get(key)
                                                            is not None else "")
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, row.get("id"))
                item.setToolTip(text)
                self.table.setItem(row_index, col_index, item)
        self.table.resizeColumnsToContents()
        self.status_label.setText(
            self.tr.tr("table.rows", start=result.range_start, end=result.range_end,
                       total=result.total))
        self.page_label.setText(
            self.tr.tr("table.page", page=result.page, pages=result.page_count))
        self.prev_button.setEnabled(result.has_previous)
        self.next_button.setEnabled(result.has_next)

    def _on_search(self, _text: str) -> None:
        self.page = 1
        self.reload()

    def _page(self, delta: int) -> None:
        self.page = max(1, getattr(self, "page", 1) + delta)
        self.reload()

    def _on_select(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        row_id = items[0].data(Qt.UserRole)
        if row_id is None:
            return
        self.load(int(row_id))

    def load(self, row_id: int) -> None:
        try:
            record = self.service.get(row_id)
        except ShifaError as exc:
            self.status_label.setText(exc.user_message)
            return
        self.current_id = row_id
        if self.form_fields:
            self.form.set_values(record)
            self.form.clear_errors()
        self._dirty = False

    # ------------------------------------------------------------------
    def new_record(self) -> None:
        self.current_id = None
        if self.form_fields:
            self.form.clear()
        self._dirty = False
        self._stop_autosave()

    def save(self) -> None:
        if not self.form_fields:
            return
        data = self.form.values()
        errors = self.validator.errors(data, partial=self.current_id is not None) \
            if self.validator else {}
        self.form.show_errors(errors)
        if errors:
            self.status_label.setText(next(iter(errors.values())))
            return
        # A new record is journaled under "new"; once create() returns it has a
        # real id, so both keys may hold a journal entry.
        journal_key = self.current_id or "new"
        try:
            if self.current_id is None:
                # Routed through self.create(), not self.service.create(), so a
                # module that needs a domain entry point (patients.register,
                # encounters.open_encounter, ...) is actually used.
                self.current_id = int(self.create(data) or 0) or None
                self.status_label.setText("Saved.")
            else:
                self.update(data)
                self.status_label.setText("Updated.")
        except ValidationError as exc:
            self.form.show_errors({exc.field: exc.user_message} if exc.field else {})
            self.status_label.setText(exc.user_message)
            return
        except ShifaError as exc:
            self.report_error(exc)
            return
        self._dirty = False
        self._stop_autosave()
        self._clear_autosave(journal_key)
        self.reload()

    def _clear_autosave(self, journal_key: Any) -> None:
        """Drop the journal entry now that the record is safely in the database.

        Without this the entry stays on disk and in the journal table, so the
        next start-up offers to recover a record the user already saved - and
        accepting would overwrite the stored row with the older draft.
        """
        manager = getattr(self.context, "autosave", None)
        if manager is None:
            return
        keys = {journal_key, self.current_id or "new"}
        for entity_id in keys:
            try:
                manager.clear(self.service_name, entity_id)
            except Exception:
                _LOG.exception("could not clear the autosave journal for %s/%s",
                               self.service_name, entity_id)

    def delete(self) -> None:
        if self.current_id is None:
            return
        confirm = QMessageBox.question(
            self._widget, self.tr.tr("action.confirm"),
            self.tr.tr("table.confirm_delete"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirm != QMessageBox.Yes:
            return
        deleted_id = self.current_id
        try:
            self.service.delete(self.current_id)
        except ShifaError as exc:
            self.report_error(exc)
            return
        # Otherwise a journal entry for a record the user deliberately deleted
        # survives, and the next start-up offers to bring it back.
        self._clear_autosave(deleted_id)
        self.new_record()
        self.reload()

    # ------------------------------------------------------------------
    # autosave of the in-progress form
    # ------------------------------------------------------------------
    def mark_dirty(self) -> None:
        self._dirty = True
        self._start_autosave()

    def _start_autosave(self) -> None:
        manager = getattr(self.context, "autosave", None)
        if manager is None or self._autosave_timer is not None:
            return
        self._autosave_timer = QTimer(self._widget)
        self._autosave_timer.setInterval(max(1000, manager.interval_sec * 1000))
        self._autosave_timer.timeout.connect(self._autosave_now)
        self._autosave_timer.start()

    def _autosave_now(self) -> None:
        manager = getattr(self.context, "autosave", None)
        if manager is None or not self._dirty or not self.form_fields:
            return
        manager.mark_dirty(self.service_name, self.current_id or "new", self.form.values())

    def _stop_autosave(self) -> None:
        if self._autosave_timer is not None:
            self._autosave_timer.stop()
            self._autosave_timer.deleteLater()
            self._autosave_timer = None

    # ------------------------------------------------------------------
    # -- write hooks (subclasses override to reach domain entry points) -----
    def create(self, data: dict) -> int:
        """Create a record. Overridden where a domain method is required."""
        return self.service.create(data)

    def update(self, data: dict) -> int:
        """Update the current record."""
        return self.service.update(self.current_id, data)

    def activate(self) -> None:
        self.reload()

    def deactivate(self) -> None:
        self._autosave_now()

    def shutdown(self) -> None:
        self._autosave_now()
        self._stop_autosave()
