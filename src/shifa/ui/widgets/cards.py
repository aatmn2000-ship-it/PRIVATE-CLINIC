"""Summary cards and alert banners.

These are the small framed tiles used across the dashboard and the record
modules to show a headline number. They are deliberately dumb: they render a
label and a value, carry an optional state that drives the accent colour, and
expose ``set_value()`` so a caller can refresh them in place instead of
rebuilding the whole grid on every autosave tick.
"""

from __future__ import annotations

from typing import ClassVar

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

__all__ = ["StatCard", "StatGrid", "AlertBanner", "InfoCard"]


class StatCard(QFrame):
    """A single key-figure tile: a large value over a small caption."""

    #: ``state`` -> the stylesheet property that ``theme.py`` colours.
    STATES: ClassVar[tuple[str, ...]] = ("neutral", "good", "warn", "bad")

    def __init__(self, label: str = "", value: str = "-", state: str = "neutral",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._state = state if state in self.STATES else "neutral"
        self.setProperty("state", self._state)

        self.value_label = QLabel(value)
        self.value_label.setObjectName("KpiValue")
        self.caption_label = QLabel(label)
        self.caption_label.setObjectName("KpiLabel")
        self.caption_label.setWordWrap(True)

        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(2)
        box.addWidget(self.value_label)
        box.addWidget(self.caption_label)

    # -- behaviour ---------------------------------------------------------
    def set_value(self, value: str, *, state: str | None = None) -> None:
        """Refresh the tile in place; pass ``state`` to recolour it too."""
        self.value_label.setText(str(value))
        if state is not None:
            self.set_state(state)

    def set_label(self, label: str) -> None:
        self.caption_label.setText(str(label))

    def set_state(self, state: str) -> None:
        state = state if state in self.STATES else "neutral"
        if state == self._state:
            return
        self._state = state
        self.setProperty("state", state)
        # A property change only repaints after the style is re-polished.
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    @property
    def state(self) -> str:
        return self._state

    @property
    def value(self) -> str:
        return str(self.value_label.text())


class StatGrid(QWidget):
    """A wrapping row of :class:`StatCard` tiles with a stable column count."""

    def __init__(self, columns: int = 4, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QGridLayout

        self._columns = max(1, int(columns))
        self._cards: list[StatCard] = []
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)

    def add(self, label: str, value: str = "-", state: str = "neutral") -> StatCard:
        card = StatCard(label, value, state)
        self._cards.append(card)
        index = len(self._cards) - 1
        self.grid.addWidget(card, index // self._columns, index % self._columns)
        return card

    def clear(self) -> None:
        for card in self._cards:
            self.grid.removeWidget(card)
            card.deleteLater()
        self._cards.clear()

    @property
    def cards(self) -> list[StatCard]:
        return list(self._cards)

    def __len__(self) -> int:
        return len(self._cards)


class AlertBanner(QFrame):
    """A coloured strip used for warnings that are not errors (low stock,
    expiring batches, outstanding balances)."""

    def __init__(self, message: str = "", severity: str = "warn",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AlertBanner")
        self._severity = severity
        self.setProperty("severity", severity)

        self.label = QLabel(message)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.addWidget(self.label)
        row.addStretch(1)

    def set_message(self, message: str, *, severity: str | None = None) -> None:
        self.label.setText(str(message))
        if severity is not None:
            self.set_severity(severity)

    def set_severity(self, severity: str) -> None:
        severity = severity if severity in ("info", "warn", "bad", "good") else "warn"
        if severity == self._severity:
            return
        self._severity = severity
        self.setProperty("severity", severity)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    @property
    def severity(self) -> str:
        return self._severity


class InfoCard(QFrame):
    """A titled panel holding a block of detail lines - used for the read-only
    half of a record screen (patient demographics, invoice summary)."""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")

        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")

        self._fields: dict[str, QLabel] = {}
        self._order: list[str] = []

        from PySide6.QtWidgets import QGridLayout

        self.body = QGridLayout()
        self.body.setContentsMargins(14, 4, 14, 12)
        self.body.setHorizontalSpacing(16)
        self.body.setVerticalSpacing(4)

        box = QVBoxLayout(self)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(4)
        box.addWidget(self.title_label, 0, Qt.AlignLeft)
        box.addLayout(self.body)

    def set_title(self, title: str) -> None:
        self.title_label.setText(str(title))

    def set_field(self, key: str, label: str, value: str) -> None:
        """Add or update one ``label: value`` row, preserving insertion order."""
        key = str(key)
        if key not in self._fields:
            self._order.append(key)
            name = QLabel(label)
            name.setObjectName("FieldLabel")
            name.setProperty("role", "muted")
            value_label = QLabel(str(value))
            value_label.setWordWrap(True)
            value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row = len(self._order) - 1
            self.body.addWidget(name, row, 0, Qt.AlignTop)
            self.body.addWidget(value_label, row, 1, Qt.AlignTop)
            self._fields[key] = value_label
        else:
            self._fields[key].setText(str(value))

    def clear(self) -> None:
        while self.body.count():
            item = self.body.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._fields.clear()
        self._order.clear()

    def value_of(self, key: str) -> str:
        label = self._fields.get(str(key))
        return str(label.text()) if label is not None else ""

    @property
    def keys(self) -> list[str]:
        return list(self._order)
