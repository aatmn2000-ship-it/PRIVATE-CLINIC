"""A read-only record grid for the list half of every record module.

``RecordModule`` builds a bare ``QTableWidget`` and fills it by hand. This widget
wraps that same shape so the population logic lives in one place and can be
reused by the OPD queue and the audit viewer, which need sorting and a
row-level state colour but not the full record-module machinery.

The contract is deliberately the one ``reload()`` already relies on: a
``{key: heading}`` column map, an optional per-key formatter, the row id parked
in ``Qt.UserRole`` of every cell, and ``selected_id()`` to read the selection
back.
"""

from __future__ import annotations

from typing import Any, Callable, ClassVar

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

__all__ = ["RecordTable"]

Formatter = Callable[[dict[str, Any]], str]


class RecordTable(QWidget):
    """A sortable, single-selection, non-editable table of dictionary rows."""

    #: Row ids are parked here so a click resolves back to a record.
    ID_ROLE: ClassVar[int] = Qt.UserRole

    #: ``state`` -> a stylesheet property ``theme.py`` colours.
    STATES: ClassVar[tuple[str, ...]] = ("normal", "muted", "warn", "bad", "good")

    #: Emitted with the row id (or ``None`` when the selection is cleared).
    row_selected = Signal(object)
    #: Emitted with the row id on a double click - opens the record.
    row_activated = Signal(object)

    def __init__(self, columns: dict[str, str] | None = None, *,
                 formatters: dict[str, Formatter] | None = None,
                 state_of: Callable[[dict[str, Any]], str] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._columns: dict[str, str] = dict(columns or {})
        self._formatters: dict[str, Formatter] = dict(formatters or {})
        self._state_of = state_of
        self._rows: list[dict[str, Any]] = []
        self._selected_id: int | None = None

        self.table = QTableWidget(0, max(1, len(self._columns)))
        self.table.setHorizontalHeaderLabels(list(self._columns.values()))
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        # Enabling sorting publishes QHeaderView's built-in default indicator -
        # column 0, *descending* - which would silently reverse every load. Set an
        # explicit, predictable default instead; reloads preserve whatever the user
        # clicks afterwards.
        self.table.horizontalHeader().setSortIndicator(0, Qt.AscendingOrder)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self._emit_activated())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)

    # -- columns -----------------------------------------------------------
    def set_columns(self, columns: dict[str, str]) -> None:
        self._columns = dict(columns)
        keys = list(self._columns)
        self.table.setSortingEnabled(False)
        self.table.setColumnCount(max(1, len(keys)))
        self.table.setHorizontalHeaderLabels(list(self._columns.values()))
        self.set_rows(self._rows)
        self.table.setSortingEnabled(True)

    def set_formatter(self, key: str, formatter: Formatter) -> None:
        self._formatters[str(key)] = formatter

    # -- rows --------------------------------------------------------------
    def set_rows(self, rows: list[dict[str, Any]] | None) -> None:
        """Replace the grid contents, preserving the current selection."""
        keep = self._selected_id
        self._rows = [dict(r) for r in (rows or [])]
        keys = list(self._columns)

        # Sorting while repopulating reorders rows mid-write and misaligns cells.
        # Remember the header's sort state: switching sorting back on at the end
        # re-sorts immediately, so without this every reload would reshuffle.
        header = self.table.horizontalHeader()
        sort_column = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(self._rows))
        self.table.setColumnCount(max(1, len(keys)))

        for row_index, row in enumerate(self._rows):
            state = ""
            if self._state_of is not None:
                try:
                    state = str(self._state_of(row))
                except Exception:  # noqa: BLE001 - a bad row must not blank the grid
                    state = ""
            if state not in self.STATES:
                state = "normal"
            for col_index, key in enumerate(keys):
                text = self._text_for(key, row)
                item = QTableWidgetItem(text)
                item.setData(self.ID_ROLE, row.get("id"))
                item.setToolTip(text)
                if state != "normal":
                    item.setData(Qt.UserRole + 1, state)
                self.table.setItem(row_index, col_index, item)
            if state != "normal":
                self._tag_row(row_index, state)

        self.table.resizeColumnsToContents()
        # Turning sorting back on always re-sorts by the header indicator, which
        # defaults to column 0 descending even when nothing is displayed. Pick the
        # order explicitly so a reload is deterministic and preserves whatever the
        # user had clicked.
        self.table.setSortingEnabled(True)
        if sort_column >= 0 and self._rows:
            self.table.sortItems(sort_column, sort_order)
        self._select_id(keep)

    def _text_for(self, key: str, row: dict[str, Any]) -> str:
        formatter = self._formatters.get(key)
        if formatter is not None:
            try:
                return str(formatter(row))
            except Exception:  # noqa: BLE001 - fall back to the raw value
                pass
        value = row.get(key)
        return "" if value is None else str(value)

    def _tag_row(self, row_index: int, state: str) -> None:
        for col_index in range(self.table.columnCount()):
            item = self.table.item(row_index, col_index)
            if item is not None:
                item.setData(Qt.UserRole + 1, state)

    # -- selection ---------------------------------------------------------
    def selected_id(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        value = item.data(self.ID_ROLE)
        return int(value) if value is not None else None

    def select_id(self, row_id: int | None) -> bool:
        """Select the row holding ``row_id``; returns whether it was found."""
        if row_id is None:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            return False
        for row_index in range(self.table.rowCount()):
            item = self.table.item(row_index, 0)
            if item is not None and item.data(self.ID_ROLE) == row_id:
                self.table.selectRow(row_index)
                self.table.scrollToItem(item)
                return True
        return False

    def _select_id(self, row_id: int | None) -> None:
        if row_id is not None and not self.select_id(row_id):
            self._selected_id = None

    def _on_selection_changed(self) -> None:
        row_id = self.selected_id()
        if row_id == self._selected_id:
            return
        self._selected_id = row_id
        self.row_selected.emit(row_id)

    def _emit_activated(self) -> None:
        row_id = self.selected_id()
        if row_id is not None:
            self.row_activated.emit(row_id)

    # -- introspection -----------------------------------------------------
    @property
    def rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows]

    @property
    def columns(self) -> dict[str, str]:
        return dict(self._columns)

    def row_count(self) -> int:
        return self.table.rowCount()

    def clear(self) -> None:
        self.set_rows([])

    def focus_table(self) -> None:
        self.table.setFocus(Qt.OtherFocusReason)
