"""Form builder that renders a :class:`~shifa.core.validation.Field` list.

One implementation drives every data-entry screen in the application, which is
what makes twelve modules affordable to build and - more importantly - makes
them behave identically: the same validation, the same autosave hook, the same
error highlighting.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import from_db_date, today
from shifa.core.validation import Field, from_paisa
from shifa.ui.i18n import get_translator

__all__ = ["FieldEditor", "FormBuilder"]

_LOG = get_logger("ui.forms")


class FieldEditor:
    """One label + input pair, able to read and write its own value."""

    def __init__(self, field: Field, translator=None) -> None:
        self.field = field
        self.tr = translator or get_translator()
        self._listeners: list[Callable[[], None]] = []
        self._suppress = 0
        self.widget = self._build()
        self.error_label = QLabel("")
        self.error_label.setProperty("role", "danger")
        self.error_label.setVisible(False)
        self.error_label.setWordWrap(True)
        self._connect_change_signal()

    # ------------------------------------------------------------------
    def on_change(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` whenever the user edits this field."""
        self._listeners.append(callback)

    def _connect_change_signal(self) -> None:
        """Watch the signal that fires on user input for this widget type."""
        widget = self.widget
        if isinstance(widget, QComboBox):
            widget.currentIndexChanged.connect(self._emit_change)
        elif isinstance(widget, QCheckBox):
            widget.toggled.connect(self._emit_change)
        elif isinstance(widget, QPlainTextEdit):
            widget.textChanged.connect(self._emit_change)
        elif isinstance(widget, (QDoubleSpinBox, QSpinBox)):
            widget.valueChanged.connect(self._emit_change)
        elif isinstance(widget, QDateEdit):
            widget.dateChanged.connect(self._emit_change)
        elif isinstance(widget, QLineEdit):
            widget.textChanged.connect(self._emit_change)

    def _emit_change(self, *_args: Any) -> None:
        # Loading or clearing a record writes through set_value(); that is not
        # user input and must not mark the form dirty.
        if self._suppress:
            return
        for callback in self._listeners:
            try:
                callback()
            except Exception:
                _LOG.exception("form change listener failed")

    # ------------------------------------------------------------------
    def _build(self) -> QWidget:
        kind = self.field.kind
        if kind == "choice":
            widget: QWidget = QComboBox()
            combo = widget
            combo.addItem("", None)
            for choice in self.field.choices or ():
                combo.addItem(str(choice).replace("_", " ").title(), choice)
            return widget
        if kind == "bool":
            box = QCheckBox(self.field.label)
            return box
        if kind == "multiline":
            editor = QPlainTextEdit()
            editor.setPlaceholderText(self.field.placeholder)
            editor.setFixedHeight(72)
            return editor
        if kind in ("money", "number", "percent"):
            spin = QDoubleSpinBox()
            spin.setDecimals(2)
            spin.setMinimum(float(self.field.minimum if self.field.minimum is not None else 0))
            spin.setMaximum(float(self.field.maximum if self.field.maximum is not None
                                  else 1_000_000_000))
            if kind == "money":
                spin.setPrefix("Rs ")
                spin.setGroupSeparatorShown(True)
            if kind == "percent":
                spin.setSuffix(" %")
                spin.setMaximum(100.0)
            return spin
        if kind == "integer":
            box_int = QSpinBox()
            box_int.setMinimum(int(self.field.minimum if self.field.minimum is not None
                                   else 0))
            box_int.setMaximum(int(self.field.maximum if self.field.maximum is not None
                                   else 1_000_000))
            return box_int
        if kind in ("date", "dob"):
            picker = QDateEdit()
            picker.setCalendarPopup(True)
            picker.setDisplayFormat("dd/MM/yyyy")
            picker.setDate(today())
            picker.setSpecialValueText(" ")
            return picker
        line = QLineEdit()
        line.setPlaceholderText(self.field.placeholder)
        line.setMaxLength(self.field.max_len)
        if self.field.kind == "password":
            line.setEchoMode(QLineEdit.Password)
        if self.field.sensitive:
            line.setProperty("sensitive", True)
        return line

    # ------------------------------------------------------------------
    def value(self) -> Any:
        kind = self.field.kind
        widget = self.widget
        if kind == "choice":
            assert isinstance(widget, QComboBox)
            return widget.currentData()
        if kind == "bool":
            assert isinstance(widget, QCheckBox)
            return widget.isChecked()
        if kind == "multiline":
            assert isinstance(widget, QPlainTextEdit)
            return widget.toPlainText().strip()
        if kind in ("money", "number", "percent"):
            assert isinstance(widget, QDoubleSpinBox)
            return widget.value()
        if kind == "integer":
            assert isinstance(widget, QSpinBox)
            return widget.value()
        if kind in ("date", "dob"):
            assert isinstance(widget, QDateEdit)
            qt_date = widget.date()
            if qt_date.year() < 1900:
                return None
            return f"{qt_date.year():04d}-{qt_date.month():02d}-{qt_date.day():02d}"
        assert isinstance(widget, QLineEdit)
        return widget.text().strip()

    def set_value(self, value: Any) -> None:
        self._suppress += 1
        try:
            self._apply_value(value)
        finally:
            self._suppress -= 1

    def _apply_value(self, value: Any) -> None:
        kind = self.field.kind
        widget = self.widget
        if value is None:
            value = "" if kind not in ("money", "number", "percent", "integer", "bool") else 0
        if kind == "choice":
            assert isinstance(widget, QComboBox)
            index = widget.findData(value)
            widget.setCurrentIndex(index if index >= 0 else 0)
        elif kind == "bool":
            assert isinstance(widget, QCheckBox)
            widget.setChecked(bool(value))
        elif kind == "multiline":
            assert isinstance(widget, QPlainTextEdit)
            widget.setPlainText(str(value))
        elif kind in ("money", "number", "percent"):
            assert isinstance(widget, QDoubleSpinBox)
            amount = float(from_paisa(value)) if kind == "money" else float(value or 0)
            widget.setValue(amount)
        elif kind == "integer":
            assert isinstance(widget, QSpinBox)
            widget.setValue(int(value or 0))
        elif kind in ("date", "dob"):
            assert isinstance(widget, QDateEdit)
            parsed = from_db_date(value) if isinstance(value, str) else value
            if parsed is None:
                widget.setDate(widget.minimumDate())
            else:
                widget.setDate(QDate(parsed.year, parsed.month, parsed.day))
        else:
            assert isinstance(widget, QLineEdit)
            widget.setText("" if value is None else str(value))

    # ------------------------------------------------------------------
    def show_error(self, message: str) -> None:
        self.widget.setProperty("invalid", bool(message))
        self.widget.style().unpolish(self.widget)
        self.widget.style().polish(self.widget)
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def clear_error(self) -> None:
        self.show_error("")

    def set_enabled(self, enabled: bool) -> None:
        self.widget.setEnabled(enabled)


class FormBuilder(QWidget):
    """Lays a list of :class:`Field` out as a validated form."""

    def __init__(self, fields: list[Field], *, columns: int = 2,
                 translator=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tr = translator or get_translator()
        self.editors: dict[str, FieldEditor] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight if self.tr.is_rtl else Qt.AlignLeft)
        form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        for field in fields:
            editor = FieldEditor(field, self.tr)
            self.editors[field.name] = editor
            holder = QWidget()
            holder_layout = QVBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.setSpacing(2)
            holder_layout.addWidget(editor.widget)
            holder_layout.addWidget(editor.error_label)
            form.addRow(editor.field.label, holder)
        layout.addLayout(form)
        layout.addStretch(1)

    # ------------------------------------------------------------------
    def on_change(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` when the user edits any field.

        This is what makes the periodic autosave actually fire: without it
        nothing notices that the user has typed, so the journal is only
        written when the module is closed.
        """
        for editor in self.editors.values():
            editor.on_change(callback)

    def values(self) -> dict[str, Any]:
        return {name: editor.value() for name, editor in self.editors.items()}

    def set_values(self, data: dict[str, Any]) -> None:
        for name, editor in self.editors.items():
            if name in data:
                editor.set_value(data[name])

    def clear(self) -> None:
        for editor in self.editors.values():
            editor.set_value(None)
            editor.clear_error()

    def show_errors(self, errors: dict[str, str]) -> None:
        for name, editor in self.editors.items():
            editor.show_error(errors.get(name, ""))

    def clear_errors(self) -> None:
        for editor in self.editors.values():
            editor.clear_error()

    def set_enabled(self, enabled: bool) -> None:
        for editor in self.editors.values():
            editor.set_enabled(enabled)

    def focus_first(self) -> None:
        for editor in self.editors.values():
            editor.widget.setFocus()
            break

    def separator(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        return line
