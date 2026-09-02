"""Qt application launcher: splash, theme, first-run setup, shell."""

from __future__ import annotations

import sys
import time

from shifa.constants import APP_DISPLAY_NAME, ORG_DOMAIN, ORG_NAME, SPLASH_MIN_VISIBLE_MS
from shifa.core.logging_setup import get_logger
from shifa.ui.i18n import apply_layout_direction, get_translator

__all__ = ["launch"]

_LOG = get_logger("ui.app")


def _make_splash(theme_name: str):
    """A lightweight splash shown while the database opens."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from shifa.constants import CLINIC_OWNER
    from shifa.version import version_string

    splash = QWidget(None, Qt.SplashScreen | Qt.FramelessWindowHint)
    splash.setAttribute(Qt.WA_TranslucentBackground, False)
    splash.setFixedSize(460, 220)
    pixmap = QPixmap(splash.size())
    pixmap.fill(QColor("#0f766e" if theme_name != "dark" else "#11151b"))
    splash.setStyleSheet("background: #0f766e;")
    layout = QVBoxLayout(splash)
    layout.setContentsMargins(28, 24, 28, 20)
    title = QLabel(APP_DISPLAY_NAME)
    title.setObjectName("SplashTitle")
    title.setStyleSheet("color: white; font-size: 22pt; font-weight: 700;")
    subtitle = QLabel(f"{ORG_NAME} \u00b7 {CLINIC_OWNER}")
    subtitle.setStyleSheet("color: #d9f2ef; font-size: 11pt;")
    version = QLabel(f"Version {version_string()}")
    version.setStyleSheet("color: #d9f2ef; font-size: 9pt;")
    message = QLabel("Starting\u2026")
    message.setStyleSheet("color: #d9f2ef; font-size: 9pt;")
    for widget in (title, subtitle, version, message):
        layout.addWidget(widget)
    layout.addStretch(1)
    splash.message_label = message  # type: ignore[attr-defined]
    splash.showMessage = lambda text, *a, **k: message.setText(text)  # type: ignore[attr-defined]
    del pixmap, QPainter, QFont
    return splash


def launch(argv: list[str] | None = None, *, safe_mode: bool = False,
           data_root=None) -> int:
    """Start the desktop application. Returns the process exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    started = time.perf_counter()

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from shifa.bootstrap import Bootstrap
    from shifa.ui.theme import apply_theme, resolve_theme_name

    QApplication.setApplicationName(APP_DISPLAY_NAME)
    QApplication.setOrganizationName(ORG_NAME)
    QApplication.setOrganizationDomain(ORG_DOMAIN)
    QApplication.setAttribute(Qt.AA_DontShowIconsInMenus, False)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication.instance() or QApplication([APP_DISPLAY_NAME, *argv])
    translator = get_translator()
    theme_name = resolve_theme_name("auto",
                                    system_dark=_system_dark_hint())
    apply_theme(app, theme_name)

    splash = None
    if "--no-splash" not in argv:
        try:
            splash = _make_splash(theme_name)
            splash.show()
            app.processEvents()
        except Exception:
            _LOG.debug("splash unavailable", exc_info=True)
            splash = None

    try:
        result = Bootstrap(data_root=data_root, safe_mode=safe_mode, splash=splash,
                           offline="--offline" in argv).run()
    except Exception as exc:
        _LOG.critical("start-up failed", exc_info=exc)
        if splash is not None:
            splash.close()
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("Shifa Clinic Suite")
        box.setText("The application could not start.")
        box.setInformativeText(str(exc))
        box.setDetailedText("See logs/shifa.log for the full traceback.")
        box.exec()
        return 1

    settings = result.settings
    translator.set_language(settings.resolved_language())
    apply_theme(app, settings.resolved_theme(),
                font_size=11, scale=settings.locale.font_scale)
    # Mirror the whole interface for Urdu, and re-mirror on every switch.
    apply_layout_direction(app, translator.language)

    def _on_language_changed(language: str) -> None:
        apply_layout_direction(app, language)
        apply_theme(app, "dark" if language == "ur" and settings.locale.theme == "auto"
                    else settings.resolved_theme())

    translator.on_change(_on_language_changed)

    if result.first_run:
        if not _first_run(app, result):
            if splash is not None:
                splash.close()
            return 0

    from shifa.ui.login import LoginDialog
    from shifa.ui.shell import ShellWindow

    session = LoginDialog.ask(result.context)
    if session is None:
        if splash is not None:
            splash.close()
        _LOG.info("sign-in cancelled")
        return 0

    window = ShellWindow(result.context, autosave=result.autosave,
                         backups=result.backups)
    window.show()

    elapsed_ms = (time.perf_counter() - started) * 1000
    remaining = max(0, SPLASH_MIN_VISIBLE_MS - elapsed_ms)
    if splash is not None:
        QTimer.singleShot(int(remaining), splash.close)
    _LOG.info("window shown after %.0f ms", elapsed_ms)

    if result.recovered:
        QTimer.singleShot(600, lambda: _offer_recovery(window, result))

    exit_code = app.exec()
    _shutdown(result)
    return exit_code


def _system_dark_hint() -> bool:
    try:
        from shifa.environment import cached_env

        return bool(cached_env().suggests_dark_theme)
    except Exception:
        return False


def _first_run(app, result) -> bool:
    """Owner account setup on a brand-new installation."""
    from PySide6.QtWidgets import QDialog, QFormLayout, QLabel, QLineEdit, QPushButton

    from shifa.core.exceptions import ShifaError
    from shifa.services.users import bootstrap_installation

    dialog = QDialog()
    dialog.setWindowTitle("Welcome to Shifa Clinic Suite")
    dialog.setMinimumWidth(460)
    layout = QFormLayout(dialog)
    intro = QLabel(
        "This is a new installation. Create the owner account - it has full "
        "control and cannot be deleted.")
    intro.setWordWrap(True)
    layout.addRow(intro)
    username = QLineEdit("dr.noor")
    name = QLineEdit("Dr. Noor Faraz Afridi")
    clinic = QLineEdit("Shifa Clinic")
    password = QLineEdit()
    password.setEchoMode(QLineEdit.Password)
    confirm = QLineEdit()
    confirm.setEchoMode(QLineEdit.Password)
    status = QLabel("")
    status.setProperty("role", "danger")
    for label, widget in (("Owner username", username), ("Owner name", name),
                          ("Clinic name", clinic), ("Password", password),
                          ("Confirm password", confirm)):
        layout.addRow(label, widget)
    layout.addRow(status)
    button = QPushButton("Create owner account")
    button.setProperty("role", "primary")
    layout.addRow(button)

    outcome = {"ok": False}

    def submit() -> None:
        if password.text() != confirm.text():
            status.setText("The two passwords do not match.")
            return
        try:
            bootstrap_installation(
                result.context, owner_password=password.text(),
                owner_username=username.text(), owner_name=name.text(),
                clinic_name=clinic.text(),
                demo_data="--demo" in sys.argv)
        except ShifaError as exc:
            status.setText(exc.user_message)
            return
        outcome["ok"] = True
        dialog.accept()

    button.clicked.connect(submit)
    password.setFocus()
    dialog.exec()
    return bool(outcome["ok"])


def _module_for_entity(registry, entity: str) -> str:
    """Map a journal entity (a *service* name) onto the module that owns it.

    The journal stores the service name a record was written under, which is
    not the module id for most sections - invoices/billing, products/pharmacy,
    encounters/clinical, expenses/accounts. Comparing it against the registry
    directly sends those users to the dashboard instead of their own screen.
    """
    if registry.has(entity):
        return entity
    from shifa.core.lazy import import_module_class

    for spec in registry.all():
        try:
            cls = import_module_class(spec)
        except Exception:
            continue
        if getattr(cls, "service_name", "") == entity:
            return spec.id
    return "dashboard"


def _restore_into(window, module_id: str, payload: dict) -> bool:
    """Load a recovered draft into the module's form. Returns True on success."""
    if not payload:
        return False
    try:
        instance = window.host.load(module_id).instance
    except Exception:
        _LOG.exception("could not load %s for recovery", module_id)
        return False
    form = getattr(instance, "form", None)
    if form is None:
        return False
    try:
        form.set_values(payload)
    except Exception:
        _LOG.exception("could not populate %s from the recovered draft", module_id)
        return False
    # Resume journaling so a crash during the recovery itself loses nothing.
    if hasattr(instance, "mark_dirty"):
        instance.mark_dirty()
    return True


def _offer_recovery(window, result) -> None:
    """Ask the user what to do with records left by an unclean shutdown."""
    from PySide6.QtWidgets import QMessageBox

    records = list(result.recovered)
    if not records:
        return

    box = QMessageBox(window)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle("Unsaved work found")
    box.setText(
        f"The application did not close cleanly last time. {len(records)} "
        f"record(s) were autosaved and can be restored.")
    box.setInformativeText(
        "Choose Yes to reopen the first one, or No to discard them all.")
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    if box.exec() != QMessageBox.Yes:
        for record in records:
            result.autosave.discard(record)
        return

    record = records[0]
    module_id = _module_for_entity(window.host.registry, record.entity)
    window.open(module_id)
    # Opening the module is not recovery: the draft has to be put back into the
    # form, and the journal entry retired so it is not offered again forever.
    if _restore_into(window, module_id, record.payload):
        result.autosave.restore(record)
        _LOG.info("recovered %s/%s into %s", record.entity, record.entity_id, module_id)
    else:
        _LOG.warning("could not reopen %s/%s; leaving it pending",
                     record.entity, record.entity_id)
    if len(records) > 1:
        _LOG.info("%d further unsaved record(s) remain pending", len(records) - 1)


def _shutdown(result) -> None:
    try:
        if result.scheduler is not None:
            result.scheduler.stop()
        server = getattr(result.context, "server", None)
        if server is not None:
            server.stop()
        client = getattr(result.context, "client", None)
        if client is not None:
            client.disconnect()
        result.context.shutdown()
        if result.crash_guard is not None:
            from shifa.core.crashguard import clear_crash_marker

            clear_crash_marker(result.crash_guard)
    except Exception:
        _LOG.exception("error during shutdown")
    finally:
        from shifa.core.logging_setup import shutdown_logging

        _LOG.info("goodbye")
        shutdown_logging()
