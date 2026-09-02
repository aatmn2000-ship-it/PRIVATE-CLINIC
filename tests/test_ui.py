"""UI: i18n and RTL, theming, form building, and lazy module loading."""

from __future__ import annotations

import pytest

from shifa.core.lazy import BUILTIN_MODULES, ModuleRegistry
from shifa.ui.i18n import Translator, current_language, get_translator, set_language
from shifa.ui.theme import (
    DARK,
    LIGHT,
    Theme,
    apply_theme,
    build_stylesheet,
    font_stack,
    resolve_theme_name,
    urdu_font_families,
)

pytestmark = pytest.mark.usefixtures("qapp")


# ---------------------------------------------------------------------------
# i18n
# ---------------------------------------------------------------------------


def test_the_catalogue_covers_both_languages():
    coverage = Translator().coverage()
    assert coverage["keys"] >= 80
    assert coverage["ur"]["translated"] >= 80


def test_english_is_the_source_language():
    """English is the source of truth, so it must carry real text for every key.

    "Source of truth" means the English catalogue is complete - not that
    English lookups resolve to the key itself. With an empty ``en`` table
    ``tr()`` falls through to returning the key, and the whole interface
    showed dotted names like "login.button" instead of "Sign in".
    """
    translator = Translator()
    translator.set_language("en")

    assert translator.tr("app.name") == "Shifa Clinic Suite"
    assert translator.tr("login.button") == "Sign in"
    # No key may resolve to its own name in English.
    for key in translator.coverage()["en"]["missing"]:
        assert translator.tr(key) != key, f"{key} has no English text"


def test_every_key_used_in_the_source_has_text_in_both_languages():
    """Scan the real source for lookups and check each key is defined.

    This is the guard that was missing: nothing tied the keys the interface
    actually asks for to the catalogues, so a key could be deleted from - or
    never added to - one language and every test still passed while the user
    stared at the raw key.
    """
    import ast
    from pathlib import Path

    import shifa.ui.i18n as i18n
    from shifa.core.lazy import BUILTIN_MODULES

    root = Path(i18n.__file__).resolve().parent
    # Static tr("literal.key") plus interpolated tr(f"nav.{group}").
    static: set[str] = set()
    dynamic_prefixes: set[str] = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "tr" and node.args):
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                static.add(first.value)
            elif isinstance(first, ast.JoinedStr):
                head = first.values[0]
                if isinstance(head, ast.Constant) and isinstance(head.value, str):
                    dynamic_prefixes.add(head.value)

    assert static, "the scan found no tr() lookups at all - is it looking in the right place?"

    # Every sidebar group is rendered through nav.{group}.
    expected = set(static)
    for prefix in dynamic_prefixes:
        if prefix == "nav.":
            expected |= {f"nav.{spec.group}" for spec in BUILTIN_MODULES}

    for language in ("en", "ur"):
        table = i18n._TRANSLATIONS[language]
        missing = sorted(key for key in expected if key not in table)
        assert not missing, f"missing from the {language} catalogue: {missing}"


def test_both_catalogues_agree_on_placeholders():
    """A key whose format fields differ per language raises or drops text."""
    import re

    import shifa.ui.i18n as i18n

    en, ur = i18n._TRANSLATIONS["en"], i18n._TRANSLATIONS["ur"]
    assert en, "the English catalogue must not be empty"
    assert set(en) == set(ur), "the two catalogues must define the same keys"
    for key in en:
        assert set(re.findall(r"{(\w+)}", en[key])) == \
            set(re.findall(r"{(\w+)}", ur[key])), f"placeholder mismatch on {key}"


def test_urdu_switches_to_right_to_left():
    translator = Translator()
    translator.set_language("ur")
    assert translator.is_rtl is True
    assert translator.tr("app.name") != "app.name"
    translator.set_language("en")
    assert translator.is_rtl is False


def test_the_global_translator_follows_the_language():
    set_language("ur")
    assert current_language() == "ur"
    assert get_translator().is_rtl is True
    set_language("en")
    assert current_language() == "en"


def test_placeholders_are_substituted():
    translator = Translator()
    translator.set_language("ur")
    text = translator.tr("table.rows", start=1, end=25, total=100)
    assert "25" in text and "100" in text


def test_an_unresolvable_lookup_is_recorded_not_raised():
    translator = Translator()
    translator.set_language("ur")
    assert translator.tr("does.not.exist") == "does.not.exist"
    assert "does.not.exist" in translator.coverage()["unresolved_lookups"]


def test_urdu_font_stack_prefers_nastaliq():
    families = urdu_font_families()
    assert families
    assert any("Nastaliq" in family or "Nastaleeq" in family for family in families)
    # A generic fallback must always be present.
    assert families[-1]


def test_urdu_has_no_gaps():
    coverage = Translator().coverage()
    assert coverage["ur"]["missing"] == []
    assert coverage["ur"]["missing_count"] == 0


# ---------------------------------------------------------------------------
# theme
# ---------------------------------------------------------------------------


def test_light_and_dark_are_distinct():
    assert isinstance(LIGHT, Theme) and isinstance(DARK, Theme)
    assert LIGHT.is_dark is False and DARK.is_dark is True
    assert LIGHT.window != DARK.window
    assert LIGHT.text != DARK.text


def test_the_accent_is_teal_and_red_is_reserved_for_alerts():
    assert LIGHT.accent.lower() == "#0f766e"
    assert DARK.accent.lower() == "#14b8a6"
    assert LIGHT.danger.lower().startswith("#")


def test_stylesheet_mentions_the_palette():
    sheet = build_stylesheet(LIGHT, font_size=11, scale=1.0)
    assert "QWidget" in sheet
    assert LIGHT.accent in sheet


def test_scale_and_font_size_change_the_sheet():
    small = build_stylesheet(LIGHT, font_size=9, scale=1.0)
    large = build_stylesheet(LIGHT, font_size=16, scale=1.5)
    assert small != large


def test_resolve_theme_name_handles_auto_and_explicit():
    assert resolve_theme_name("dark") == "dark"
    assert resolve_theme_name("light") == "light"
    assert resolve_theme_name("auto", system_dark=True) == "dark"
    assert resolve_theme_name("auto", system_dark=False) == "light"
    assert resolve_theme_name("nonsense") in ("light", "dark")


def test_apply_theme_sets_the_application_stylesheet(qapp):
    applied = apply_theme(qapp, "light", font_size=11, scale=1.0)
    assert applied.name == "light"
    assert qapp.styleSheet()
    apply_theme(qapp, "dark", font_size=12, scale=1.1)
    assert DARK.window.lower() in qapp.styleSheet().lower()


def test_font_stack_always_ends_in_a_generic_family():
    stack = font_stack()
    assert len(stack) >= 2
    # The stack must end in a widely available face so text still renders on a
    # machine with none of the preferred fonts installed.
    assert stack[-1].lower().replace('"', "") in {
        "arial", "helvetica", "segoe ui", "tahoma", "dejavu sans", "liberation sans",
        "sans-serif", "sans", "serif", "monospace"}


# ---------------------------------------------------------------------------
# forms
# ---------------------------------------------------------------------------


def test_form_builder_renders_one_editor_per_field(qapp):
    from shifa.core.validation import Field
    from shifa.ui.widgets.forms import FormBuilder

    form = FormBuilder([
        Field("first_name", "First name", "name", required=True),
        Field("gender", "Gender", "choice", choices=("male", "female")),
        Field("dob", "Date of birth", "dob"),
        Field("fee", "Fee", "money"),
        Field("notes", "Notes", "multiline"),
        Field("active", "Active", "bool"),
    ])
    assert len(form.editors) == 6
    assert form.layout() is not None        # FormBuilder is itself the widget


def test_form_round_trips_values(qapp):
    from shifa.core.validation import Field
    from shifa.ui.widgets.forms import FormBuilder

    form = FormBuilder([
        Field("first_name", "First name", "name", required=True),
        Field("fee", "Fee", "money"),
        Field("active", "Active", "bool"),
    ])
    form.set_values({"first_name": "Ahmed", "fee": 150000, "active": True})
    values = form.values()
    assert values["first_name"] == "Ahmed"
    assert values["fee"] == 1500.0        # paisa in, rupees out for display
    assert values["active"] is True


def test_form_shows_per_field_errors(qapp):
    from shifa.core.validation import Field
    from shifa.ui.widgets.forms import FormBuilder

    form = FormBuilder([Field("first_name", "First name", "name", required=True)])
    form.show_errors({"first_name": "This field is required"})
    assert form.editors["first_name"].error_label.text() == "This field is required"
    form.clear_errors()
    assert form.editors["first_name"].error_label.text() == ""


def test_form_clear_resets_every_editor(qapp):
    from shifa.core.validation import Field
    from shifa.ui.widgets.forms import FormBuilder

    form = FormBuilder([Field("first_name", "First name", "name"),
                        Field("notes", "Notes", "multiline")])
    form.set_values({"first_name": "Ahmed", "notes": "hello"})
    form.clear()
    assert form.values()["first_name"] == ""
    form.set_enabled(False)
    form.set_enabled(True)
    form.focus_first()


# ---------------------------------------------------------------------------
# module catalogue and lazy loading
# ---------------------------------------------------------------------------


def test_every_builtin_module_resolves_to_an_importable_class():
    from shifa.core.lazy import import_module_class

    registry = ModuleRegistry(BUILTIN_MODULES)
    for spec in registry.all():
        cls = import_module_class(spec)
        assert cls is not None
        instance = cls.__new__(cls)
        assert hasattr(instance, "build") or hasattr(cls, "build")


def test_module_catalogue_is_complete_and_ordered():
    ids = [spec.id for spec in BUILTIN_MODULES]
    assert ids[0] == "dashboard"
    assert len(ids) == 13
    for required in ("patients", "appointments", "billing", "pharmacy", "lab",
                     "accounts", "staff", "reports", "audit", "backup", "settings"):
        assert required in ids


def test_only_the_dashboard_is_preloaded():
    """Preloading everything would defeat the point of lazy loading."""
    assert [spec.id for spec in BUILTIN_MODULES if spec.preload] == ["dashboard"]


def test_keyboard_shortcuts_are_unique():
    keys = [spec.keyboard for spec in BUILTIN_MODULES if spec.keyboard]
    assert len(keys) == len(set(keys))


def test_entry_points_follow_one_convention():
    for spec in BUILTIN_MODULES:
        module_path, _, class_name = spec.entry.partition(":")
        assert module_path.startswith("shifa.ui.modules.")
        assert class_name.endswith("Module")


def test_a_record_module_instantiates_against_a_real_context(qapp, clinic):
    """The generic table + form screen must build with live services."""
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    spec = ModuleRegistry(BUILTIN_MODULES).get("patients")
    module = PatientsModule(clinic.context, spec)
    widget = module.widget
    assert widget is not None
    assert module.table.columnCount() == len(module.columns)

    module.reload()
    module.new_record()
    module.form.set_values({"first_name": "Ahmed", "gender": "male"})
    module.save()
    assert module.current_id is not None
    assert module.table.rowCount() >= 1

    module.activate()
    module.deactivate()
    module.shutdown()


def test_the_idle_lock_actually_fires_when_nobody_is_at_the_keyboard(
        qapp, clinic, tmp_path):
    """An unattended workstation must lock.

    ShellWindow._tick() called sessions.heartbeat() unconditionally on a 15s
    timer, and heartbeat() calls touch(), which resets last_activity. The idle
    clock was therefore reset by the timer itself: verified before the fix that
    with idle_timeout_sec=2 and the heartbeat firing every 0.7s, idle_seconds()
    stayed at 0.000 and the session never expired, no matter how long the user
    was away. Without the heartbeat the same session expired correctly.
    """
    import time

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.shell import ShellWindow

    clinic.sessions.idle_timeout_sec = 2
    clinic.sessions.session.idle_timeout_sec = 2
    window = ShellWindow(clinic.context,
                         autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5))
    try:
        assert clinic.sessions.session.locked is False
        # The heartbeat timer keeps firing while the user is away.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not clinic.sessions.session.locked:
            time.sleep(0.3)
            window._tick()
        assert clinic.sessions.session.locked is True, (
            "the session must lock on its own when nobody is at the keyboard")
    finally:
        window.host.unload_all(force=True)
        window.close()


def test_genuine_input_keeps_the_session_alive(qapp, clinic, tmp_path):
    """Real keystrokes must reset the idle clock, so work is never interrupted."""
    import time

    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.shell import ShellWindow

    clinic.sessions.idle_timeout_sec = 2
    clinic.sessions.session.idle_timeout_sec = 2
    window = ShellWindow(clinic.context,
                         autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5))
    try:
        for _ in range(5):
            time.sleep(0.3)
            qapp.sendEvent(window, QKeyEvent(QEvent.KeyPress, 65, Qt.NoModifier, "a"))
            window._tick()
        assert clinic.sessions.session.locked is False
        assert clinic.sessions.session.idle_seconds() < 2
    finally:
        window.host.unload_all(force=True)
        window.close()


def test_the_activity_filter_never_swallows_events(qapp, clinic, tmp_path):
    """An event filter that returned True would break the whole interface."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.shell import ShellWindow

    window = ShellWindow(clinic.context,
                         autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5))
    try:
        key = QKeyEvent(QEvent.KeyPress, 65, Qt.NoModifier, "a")
        paint = QEvent(QEvent.Paint)
        assert window.eventFilter(window, key) is False
        assert window.eventFilter(window, paint) is False
    finally:
        window.host.unload_all(force=True)
        window.close()


def test_heartbeat_can_check_liveness_without_resetting_idle(clinic):
    """The manager must be able to refresh state without touching the clock."""
    import time

    clinic.sessions.idle_timeout_sec = 60
    session = clinic.sessions.session
    assert clinic.sessions.heartbeat(touch=False) is True
    before = session.idle_seconds()
    time.sleep(0.2)
    clinic.sessions.heartbeat(touch=False)
    assert session.idle_seconds() > before, "touch=False must not reset the idle clock"

    clinic.sessions.heartbeat(touch=True)
    assert session.idle_seconds() < 0.1, "touch=True must reset it"


@pytest.fixture
def fresh_install(tmp_root):
    """A wired-up clinic with NO owner account - a true first-run state.

    The conftest Clinic helper calls bootstrap_installation() itself, so
    anonymous_clinic already has an owner. bootstrap_installation() is
    idempotent and skips password validation when an owner exists, so testing
    first-run against that fixture exercises nothing.
    """
    from shifa.config import load_settings
    from shifa.core.database import Database
    from shifa.core.migrations import migrate
    from shifa.security.audit import AuditTrail
    from shifa.security.keyvault import KeyVault
    from shifa.security.session import SessionManager
    from shifa.services.app_context import AppContext

    settings = load_settings(tmp_root)
    vault = KeyVault(settings.paths.vault)
    vault.open()
    db = Database(settings.paths.database)
    migrate(db.connection)
    audit = AuditTrail(db)
    sessions = SessionManager(db, audit)
    context = AppContext(db, settings, vault, sessions=sessions)
    context.audit = audit
    context.service_context.audit = audit
    yield type("Fresh", (), {"db": db, "sessions": sessions, "context": context,
                             "settings": settings})()
    db.close()


def test_first_run_creates_the_owner_account(qapp, fresh_install, monkeypatch):
    """The very first screen of a new installation must actually work.

    Nothing covered _first_run(), and it is the only way an owner account ever
    comes into existence. QDialog.exec() is stubbed to type into the real
    fields and click the real button, so submit() runs for real.
    """
    from PySide6.QtWidgets import QDialog, QLineEdit, QPushButton

    from shifa.ui.app import _first_run

    seen: dict[str, str] = {}

    def fake_exec(self):
        fields = self.findChildren(QLineEdit)
        seen["username"] = fields[0].text()
        seen["name"] = fields[1].text()
        seen["clinic"] = fields[2].text()
        fields[3].setText("Sh1fa-Cl1nic!Owner")
        fields[4].setText("Sh1fa-Cl1nic!Owner")
        self.findChildren(QPushButton)[0].click()
        return 1

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    result = type("R", (), {"context": fresh_install.context})()

    assert _first_run(qapp, result) is True

    # The prefilled identity is the clinic owner.
    assert seen["username"] == "dr.noor"
    assert seen["name"] == "Dr. Noor Faraz Afridi"

    row = fresh_install.db.query(
        "SELECT username, display_name FROM users ORDER BY id LIMIT 1")[0]
    assert row["username"] == "dr.noor"
    assert row["display_name"] == "Dr. Noor Faraz Afridi"

    session = fresh_install.sessions.login("dr.noor", "Sh1fa-Cl1nic!Owner")
    assert session.user.username == "dr.noor"


def test_first_run_refuses_mismatched_passwords(qapp, fresh_install, monkeypatch):
    from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QPushButton

    from shifa.ui.app import _first_run

    status_text: dict[str, str] = {}

    def fake_exec(self):
        fields = self.findChildren(QLineEdit)
        fields[3].setText("Sh1fa-Cl1nic!Owner")
        fields[4].setText("a-completely-different-password")
        self.findChildren(QPushButton)[0].click()
        status_text["last"] = self.findChildren(QLabel)[-1].text()
        return 0

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    result = type("R", (), {"context": fresh_install.context})()

    assert _first_run(qapp, result) is False
    assert "do not match" in status_text["last"]
    assert fresh_install.db.query("SELECT COUNT(*) AS n FROM users")[0]["n"] == 0


def test_first_run_reports_why_a_weak_password_was_refused(
        qapp, fresh_install, monkeypatch):
    """The message must say what is wrong - this dialog has no field to point at."""
    from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QPushButton

    from shifa.ui.app import _first_run

    status_text: dict[str, str] = {}

    def fake_exec(self):
        fields = self.findChildren(QLineEdit)
        fields[3].setText("123")
        fields[4].setText("123")
        self.findChildren(QPushButton)[0].click()
        status_text["last"] = self.findChildren(QLabel)[-1].text()
        return 0

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    result = type("R", (), {"context": fresh_install.context})()

    assert _first_run(qapp, result) is False
    message = status_text["last"]
    assert message, "the user must be told something"
    assert "password" in message.lower(), message
    assert "correct the highlighted" not in message.lower(), (
        "a generic form message is useless on a dialog with no highlighted fields")
    assert fresh_install.db.query("SELECT COUNT(*) AS n FROM users")[0]["n"] == 0


def test_the_whole_application_launches_to_a_usable_window(qapp, tmp_path, monkeypatch):
    """Boot the real launcher: first run, sign-in, shell, dashboard.

    ui/app.py had no coverage at all, so every stage of start-up was only ever
    exercised in isolation. This drives launch() itself, stubbing the three
    things that block offscreen: the first-run dialog, the login dialog, and
    the event loop. Everything else - bootstrap, migrations, vault, roles,
    owner creation, session, shell, lazy module load - runs for real.
    """
    from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton

    from shifa.ui import login as login_module
    from shifa.ui.app import launch
    from shifa.ui.shell import ShellWindow

    def first_run_exec(self):
        fields = self.findChildren(QLineEdit)
        assert fields[0].text() == "dr.noor"
        fields[3].setText("Sh1fa-Cl1nic!Owner")
        fields[4].setText("Sh1fa-Cl1nic!Owner")
        self.findChildren(QPushButton)[0].click()
        return 1

    monkeypatch.setattr(QDialog, "exec", first_run_exec)
    monkeypatch.setattr(
        login_module.LoginDialog, "ask",
        staticmethod(lambda context, parent=None:
                     context.sessions.login("dr.noor", "Sh1fa-Cl1nic!Owner")))

    live: dict = {}
    real_exec = QApplication.exec

    # Earlier tests leave closed ShellWindows in the top-level list, so the
    # window belonging to *this* launch has to be identified by difference -
    # picking "the last ShellWindow" silently inspects a stale one.
    pre_existing = {
        id(w) for w in qapp.topLevelWidgets() if isinstance(w, ShellWindow)
    }

    def quitting_exec(*_a, **_k):
        def inspect_and_quit():
            # Capture state while the loop is running; after launch() returns,
            # _shutdown() has already torn the window down.
            for widget in qapp.topLevelWidgets():
                if not isinstance(widget, ShellWindow):
                    continue
                if id(widget) in pre_existing:
                    continue
                live["visible"] = widget.isVisible()
                live["title"] = widget.windowTitle()
                live["nav"] = len(widget._nav_buttons)
                live["current"] = widget.host.current
                live["loaded"] = list(widget.host._loaded)
                live["user"] = widget._status_widgets["user"].text()
                live["autosave"] = widget._status_widgets["autosave"].text()
                live["direction"] = widget.layoutDirection()
            qapp.quit()

        from PySide6.QtCore import QTimer

        QTimer.singleShot(1500, inspect_and_quit)
        return real_exec(*_a, **_k)

    monkeypatch.setattr(QApplication, "exec", staticmethod(quitting_exec))

    code = launch(["--no-splash"], data_root=tmp_path)

    assert code == 0
    assert live, "launch() never produced a ShellWindow"
    assert live.get("visible") is True
    assert live["nav"] == 13, "every module must be reachable from the rail"
    # The home section opened, and lazily - only it is resident.
    assert live["current"] == "dashboard"
    assert live["loaded"] == ["dashboard"]
    assert "Dr. Noor Faraz Afridi" in live["user"]
    assert "Auto-save" in live["autosave"]


def test_the_entity_to_module_map_reaches_the_right_screen():
    """The journal stores a *service* name, which is not the module id.

    _offer_recovery compared record.entity against the module registry
    directly, so invoices, products, encounters and expenses all fell through
    to the dashboard - the user was sent to the wrong screen for 4 of the 8
    record modules, and staff (service_name "") for a fifth.
    """
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.app import _module_for_entity

    registry = ModuleRegistry()
    assert _module_for_entity(registry, "patients") == "patients"
    assert _module_for_entity(registry, "invoices") == "billing"
    assert _module_for_entity(registry, "products") == "pharmacy"
    assert _module_for_entity(registry, "encounters") == "clinical"
    assert _module_for_entity(registry, "expenses") == "accounts"
    assert _module_for_entity(registry, "appointments") == "appointments"
    # An unknown entity must still land somewhere sane.
    assert _module_for_entity(registry, "no_such_service") == "dashboard"


def test_choosing_to_recover_puts_the_draft_back_in_the_form(
        qapp, clinic, tmp_path, monkeypatch):
    """"Reopen the first one" must actually reopen the data.

    The recovery dialog offered to restore the record but only called
    window.open(); autosave.restore() had no caller anywhere in the codebase.
    So the module opened empty, the draft was silently dropped, and because the
    entry was never retired the same prompt came back on every start-up.
    """
    from PySide6.QtWidgets import QMessageBox

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.app import _offer_recovery
    from shifa.ui.shell import ShellWindow

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=5, db=clinic.db)
    clinic.context.autosave = manager
    manager.mark_dirty("products", "new", {"name": "Paracetamol 500mg", "sku": "PARA500"})
    manager.flush()
    records = manager.pending_recovery()
    assert len(records) == 1

    # QMessageBox.exec() blocks forever offscreen.
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Yes)
    window = ShellWindow(clinic.context, autosave=manager)
    result = type("R", (), {"recovered": records, "autosave": manager})()
    try:
        _offer_recovery(window, result)

        assert window.host.current == "pharmacy", (
            "a products draft belongs on the pharmacy screen, not the dashboard")
        instance = window.host.load("pharmacy").instance
        assert instance.form.editors["name"].widget.text() == "Paracetamol 500mg"
        assert instance._dirty is True, "editing after recovery must be journaled again"
        assert manager.pending_recovery() == [], (
            "the recovered entry must be retired, not offered again next start-up")
    finally:
        manager.stop()
        window.host.unload_all(force=True)
        window.close()


def test_declining_recovery_discards_the_drafts(qapp, clinic, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.app import _offer_recovery
    from shifa.ui.shell import ShellWindow

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=5, db=clinic.db)
    clinic.context.autosave = manager
    manager.mark_dirty("patients", "new", {"first_name": "Ayesha"})
    manager.mark_dirty("products", "new", {"name": "Ibuprofen"})
    manager.flush()
    records = manager.pending_recovery()
    assert len(records) == 2

    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.No)
    window = ShellWindow(clinic.context, autosave=manager)
    result = type("R", (), {"recovered": records, "autosave": manager})()
    try:
        _offer_recovery(window, result)
        assert manager.pending_recovery() == []
        assert not list((tmp_path / "autosave").glob("*.json"))
    finally:
        manager.stop()
        window.host.unload_all(force=True)
        window.close()


def _journal_draft(module, manager) -> None:
    """Write the in-progress form to the journal, deterministically.

    These tests are about the entry being *retired* on save or delete, not
    about the periodic timer firing - that is covered by
    test_typing_into_a_form_starts_the_periodic_autosave. Waiting on the wall
    clock here made them flaky under load, because the entry then sometimes had
    not been written yet.
    """
    module._autosave_now()          # exactly what the module's QTimer invokes
    manager.flush()
    assert manager.pending_recovery(), "precondition: the draft must be journaled"


def test_a_successful_save_clears_its_autosave_journal_entry(qapp, clinic, tmp_path):
    """Saving must retire the draft, not leave it behind.

    save() reset _dirty and stopped the timer but never called
    AutoSaveManager.clear() - nothing in the codebase did. The journal entry
    therefore survived a successful save, so the next start-up offered to
    recover a record the user had already saved, and accepting would have
    overwritten the stored row with the older draft.
    """

    from shifa.core.autosave import AutoSaveManager
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1, db=clinic.db)
    previous = getattr(clinic.context, "autosave", None)
    clinic.context.autosave = manager
    manager.start()
    module = PatientsModule(clinic.context, ModuleRegistry(BUILTIN_MODULES).get("patients"))
    try:
        _ = module.widget
        module.form.editors["first_name"].widget.setText("Ayesha")
        gender = module.form.editors["gender"].widget
        gender.setCurrentIndex(gender.findData("female"))

        _journal_draft(module, manager)

        module.save()
        assert module.current_id is not None, "the save must actually succeed"

        assert manager.pending_recovery() == [], (
            "a saved record must not be offered for recovery")
        assert not list((tmp_path / "autosave").glob("*.json"))
        rows = clinic.db.query("SELECT COUNT(*) AS n FROM autosave_journal")[0]["n"]
        assert rows == 0
    finally:
        manager.stop()
        clinic.context.autosave = previous
        module.shutdown()


def test_a_failed_save_keeps_the_autosave_journal_entry(qapp, clinic, tmp_path):
    """A rejected save must not throw the draft away."""

    from shifa.core.autosave import AutoSaveManager
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1, db=clinic.db)
    previous = getattr(clinic.context, "autosave", None)
    clinic.context.autosave = manager
    manager.start()
    module = PatientsModule(clinic.context, ModuleRegistry(BUILTIN_MODULES).get("patients"))
    try:
        _ = module.widget
        # last_name only: first_name is required, so the save is rejected.
        module.form.editors["last_name"].widget.setText("Khan")

        _journal_draft(module, manager)

        module.save()
        assert module.current_id is None, "the save must have been rejected"
        assert manager.pending_recovery(), (
            "a rejected save must keep the draft recoverable")
    finally:
        manager.stop()
        clinic.context.autosave = previous
        module.shutdown()


def test_deleting_a_record_clears_its_autosave_journal_entry(
        qapp, clinic, tmp_path, monkeypatch):
    """Otherwise recovery offers to resurrect a record the user deleted."""

    from PySide6.QtWidgets import QMessageBox

    from shifa.core.autosave import AutoSaveManager
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1, db=clinic.db)
    previous = getattr(clinic.context, "autosave", None)
    clinic.context.autosave = manager
    manager.start()
    module = PatientsModule(clinic.context, ModuleRegistry(BUILTIN_MODULES).get("patients"))
    try:
        _ = module.widget
        module.form.editors["first_name"].widget.setText("Ayesha")
        gender = module.form.editors["gender"].widget
        gender.setCurrentIndex(gender.findData("female"))
        _journal_draft(module, manager)

        module.save()
        assert module.current_id is not None

        # Re-draft and journal against the now-real id, then delete it.
        module.form.editors["last_name"].widget.setText("Khan")
        _journal_draft(module, manager)

        # QMessageBox.question() would block forever offscreen.
        monkeypatch.setattr(QMessageBox, "question",
                            staticmethod(lambda *a, **k: QMessageBox.Yes))
        module.delete()

        assert manager.pending_recovery() == [], (
            "a deleted record must not be offered for recovery")
    finally:
        manager.stop()
        clinic.context.autosave = previous
        module.shutdown()


def test_typing_into_a_form_starts_the_periodic_autosave(qapp, clinic, tmp_path):
    """Editing must be journaled every few seconds, not only on close.

    RecordModule.mark_dirty() was the only thing that started the autosave
    timer, and nothing ever called it: FormBuilder connected no change signal
    at all. Verified before the fix - after typing and waiting two intervals,
    _dirty was still False, no timer existed and pending_count() was 0, so a
    crash mid-record lost everything typed since the last explicit save.
    """
    import time

    from shifa.core.autosave import AutoSaveManager
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    previous = getattr(clinic.context, "autosave", None)
    clinic.context.autosave = manager
    manager.start()
    module = PatientsModule(clinic.context, ModuleRegistry(BUILTIN_MODULES).get("patients"))
    try:
        _ = module.widget
        assert module._dirty is False
        assert module._autosave_timer is None

        # The user types.
        module.form.editors["first_name"].widget.setText("Ayesha")
        assert module._dirty is True, "typing must mark the form dirty"
        assert module._autosave_timer is not None, "typing must start the autosave timer"

        # Wait for the durable evidence, not pending_count(): that counter is
        # bumped by mark_dirty() with no I/O, so it says nothing about whether
        # the timer actually fired and wrote the journal.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not manager.pending_recovery():
            qapp.processEvents()
            time.sleep(0.05)

        recovered = manager.pending_recovery()
        assert recovered, "the timer must write the journal to disk on the interval"
        assert recovered[0].payload.get("first_name") == "Ayesha"
        assert manager.pending_count() == 1
    finally:
        manager.stop()
        clinic.context.autosave = previous
        module.shutdown()


def test_loading_a_record_does_not_count_as_an_edit(qapp, clinic, tmp_path):
    """Populating a form programmatically must not mark it dirty.

    Otherwise every time a user opened a record the autosave journal would fill
    with copies of data that was never touched.
    """
    from shifa.core.autosave import AutoSaveManager
    from shifa.core.lazy import ModuleRegistry
    from shifa.ui.modules.patients import PatientsModule

    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    previous = getattr(clinic.context, "autosave", None)
    clinic.context.autosave = manager
    module = PatientsModule(clinic.context, ModuleRegistry(BUILTIN_MODULES).get("patients"))
    try:
        _ = module.widget
        module._dirty = False
        module.form.set_values({"first_name": "Bilal", "gender": "male"})
        assert module._dirty is False
        assert module._autosave_timer is None
        module.form.clear()
        assert module._dirty is False
    finally:
        manager.stop()
        clinic.context.autosave = previous
        module.shutdown()


def test_every_editor_kind_reports_user_edits(qapp):
    """The change hook must cover each widget the builder can produce."""
    from shifa.core.validation import Field
    from shifa.ui.widgets.forms import FormBuilder

    fields = [
        Field(name="text", kind="text", label="Text"),
        Field(name="choice", kind="choice", label="Choice", choices=("a", "b")),
        Field(name="flag", kind="bool", label="Flag"),
        Field(name="notes", kind="multiline", label="Notes"),
        Field(name="amount", kind="money", label="Amount"),
        Field(name="qty", kind="integer", label="Qty"),
        Field(name="when", kind="date", label="When"),
    ]
    form = FormBuilder(fields)
    hits: list[str] = []
    form.on_change(lambda: hits.append("x"))

    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDateEdit,
        QDoubleSpinBox,
        QLineEdit,
        QPlainTextEdit,
        QSpinBox,
    )

    checks = {
        "text": (lambda e: e.setText("hi"), QLineEdit),
        "choice": (lambda e: e.setCurrentIndex(2), QComboBox),
        "flag": (lambda e: e.setChecked(True), QCheckBox),
        "notes": (lambda e: e.setPlainText("hi"), QPlainTextEdit),
        "amount": (lambda e: e.setValue(12.5), QDoubleSpinBox),
        "qty": (lambda e: e.setValue(3), QSpinBox),
        "when": (lambda e: e.setDate(e.date().addDays(1)), QDateEdit),
    }
    for name, (mutate, expected_type) in checks.items():
        editor = form.editors[name]
        assert isinstance(editor.widget, expected_type), name
        before = len(hits)
        mutate(editor.widget)
        assert len(hits) > before, f"editing {name} did not fire a change notification"
    form.deleteLater()


def test_urdu_mirrors_the_layout_direction(qapp):
    """Urdu is read right to left, so the interface has to be mirrored too.

    Nothing in the source ever called setLayoutDirection: the behaviour was
    described in the i18n docstring and asserted nowhere, so switching to Urdu
    re-fonted the text while leaving the whole layout running left to right.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget

    from shifa.ui.i18n import apply_layout_direction, set_language

    widget = QWidget()
    try:
        set_language("en")
        assert apply_layout_direction(widget) is False
        assert widget.layoutDirection() == Qt.LeftToRight
        assert widget.isRightToLeft() is False

        set_language("ur")
        assert apply_layout_direction(widget) is True
        assert widget.layoutDirection() == Qt.RightToLeft
        assert widget.isRightToLeft() is True
    finally:
        set_language("en")
        apply_layout_direction(widget, "en")
        widget.deleteLater()


def test_the_mirroring_reaches_child_widgets(qapp):
    """Setting it on the container must cover widgets added later too."""
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from shifa.ui.i18n import apply_layout_direction

    parent = QWidget()
    try:
        apply_layout_direction(parent, "ur")
        child = QLabel("x")
        QVBoxLayout(parent).addWidget(child)
        # Children default to LayoutDirectionAuto, so they inherit the mirror.
        assert child.isRightToLeft() is True
    finally:
        apply_layout_direction(parent, "en")
        parent.deleteLater()


def test_the_shell_toggles_language_and_mirrors_at_runtime(qapp, clinic, tmp_path):
    """The English/Urdu toggle must switch live, without a restart."""
    from PySide6.QtWidgets import QLabel

    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.i18n import set_language
    from shifa.ui.shell import ShellWindow

    set_language("en")
    window = ShellWindow(clinic.context,
                         autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5))
    try:
        assert window.isRightToLeft() is False
        assert window._brand.text() == "Shifa Clinic Suite"
        english_group = list(window._nav_group_labels.values())[0].text()

        assert window.toggle_language() == "ur"

        # Layout mirrored.
        assert window.isRightToLeft() is True
        # Every catalogue-driven label re-read, not just the font swapped.
        assert window._brand.text() != "Shifa Clinic Suite"
        assert list(window._nav_group_labels.values())[0].text() != english_group
        assert window._nav_buttons, "the navigation rail must still be populated"
        # No label may be left showing a raw catalogue key.
        for label in window.findChildren(QLabel):
            assert "." not in label.text() or " " in label.text(), (
                f"{label.text()!r} looks like an untranslated key")
        # The choice is remembered for the next start-up.
        assert clinic.settings.locale.language == "ur"

        assert window.toggle_language() == "en"
        assert window.isRightToLeft() is False
        assert window._brand.text() == "Shifa Clinic Suite"
    finally:
        set_language("en")
        window.host.unload_all(force=True)
        window.close()


def test_the_language_toggle_button_offers_the_other_language(qapp, clinic, tmp_path):
    from shifa.core.autosave import AutoSaveManager
    from shifa.ui.i18n import set_language
    from shifa.ui.shell import ShellWindow

    set_language("en")
    window = ShellWindow(clinic.context,
                         autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5))
    try:
        assert window._language_label() == "\u0627\u0631\u062f\u0648"
        window.toggle_language()
        assert window._language_label() == "English"
    finally:
        set_language("en")
        window.host.unload_all(force=True)
        window.close()


def test_shell_navigates_and_unloads_modules(qapp, clinic, tmp_path):
    """Switching sections must load one module and drop the old one."""
    from shifa.core.autosave import AutoSaveManager
    from shifa.core.backup import BackupManager
    from shifa.ui.shell import ShellWindow

    window = ShellWindow(
        clinic.context,
        autosave=AutoSaveManager(tmp_path / "autosave", interval_sec=5),
        backups=BackupManager(clinic.settings.paths.database, tmp_path / "backups",
                              encrypt=False))
    try:
        assert len(window._nav_buttons) >= 10
        window.open("patients")
        assert window.host.current == "patients"
        window.open("billing")
        assert window.host.current == "billing"
        described = window.describe()
        assert described["current"] == "billing"
        assert described["uptime_sec"] >= 0
    finally:
        window.host.unload_all(force=True)
        window.close()


def test_a_broken_module_shows_an_error_card_instead_of_crashing(qapp, clinic):
    from shifa.ui.modules._base import ModuleErrorCard

    card = ModuleErrorCard("patients", "ImportError: no module named pandas")
    assert card is not None


# ---------------------------------------------------------------------------
# widgets: cards + record_table
# regression: ui/widgets/__init__.py declared 'cards' and 'record_table' in
# __all__ but neither module existed, so `from shifa.ui.widgets import *` raised
# ---------------------------------------------------------------------------


def test_widgets_package_exports_match_the_files_on_disk():
    import importlib
    import shifa.ui.widgets as widgets

    for name in widgets.__all__:
        assert importlib.import_module(f"shifa.ui.widgets.{name}") is not None
    namespace: dict = {}
    exec("from shifa.ui.widgets import *", namespace)
    for name in widgets.__all__:
        assert name in namespace, f"{name} declared in __all__ but not importable"


def test_stat_card_updates_in_place_and_recolours(qapp):
    from shifa.ui.widgets.cards import StatCard

    card = StatCard("Low stock", "4", "warn")
    assert card.value == "4" and card.state == "warn"
    card.set_value("9", state="bad")
    assert card.value == "9" and card.state == "bad"
    card.set_state("nonsense")          # unknown states fall back to neutral
    assert card.state == "neutral"


def test_stat_grid_lays_cards_out_in_columns(qapp):
    from shifa.ui.widgets.cards import StatGrid

    grid = StatGrid(columns=2)
    for i in range(5):
        grid.add(f"metric {i}", str(i))
    assert len(grid) == 5
    assert grid.grid.getItemPosition(4)[0] == 2      # third row
    assert grid.grid.getItemPosition(4)[1] == 0      # first column
    grid.clear()
    assert len(grid) == 0


def test_info_card_updates_a_field_without_reordering(qapp):
    from shifa.ui.widgets.cards import InfoCard

    card = InfoCard("Demographics")
    card.set_field("cnic", "CNIC", "34201-1234567-1")
    card.set_field("phone", "Phone", "03001234567")
    card.set_field("cnic", "CNIC", "34201-0000000-9")
    assert card.keys == ["cnic", "phone"]
    assert card.value_of("cnic") == "34201-0000000-9"
    assert card.value_of("absent") == ""


def test_record_table_formats_cells_and_stores_row_ids(qapp):
    from shifa.ui.widgets.record_table import RecordTable

    table = RecordTable({"name": "Name", "amount": "Amount"},
                        formatters={"amount": lambda r: f"Rs {r['amount']}"})
    table.set_rows([{"id": 1, "name": "Ali", "amount": 100},
                    {"id": 2, "name": "Sara", "amount": 200}])

    assert table.row_count() == 2
    assert table.table.item(0, 1).text() == "Rs 100"
    assert table.table.item(0, 0).data(RecordTable.ID_ROLE) == 1
    assert table.select_id(2) is True
    assert table.selected_id() == 2
    assert table.select_id(999) is False


def test_record_table_survives_a_bad_formatter_and_keeps_selection(qapp):
    from shifa.ui.widgets.record_table import RecordTable

    def explode(_row):
        raise ValueError("formatter blew up")

    table = RecordTable({"name": "Name", "amount": "Amount"},
                        formatters={"amount": explode})
    table.set_rows([{"id": 7, "name": "Ali", "amount": 100}])
    # the raw value is shown rather than losing the whole grid
    assert table.table.item(0, 1).text() == "100"

    table.select_id(7)
    table.set_rows([{"id": 7, "name": "Ali", "amount": 150},
                    {"id": 8, "name": "Sara", "amount": 250}])
    assert table.selected_id() == 7, "reload must not drop the selection"


def test_record_table_emits_selection_and_activation_signals(qapp):
    from shifa.ui.widgets.record_table import RecordTable

    table = RecordTable({"name": "Name"})
    table.set_rows([{"id": 3, "name": "Ali"}, {"id": 4, "name": "Sara"}])

    seen, opened = [], []
    table.row_selected.connect(seen.append)
    table.row_activated.connect(opened.append)

    table.select_id(4)
    table.table.item(0, 0).emit_double_click = None
    table._emit_activated()
    assert seen == [4]
    assert opened == [4]


def test_record_table_state_column_tags_off_normal_rows(qapp):
    from shifa.ui.widgets.record_table import RecordTable

    table = RecordTable({"name": "Name"},
                        state_of=lambda r: "bad" if r["name"] == "Ali" else "normal")
    table.set_rows([{"id": 1, "name": "Ali"}, {"id": 2, "name": "Sara"}])
    from PySide6.QtCore import Qt

    tagged = [table.table.item(i, 0).data(Qt.UserRole + 1) for i in range(2)]
    assert tagged.count("bad") == 1
