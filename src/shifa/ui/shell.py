"""The main window shell.

A fixed navigation rail on one side, a stacked module area on the other, and a
status bar that reports what the resilience systems are doing (autosave
cadence, last backup, server state, signed-in user).

The shell owns the :class:`~shifa.core.lazy.ModuleHost`, so switching sections
loads one module and - once the warm limit is passed - unloads the least
recently used one. That is the whole "only the working module is active"
mechanism, and the status bar shows the resident count so it is visible.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from shifa.core.exceptions import ModuleLoadError
from shifa.core.lazy import ModuleHost, ModuleRegistry, import_module_class
from shifa.core.logging_setup import get_logger
from shifa.ui.i18n import apply_layout_direction, get_translator, set_language
from shifa.ui.modules._base import ModuleErrorCard

__all__ = ["ShellWindow"]

_LOG = get_logger("ui.shell")


class ShellWindow(QMainWindow):
    """Application main window."""

    def __init__(self, context, *, registry: ModuleRegistry | None = None,
                 autosave=None, backups=None) -> None:
        super().__init__()
        self.context = context
        self.tr = get_translator()
        self.registry = registry or ModuleRegistry()
        self.autosave = autosave
        self.backups = backups
        self.started_at = time.monotonic()
        self._nav_buttons: dict[str, Any] = {}
        self._nav_specs: dict[str, Any] = {}
        self._last_input_at = time.monotonic()
        self._last_heartbeat_at = self._last_input_at
        self._nav_group_labels: dict[str, QLabel] = {}
        self._status_widgets: dict[str, QLabel] = {}

        # Expose the resilience managers to modules without a circular import.
        context.autosave = autosave
        context.backups = backups

        self.host = ModuleHost(
            self.registry, self._factory,
            keep_warm=context.settings.performance.module_keep_warm,
            unload_idle=context.settings.performance.unload_idle_modules,
            lazy=context.settings.performance.lazy_load_modules,
        )

        self.setWindowTitle(self.tr.tr("app.name"))
        self.resize(1360, 860)
        self._build()
        # Mirror the chrome for Urdu even when the shell is created outside the
        # launcher (tests, or embedding in another window).
        apply_layout_direction(self, self.tr.language)
        self._start_heartbeats()

    # ------------------------------------------------------------------
    def _factory(self, spec):
        """Instantiate a module from its spec (called by the host)."""
        cls = import_module_class(spec)
        return cls(self.context, spec)

    def _build(self) -> None:
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_nav())

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        right.addWidget(self._build_status_bar())
        wrapper = QWidget()
        wrapper.setLayout(right)
        root.addWidget(wrapper, 1)

        self.setCentralWidget(central)
        self._install_shortcuts()

    def _build_nav(self) -> QWidget:
        rail = QScrollArea()
        rail.setObjectName("NavRail")
        rail.setWidgetResizable(True)
        rail.setFrameShape(QScrollArea.NoFrame)
        rail.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rail.setFixedWidth(224)

        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(2)

        self._brand = QLabel(self.tr.tr("app.name"))
        self._brand.setObjectName("NavBrand")
        self._brand.setWordWrap(True)
        self._tagline = QLabel(self.tr.tr("app.tagline"))
        self._tagline.setObjectName("NavGroup")
        layout.addWidget(self._brand)
        layout.addWidget(self._tagline)

        rbac = self.context.rbac()
        for group, specs in self.registry.groups(lambda p: rbac.can(p)).items():
            label = QLabel(self.tr.tr(f"nav.{group}"))
            label.setObjectName("NavGroup")
            layout.addWidget(label)
            self._nav_group_labels[group] = label
            for spec in specs:
                button = self._nav_button(spec)
                layout.addWidget(button)
                self._nav_buttons[spec.id] = button
                self._nav_specs[spec.id] = spec
        layout.addStretch(1)
        layout.addWidget(self._language_toggle())

        rail.setWidget(inner)
        return rail

    def _language_toggle(self):
        """A button that switches English/Urdu and mirrors the layout."""
        from PySide6.QtWidgets import QPushButton

        button = QPushButton(self._language_label())
        button.setObjectName("NavButton")
        button.setToolTip("English / \u0627\u0631\u062f\u0648")
        button.clicked.connect(self.toggle_language)
        self._language_button = button
        return button

    def _language_label(self) -> str:
        # Offer the *other* language, so the button reads as an action.
        return "\u0627\u0631\u062f\u0648" if self.tr.language == "en" else "English"

    # ------------------------------------------------------------------
    def toggle_language(self) -> str:
        """Switch the interface language at runtime, without restarting.

        Qt does not re-read the catalogue on its own, so the window re-applies
        every catalogue-driven string itself. The layout direction is set on
        this window, which propagates to every child that has not pinned its
        own direction - including modules loaded after the switch.
        """
        target = "ur" if self.tr.language == "en" else "en"
        set_language(target)
        apply_layout_direction(self, target)
        self.retranslate()
        self._persist_language(target)
        return target

    def retranslate(self) -> None:
        """Re-apply catalogue strings to the shell chrome."""
        self.setWindowTitle(self.tr.tr("app.name"))
        self._brand.setText(self.tr.tr("app.name"))
        self._tagline.setText(self.tr.tr("app.tagline"))
        for group, label in self._nav_group_labels.items():
            label.setText(self.tr.tr(f"nav.{group}"))
        for module_id, button in self._nav_buttons.items():
            spec = self._nav_specs[module_id]
            button.setText(f"{spec.icon}  {self.tr.tr(f'module.{module_id}')}")
        self._language_button.setText(self._language_label())
        self._update_status()

    def _persist_language(self, language: str) -> None:
        """Remember the choice so the next start-up opens in the same language."""
        try:
            self.context.settings.locale.language = language
            self.context.settings.save_persisted()
        except Exception:
            # A read-only config directory must not break the switch itself.
            _LOG.exception("could not persist the language choice")

    def _nav_button(self, spec):
        from PySide6.QtWidgets import QPushButton

        button = QPushButton(f"{spec.icon}  {self.tr.tr(f'module.{spec.id}')}")
        button.setObjectName("NavButton")
        button.setCheckable(True)
        button.setToolTip(spec.description)
        if spec.keyboard:
            button.setToolTip(f"{spec.description}\n({spec.keyboard})")
        button.clicked.connect(lambda _checked=False, sid=spec.id: self.open(sid))
        return button

    def _build_status_bar(self) -> QWidget:
        from PySide6.QtWidgets import QFrame

        bar = QWidget()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(30)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(4)
        for key in ("user", "module", "modules", "autosave", "backup", "network"):
            label = QLabel("")
            self._status_widgets[key] = label
            layout.addWidget(label)
            if key != "network":
                separator = QFrame()
                separator.setFrameShape(QFrame.VLine)
                layout.addWidget(separator)
        layout.addStretch(1)
        return bar

    def _install_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.lock)
        QShortcut(QKeySequence("F5"), self, activated=self._refresh_current)
        rbac = self.context.rbac()
        for spec in self.registry.visible(lambda p: rbac.can(p)):
            if spec.keyboard:
                QShortcut(QKeySequence(spec.keyboard), self,
                          activated=lambda sid=spec.id: self.open(sid))

    # ------------------------------------------------------------------
    def open(self, module_id: str) -> None:
        """Load (or reuse) a module and show it."""
        for identifier, button in self._nav_buttons.items():
            button.setChecked(identifier == module_id)
        try:
            widget = self.host.activate(module_id)
        except ModuleLoadError as exc:
            _LOG.error("could not open %s: %s", module_id, exc)
            widget = ModuleErrorCard(module_id, exc.message)
        index = self.stack.indexOf(widget)
        if index < 0:
            index = self.stack.addWidget(widget)
        self.stack.setCurrentIndex(index)
        self._update_status()

    def _refresh_current(self) -> None:
        widget = self.stack.currentWidget()
        if hasattr(widget, "refresh"):
            widget.refresh()
        elif hasattr(widget, "reload"):
            widget.reload()

    # ------------------------------------------------------------------
    def _start_heartbeats(self) -> None:
        # Observe real input so the idle clock measures the user, not the timer.
        from PySide6.QtWidgets import QApplication

        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)
            self._watching_app = application

        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(15_000)
        self._heartbeat.timeout.connect(self._tick)
        self._heartbeat.start()

        self._idle_check = QTimer(self)
        self._idle_check.setInterval(30_000)
        self._idle_check.timeout.connect(self._check_idle)
        self._idle_check.start()

        # First paint, then preload - keeps cold start fast.
        QTimer.singleShot(50, self._after_first_paint)

    def _after_first_paint(self) -> None:
        """Preload the dashboard and open the home section.

        Runs from a timer, so an exception here would surface inside the Qt
        event loop with nothing to catch it - the window would be left blank
        and silent. Anything that goes wrong is logged and reported instead.
        """
        try:
            rbac = self.context.rbac()
            timings = self.host.preload(lambda p: rbac.can(p))
            if timings:
                _LOG.info("preloaded modules: %s", timings)
            home = self._home_module()
            if home:
                self.open(home)
        except Exception as exc:
            _LOG.exception("first paint failed")
            self.status_widgets_note = str(exc)

    def _home_module(self) -> str:
        rbac = self.context.rbac()
        for candidate in ("dashboard", "patients", "appointments"):
            spec = self.registry.get(candidate) if self.registry.has(candidate) else None
            if spec and rbac.can(spec.permission):
                return candidate
        visible = self.registry.visible(lambda p: rbac.can(p))
        return visible[0].id if visible else ""

    #: Input events that prove somebody is actually at the keyboard.
    _ACTIVITY_EVENTS = frozenset({
        QEvent.KeyPress, QEvent.KeyRelease,
        QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
        QEvent.MouseButtonDblClick, QEvent.Wheel, QEvent.TouchBegin,
    })

    def eventFilter(self, watched, event) -> bool:
        """Note the time of the last real user interaction.

        Never swallows the event - returning False keeps normal dispatch.
        """
        try:
            if event.type() in self._ACTIVITY_EVENTS:
                self._last_input_at = time.monotonic()
        except Exception:
            _LOG.debug("activity filter failed", exc_info=True)
        return False

    def _user_was_active(self) -> bool:
        """True when the user interacted since the previous heartbeat."""
        active = self._last_input_at > self._last_heartbeat_at
        self._last_heartbeat_at = time.monotonic()
        return active

    def _tick(self) -> None:
        # touch=False unless the user really did something, otherwise this
        # timer resets the idle clock itself and the session never locks.
        self.context.sessions.heartbeat(touch=self._user_was_active())
        self._update_status()

    def _check_idle(self) -> None:
        session = self.context.sessions.session
        if session and session.is_expired() and not session.locked:
            self.lock()

    def _update_status(self) -> None:
        session = self.context.sessions.session
        widgets = self._status_widgets
        widgets["user"].setText(
            self.tr.tr("status.signed_in",
                       user=session.user.display_name if session else "-"))
        current = self.host.current
        widgets["module"].setText(self.tr.tr("status.module", module=current or "-"))
        widgets["modules"].setText(f"resident: {len(self.host._loaded)}")
        if self.autosave is not None:
            widgets["autosave"].setText(
                self.tr.tr("status.autosave", seconds=self.autosave.interval_sec))
        if self.backups is not None:
            latest = self.backups.latest()
            widgets["backup"].setText(
                self.tr.tr("status.backup",
                           when=latest.created_at[11:16] if latest else "never"))
        server = getattr(self.context, "server", None)
        client = getattr(self.context, "client", None)
        if server is not None and server.running:
            widgets["network"].setText(self.tr.tr("status.server"))
        elif client is not None and client.state == "connected":
            widgets["network"].setText(self.tr.tr("status.online"))
        else:
            widgets["network"].setText(self.tr.tr("status.offline"))

    # ------------------------------------------------------------------
    def lock(self) -> None:
        from shifa.ui.login import UnlockDialog

        session = self.context.sessions.session
        if session is None:
            return
        self.context.sessions.lock("manual")
        self.autosave.stop() if self.autosave else None
        dialog = UnlockDialog(self.context, session.user.display_name, self)
        while not dialog.exec():
            pass
        if self.autosave:
            self.autosave.start()
        self._update_status()

    def sign_out(self) -> None:
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        try:
            watched = getattr(self, "_watching_app", None)
            if watched is not None:
                watched.removeEventFilter(self)
            if self.autosave:
                flushed = self.autosave.stop()
                _LOG.info("autosave flushed %d record(s) on exit", flushed)
            self.host.unload_all(force=True)
            self.context.sessions.logout("window closed")
        except Exception:
            _LOG.exception("error during shutdown")
        event.accept()

    # ------------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        return {"uptime_sec": round(time.monotonic() - self.started_at, 1),
                "modules": self.host.describe(),
                "current": self.host.current,
                "session": (self.context.sessions.session.as_dict()
                            if self.context.sessions.session else None)}
