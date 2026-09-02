"""Core layer: configuration, validation, money, database, migrations, caching."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from decimal import Decimal

import pytest

from shifa.config import load_settings, parse_bool, reset_settings
from shifa.core import migrations
from shifa.core.cache import TTLCache, cached_call, clear_all_caches
from shifa.core.database import Database
from shifa.core.exceptions import (
    ConcurrencyError,
    ConfigError,
    DuplicateError,
    IntegrityError,
    NotFoundError,
    ValidationError,
    classify,
)
from shifa.core.lazy import ModuleHost, ModuleRegistry, ModuleSpec, import_module_class
from shifa.core.paths import AppPaths, get_paths
from shifa.core.scheduler import Scheduler
from shifa.core.timeutil import age_from_dob, from_iso, parse_flexible_date, to_iso, today
from shifa.core.validation import (
    Field,
    Validator,
    format_money,
    from_paisa,
    safe_filename,
    to_paisa,
    validate_bmi_inputs,
    validate_choice,
    validate_cnic,
    validate_phone,
    validate_range,
)
from shifa.environment import probe_environment

# ---------------------------------------------------------------------------
# environment + configuration
# ---------------------------------------------------------------------------


def test_probe_environment_populates_every_section():
    info = probe_environment(check_internet=False)
    assert info.os_name
    assert info.python_version
    assert info.cpu_count >= 1
    assert info.total_ram_bytes > 0
    assert info.performance_tier in {"high", "balanced", "modest", "low"}
    assert info.recommended_thread_pool >= 2
    assert info.timezone_name == "Asia/Karachi"
    assert info.utc_offset_hours == 5.0
    # The redacted form must not leak identity.
    redacted = info.to_dict(redact=True)
    assert redacted["username"] == "<redacted>"
    assert redacted["interfaces"] == []


def test_environment_tuning_matches_tier():
    info = probe_environment()
    if info.performance_tier == "low":
        assert info.recommended_autosave_interval_sec == 10
        assert info.recommended_cache_items == 256
    elif info.performance_tier == "high":
        assert info.recommended_cache_items == 8192


def test_settings_defaults_are_safe(tmp_path):
    settings = load_settings(tmp_path)
    assert settings.autosave.interval_sec >= 1
    assert settings.security.max_login_attempts >= 3
    assert settings.network.role in {"auto", "server", "client"}
    assert settings.log.level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
    assert settings.locale.timezone == "Asia/Karachi"


def test_settings_environment_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFA_AUTOSAVE_INTERVAL_SEC", "12")
    monkeypatch.setenv("SHIFA_LANGUAGE", "ur")
    monkeypatch.setenv("SHIFA_LOG_LEVEL", "DEBUG")
    reset_settings()
    settings = load_settings(tmp_path)
    assert settings.autosave.interval_sec == 12
    assert settings.resolved_language() == "ur"
    assert settings.log.level == "DEBUG"


def test_settings_rejects_nonsense(tmp_path, monkeypatch):
    monkeypatch.setenv("SHIFA_NET_PORT", "99999")
    reset_settings()
    with pytest.raises(ConfigError):
        load_settings(tmp_path)


def test_dotenv_file_is_read(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / ".env").write_text("SHIFA_AUTOSAVE_KEEP = 7\n# comment\n", encoding="utf-8")
    reset_settings()
    settings = load_settings(tmp_path)
    assert settings.autosave.keep_generations == 7


@pytest.mark.parametrize("value,expected", [
    ("1", True), ("true", True), ("YES", True), ("on", True),
    ("0", False), ("false", False), ("no", False), (None, False), (True, True),
])
def test_parse_bool(value, expected):
    assert parse_bool(value) is expected


def test_paths_are_created_and_restricted(tmp_path):
    paths = AppPaths(tmp_path / "clinic").ensure()
    for directory in (paths.logs, paths.backups, paths.autosave, paths.vault, paths.tls):
        assert directory.is_dir()
    assert paths.writable()
    assert paths.free_bytes() > 0
    assert get_paths(tmp_path / "clinic", force=True).root == paths.root


# ---------------------------------------------------------------------------
# validation and money
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw,expected", [
    ("1730112345671", "17301-1234567-1"),
    ("17301-1234567-1", "17301-1234567-1"),
    (" 17301 1234567 1 ", "17301-1234567-1"),
])
def test_cnic_normalised(raw, expected):
    assert validate_cnic(raw) == expected


@pytest.mark.parametrize("raw", ["123", "17301123456712", "abc", "17301-123456-1"])
def test_cnic_rejected(raw):
    with pytest.raises(ValidationError):
        validate_cnic(raw, allow_empty=False)


@pytest.mark.parametrize("raw", ["03001234567", "+923001234567", "0300-1234567"])
def test_phone_accepted(raw):
    assert validate_phone(raw) is not None


def test_phone_rejected():
    with pytest.raises(ValidationError):
        validate_phone("12345", allow_empty=False)


@pytest.mark.parametrize("rupees,paisa", [
    ("1500", 150000), ("1500.50", 150050), (0, 0), ("0.005", 1),
    ("-25.00", -2500), ("1,250.25", 125025),
])
def test_to_paisa_rounds_half_up(rupees, paisa):
    assert to_paisa(rupees) == paisa


def test_money_round_trip_is_exact():
    for value in (1, 99, 100, 123456, 999999999):
        assert to_paisa(from_paisa(value)) == value


def test_format_money_pakistani_grouping():
    assert format_money(1234567) == "Rs 12,345.67"
    assert format_money(-5000) == "-Rs 50.00"
    assert format_money(0) == "Rs 0.00"


def test_validate_range_returns_decimal_not_float():
    assert isinstance(validate_range("10.5", field="x"), Decimal)
    with pytest.raises(ValidationError):
        validate_range("abc", field="x")
    with pytest.raises(ValidationError):
        validate_range("5", field="x", minimum=10)


def test_validate_choice_and_bmi():
    assert validate_choice("male", ["male", "female"], field="g") == "male"
    with pytest.raises(ValidationError):
        validate_choice("x", ["male"], field="g")
    assert validate_bmi_inputs(70, 175) == Decimal("22.9")
    assert validate_bmi_inputs(None, 175) is None


def test_safe_filename_blocks_traversal():
    assert safe_filename("../../etc/passwd") == ".._.._etc_passwd"
    assert safe_filename("CON.txt") == "file.txt"
    assert safe_filename("report 2026.pdf") == "report 2026.pdf"
    assert safe_filename("") == "file"


def test_age_from_dob():
    assert age_from_dob(date(2000, 1, 1), on=date(2026, 8, 31)) == 26
    assert age_from_dob(date(2027, 1, 1)) is None
    assert age_from_dob(None) is None


def test_parse_flexible_date_is_day_first():
    assert parse_flexible_date("05/08/2026") == date(2026, 8, 5)
    assert parse_flexible_date("2026-08-05") == date(2026, 8, 5)
    assert parse_flexible_date("nonsense") is None


def test_iso_round_trip_keeps_offset():
    stamp = today()
    assert from_iso(to_iso(stamp)).date() == stamp


def test_validator_collects_all_errors():
    validator = Validator([
        Field("name", "Name", "name", required=True),
        Field("phone", "Phone", "phone", required=True),
    ])
    errors = validator.errors({"name": "", "phone": "12"})
    assert set(errors) == {"name", "phone"}


# ---------------------------------------------------------------------------
# caching
# ---------------------------------------------------------------------------


def test_ttl_cache_evicts_lru():
    cache = TTLCache(maxsize=2, name="t1")
    cache.set("a", 1)
    cache.set("b", 2)
    cache.get("a")
    cache.set("c", 3)
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.stats().evictions == 1


def test_cached_call_loads_once():
    cache = TTLCache(maxsize=8, name="t2")
    calls = []

    def loader():
        calls.append(1)
        return "value"

    assert cached_call(cache, "k", loader) == "value"
    assert cached_call(cache, "k", loader) == "value"
    assert len(calls) == 1


def test_invalidate_prefix():
    cache = TTLCache(maxsize=8, name="t3")
    cache.set("patient:1", 1)
    cache.set("patient:2", 2)
    cache.set("invoice:1", 3)
    assert cache.invalidate_prefix("patient:") == 2
    assert cache.get("invoice:1") == 3


def test_clear_all_caches():
    TTLCache(maxsize=4, name="t4").set("x", 1)
    assert clear_all_caches() >= 0


# ---------------------------------------------------------------------------
# database + migrations
# ---------------------------------------------------------------------------


def test_migrations_are_idempotent(tmp_path):
    db = Database(tmp_path / "a.sqlite")
    first = migrations.migrate(db.connection)
    second = migrations.migrate(db.connection)
    assert first.applied == [1]
    assert second.applied == []
    assert second.skipped == 1
    assert migrations.verify_schema(db.connection)["up_to_date"]
    db.close()


def test_migration_detects_tampering(tmp_path, monkeypatch):
    db = Database(tmp_path / "b.sqlite")
    migrations.migrate(db.connection)
    original = migrations.discover_migrations
    altered = [m.__class__(m.version, m.name, m.filename, "0" * 64, m.sql)
               for m in original()]
    monkeypatch.setattr(migrations, "discover_migrations", lambda: altered)
    with pytest.raises(migrations.MigrationError):
        migrations.migrate(db.connection)
    db.close()


def test_transaction_rolls_back(tmp_path):
    db = Database(tmp_path / "c.sqlite")
    migrations.migrate(db.connection)
    with pytest.raises(RuntimeError), db.transaction():
        db.insert("roles", {"key": "x", "name": "X"})
        raise RuntimeError("boom")
    assert db.count("roles") == 0
    db.close()


def test_nested_savepoints(tmp_path):
    db = Database(tmp_path / "d.sqlite")
    migrations.migrate(db.connection)
    with db.transaction():
        db.insert("roles", {"key": "outer", "name": "Outer"})
        try:
            with db.transaction():
                db.insert("roles", {"key": "inner", "name": "Inner"})
                raise RuntimeError("inner fails")
        except RuntimeError:
            pass
    assert db.count("roles", "key = ?", ("outer",)) == 1
    assert db.count("roles", "key = ?", ("inner",)) == 0
    db.close()


def test_optimistic_concurrency(tmp_path):
    """``roles`` has no row_version column; ``patients`` does."""
    db = Database(tmp_path / "e.sqlite")
    migrations.migrate(db.connection)
    assert "row_version" not in db.columns("roles")
    assert "row_version" in db.columns("patients")
    patient_id = db.insert("patients", {"mr_number": "MR-00001", "first_name": "A"})
    assert db.update("patients", patient_id, {"first_name": "B"}, expect_version=1) == 1
    # The version moved on, so the stale write must be refused.
    with pytest.raises(ConcurrencyError):
        db.update("patients", patient_id, {"first_name": "C"}, expect_version=1)
    db.close()


def test_foreign_keys_are_enforced(tmp_path):
    db = Database(tmp_path / "f.sqlite")
    migrations.migrate(db.connection)
    with pytest.raises(IntegrityError):
        db.insert("users", {"username": "u", "display_name": "U",
                            "password_hash": "x", "role_id": 4242})
    db.close()


def test_get_missing_raises_not_found(tmp_path):
    db = Database(tmp_path / "g.sqlite")
    migrations.migrate(db.connection)
    with pytest.raises(NotFoundError):
        db.get("roles", 9999)
    db.close()


def test_sequences_are_monotonic(tmp_path):
    db = Database(tmp_path / "h.sqlite")
    migrations.migrate(db.connection)
    values = [db.next_sequence("inv", prefix="INV-", padding=4) for _ in range(3)]
    assert values == ["INV-0001", "INV-0002", "INV-0003"]
    db.close()


def test_identifier_injection_is_refused(tmp_path):
    db = Database(tmp_path / "i.sqlite")
    migrations.migrate(db.connection)
    with pytest.raises(Exception):
        db.count("roles; DROP TABLE roles")
    db.close()


def test_sqlite_version_is_recent(tmp_path):
    assert sqlite3.sqlite_version_info >= (3, 31)


# ---------------------------------------------------------------------------
# scheduler
# ---------------------------------------------------------------------------


def test_scheduler_runs_jobs_and_isolates_failures():
    scheduler = Scheduler(tick_sec=1)
    ran = []
    scheduler.add("good", lambda: ran.append("good") or {"ok": True}, interval_sec=1,
                  run_on_start=True)

    def bad():
        raise RuntimeError("nope")

    scheduler.add("bad", bad, interval_sec=1, run_on_start=True)
    results = scheduler.run_due()
    assert ran == ["good"]
    assert [r.ok for r in results] == [True, False]
    describe = scheduler.describe()
    assert describe["jobs"]["bad"]["failures"] == 1
    assert describe["jobs"]["good"]["runs"] == 1


def test_a_job_without_run_on_start_still_runs_once_its_interval_elapses():
    """The default registration must not be permanently unreachable.

    Job.due() returned run_on_start whenever last_run was 0.0, but last_run is
    only assigned inside _run(), which only executes for jobs already deemed
    due. A job registered the way bootstrap registers all five of them -
    run_on_start defaulting to False - therefore never became due, never ran,
    and never had last_run set: it was dead forever. Verified before the fix
    that a 1s-interval job still had runs=0 after 3.5s of ticking.

    Every existing scheduler test passed run_on_start=True, so the dead path
    was the only one covered.
    """
    import time

    scheduler = Scheduler(tick_sec=1)
    ran: list[str] = []
    scheduler.add("backup", lambda: ran.append("backup"), interval_sec=1)
    assert ran == []

    scheduler.start()
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not ran:
            time.sleep(0.1)
    finally:
        scheduler.stop()

    assert ran, "a job with run_on_start=False must still run after one interval"
    assert scheduler.describe()["jobs"]["backup"]["runs"] >= 1


def test_a_long_interval_job_does_not_fire_early():
    """Fixing the above must not make every job run immediately."""
    import time

    scheduler = Scheduler(tick_sec=1)
    ran: list[str] = []
    scheduler.add("nightly", lambda: ran.append("x"), interval_sec=600)
    scheduler.start()
    try:
        time.sleep(2.5)
    finally:
        scheduler.stop()
    assert ran == [], "a 600s job must not run within 2.5s of registration"


def test_a_disabled_job_never_runs():
    import time

    scheduler = Scheduler(tick_sec=1)
    ran: list[str] = []
    scheduler.add("off", lambda: ran.append("x"), interval_sec=1, enabled=False)
    scheduler.start()
    try:
        time.sleep(2.0)
    finally:
        scheduler.stop()
    assert ran == []


def test_the_jobs_bootstrap_registers_actually_become_due():
    """Pin the real registration pattern, not an idealised one."""
    import time

    scheduler = Scheduler(tick_sec=10)
    fired: list[str] = []
    # Same shape as bootstrap: positional fn, interval_sec, no run_on_start.
    for name in ("backup", "expire_stock", "autosave_prune", "stale_sessions",
                 "audit_prune"):
        scheduler.add(name, lambda n=name: fired.append(n), interval_sec=1)

    now = time.monotonic()
    assert all(not job.due(now) for job in scheduler._jobs.values()), \
        "nothing is due the instant it is registered"
    later = now + 2
    assert all(job.due(later) for job in scheduler._jobs.values()), \
        "every bootstrap-style job must become due once its interval elapses"


# ---------------------------------------------------------------------------
# lazy module loading - the core architectural requirement
# ---------------------------------------------------------------------------


def test_registry_holds_metadata_without_importing():
    """Building a registry must not drag in any module body.

    Asserted as a *delta* rather than an absolute: ``import_cost`` reads the
    process-global ``sys.modules``, so an absolute check only passes if no other
    test has loaded a UI module first - which makes it depend on test order.
    """
    before = set(sys.modules)

    registry = ModuleRegistry()
    assert len(registry.ids()) == 13

    newly_imported = {
        module_id for module_id, loaded in registry.import_cost().items()
        if loaded and _module_path(registry, module_id) not in before
    }
    assert newly_imported == set(), (
        f"constructing the registry imported {sorted(newly_imported)}")


def _module_path(registry, module_id: str) -> str:
    return registry.get(module_id).module_path


def test_module_host_loads_on_demand_and_unloads():
    registry = ModuleRegistry((
        ModuleSpec("m1", "M1", "m1", "x", "p", "tests._fakemods:Alpha", order=1),
        ModuleSpec("m2", "M2", "m2", "y", "p", "tests._fakemods:Beta", order=2),
        ModuleSpec("m3", "M3", "m3", "z", "p", "tests._fakemods:Gamma", order=3),
    ))
    events: list[str] = []
    host = ModuleHost(registry, lambda spec: _Fake(spec, events), keep_warm=1)

    assert not host.is_loaded("m1")
    host.activate("m1")
    assert host.is_loaded("m1")
    assert host.current == "m1"

    host.activate("m2")
    assert host.is_loaded("m2")
    assert events == ["activate:m1", "deactivate:m1", "activate:m2"]

    # A third module pushes the least recently used one out of memory.
    host.activate("m3")
    assert not host.is_loaded("m1")
    assert host.is_loaded("m3")
    assert "shutdown:m1" in events

    # Re-activating a resident module must not reload it.
    before = host.describe()["per_module"]["m3"]["activations"]
    host.activate("m2")
    assert host.describe()["per_module"]["m2"]["activations"] >= 1
    assert host.describe()["per_module"]["m3"]["activations"] == before

    assert host.unload("m2", force=True)
    assert host.unload_all(force=True) >= 0


def test_module_host_reports_load_failures():
    registry = ModuleRegistry((
        ModuleSpec("bad", "Bad", "bad", "x", "p", "tests._fakemods:Missing", order=1),
    ))
    from shifa.core.exceptions import ModuleLoadError

    host = ModuleHost(registry, lambda spec: import_module_class(spec)())
    with pytest.raises(ModuleLoadError) as info:
        host.load("bad")
    assert info.value.code == "E_MODULE_LOAD"
    assert "bad" in host.describe()["errors"]
    # The recorded reason must name the module that could not be imported.
    assert "Missing" in host.error_for("bad")


def test_module_host_rejects_unknown_module():
    from shifa.core.exceptions import ModuleNotRegisteredError

    with pytest.raises(ModuleNotRegisteredError):
        ModuleRegistry().get("does-not-exist")


class _Fake:
    def __init__(self, spec, events):
        self.spec = spec
        self.events = events
        self.widget = object()

    def activate(self):
        self.events.append(f"activate:{self.spec.id}")

    def deactivate(self):
        self.events.append(f"deactivate:{self.spec.id}")

    def shutdown(self):
        self.events.append(f"shutdown:{self.spec.id}")


# ---------------------------------------------------------------------------
# exception taxonomy
# ---------------------------------------------------------------------------


def test_classify_distinguishes_expected_from_unexpected():
    assert classify(ValidationError("x")) == "expected"
    assert classify(ValueError("x")) == "unexpected"
    assert classify(KeyboardInterrupt()) == "shutdown"


def test_error_carries_a_stable_code_and_user_message():
    error = ValidationError("detail", field="phone", user_message="Fix the phone")
    assert error.code == "E_VALIDATION"
    assert error.user_message == "Fix the phone"
    assert error.field == "phone"
    assert error.to_dict()["code"] == "E_VALIDATION"


def test_duplicate_error_payload():
    error = DuplicateError("dup", details={"a": 1})
    assert error.details == {"a": 1}
    assert "E_DUPLICATE" in str(error)


def test_settings_persist_round_trip(tmp_path):
    settings = load_settings(tmp_path)
    settings.clinic.name = "Afridi Medical Centre"
    settings.backup.interval_min = 45
    settings.save_persisted()
    reset_settings()
    reloaded = load_settings(tmp_path)
    assert reloaded.clinic.name == "Afridi Medical Centre"
    assert reloaded.backup.interval_min == 45
    assert reloaded.first_run is False
    payload = json.loads((tmp_path / "config" / "settings.json").read_text("utf-8"))
    assert payload["clinic"]["owner"] == "Dr. Noor Faraz Afridi"


# ---------------------------------------------------------------------------
# regression: to_db_date() crashed on ISO strings, but receive_stock() and
# patients.register() both document `date | str | None`
# ---------------------------------------------------------------------------


def test_to_db_date_accepts_every_documented_input():
    from datetime import date, datetime

    from shifa.core.timeutil import to_db_date

    assert to_db_date(None) is None
    assert to_db_date("") is None
    assert to_db_date(date(2026, 8, 31)) == "2026-08-31"
    assert to_db_date(datetime(2026, 8, 31, 10, 30)) == "2026-08-31"
    # the case that used to raise AttributeError: str has no .isoformat()
    assert to_db_date("2026-08-31") == "2026-08-31"
    assert to_db_date("2026-08-31T10:30:00") == "2026-08-31"


def test_receiving_stock_with_a_string_expiry_works(clinic):
    from datetime import date, timedelta

    product_id = clinic.context.products.create({
        "name": "Cetirizine 10mg", "category": "antihistamine", "unit": "tablet",
        "purchase_price_paisa": 150, "sale_price_paisa": 400,
    })
    expiry = (date.today() + timedelta(days=180)).isoformat()
    batch_id = clinic.context.products.receive_stock(
        product_id, batch_no="B-STR", quantity=30, unit_cost="1.50", expiry=expiry)
    assert batch_id > 0
    assert clinic.db.get("stock_batches", batch_id)["expiry_date"] == expiry


# ---------------------------------------------------------------------------
# regression: shifa/ui/ had no __init__.py, so setuptools' find_packages()
# treated it as an implicit namespace package and dropped the entire UI tree
# from a built wheel - the application would have installed with no interface.
# ---------------------------------------------------------------------------


def test_every_source_package_is_a_real_package():
    import pathlib

    src = pathlib.Path(__file__).resolve().parent.parent / "src" / "shifa"
    offenders = [
        p.name for p in sorted(src.iterdir())
        if p.is_dir() and not p.name.startswith((".", "_"))
        and not (p / "__init__.py").exists()
    ]
    assert offenders == [], (
        f"these directories are implicit namespace packages and will be dropped "
        f"by find_packages(): {offenders}"
    )


def test_find_packages_ships_the_ui_tree():
    pathlib = pytest.importorskip("pathlib")
    find_packages = pytest.importorskip("setuptools").find_packages

    src = pathlib.Path(__file__).resolve().parent.parent / "src"
    packages = set(find_packages(where=str(src)))

    for expected in ("shifa", "shifa.core", "shifa.net", "shifa.security",
                     "shifa.services", "shifa.ui", "shifa.ui.modules",
                     "shifa.ui.widgets"):
        assert expected in packages, f"{expected} would be missing from a built wheel"


def test_ui_package_does_not_import_qt_at_import_time():
    """Keeping Qt out of the package __init__ is what keeps cold start low.

    Parses real import statements rather than scanning the text, so an
    explanatory docstring that merely mentions PySide6 does not trip the check.
    """
    import ast
    import pathlib

    init = (pathlib.Path(__file__).resolve().parent.parent
            / "src" / "shifa" / "ui" / "__init__.py")
    tree = ast.parse(init.read_text(encoding="utf-8"), filename=str(init))

    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")

    for module in imported:
        assert not module.startswith("PySide6"), (
            "ui/__init__.py must not import PySide6; that would charge every "
            "headless start-up for a Qt load")
        assert not module.startswith("shifa.ui."), (
            f"ui/__init__.py must not eagerly import {module}; UI submodules "
            f"are loaded lazily")
