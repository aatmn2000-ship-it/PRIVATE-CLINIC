"""Application bootstrap.

Start-up order is chosen for perceived speed:

1. probe the environment (cheap, no I/O beyond ``statvfs``)
2. install logging so nothing after this point is silent
3. install the crash guard before anything can fail
4. show the splash screen - the user sees the window within a few hundred ms
5. open the key vault and database, run migrations
6. ask for sign-in
7. show the shell, then preload the dashboard on a timer

Everything after step 4 is deferred, which is what keeps cold start inside the
target on a modest machine.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from shifa.config import Settings, load_settings
from shifa.core.logging_setup import LoggingConfig, get_logger, setup_logging
from shifa.version import version_string

__all__ = ["Bootstrap", "BootstrapResult"]

_LOG = get_logger("bootstrap")


class BootstrapResult:
    """What :meth:`Bootstrap.run` hands to the UI layer."""

    __slots__ = (
        "autosave",
        "backups",
        "client",
        "context",
        "crash_guard",
        "environment",
        "first_run",
        "recovered",
        "safe_mode",
        "scheduler",
        "server",
        "settings",
        "timings",
    )

    def __init__(self) -> None:
        self.context = None
        self.settings: Settings | None = None
        self.autosave = None
        self.backups = None
        self.scheduler = None
        self.crash_guard = None
        self.environment = None
        self.server = None
        self.client = None
        self.timings: dict[str, float] = {}
        self.first_run = False
        self.recovered: list[Any] = []
        self.safe_mode = False

    def describe(self) -> dict[str, Any]:
        return {"timings": self.timings, "first_run": self.first_run,
                "safe_mode": self.safe_mode,
                "recovered": len(self.recovered),
                "total_ms": round(sum(self.timings.values()), 1)}


class Bootstrap:
    """Brings the application up in a fixed, measurable order."""

    def __init__(self, *, data_root: Path | None = None, safe_mode: bool = False,
                 splash=None, offline: bool = False) -> None:
        self.data_root = data_root
        self.safe_mode = safe_mode
        self.splash = splash
        self.offline = offline
        self.result = BootstrapResult()
        self._t0 = time.perf_counter()

    # ------------------------------------------------------------------
    def _mark(self, label: str, started: float) -> None:
        elapsed = (time.perf_counter() - started) * 1000
        self.result.timings[label] = round(elapsed, 1)
        _LOG.info("bootstrap %-18s %7.1f ms", label, elapsed)
        if self.splash is not None:
            try:
                self.splash.showMessage(label.replace("_", " ").title())
            except Exception:
                pass

    def run(self) -> BootstrapResult:
        result = self.result
        result.safe_mode = self.safe_mode

        # 1 - environment ------------------------------------------------
        started = time.perf_counter()

        settings = load_settings(self.data_root, safe_mode=self.safe_mode)
        environment = settings.environment
        result.settings = settings
        result.environment = environment
        self._mark("environment", started)

        # 2 - logging ----------------------------------------------------
        started = time.perf_counter()
        setup_logging(LoggingConfig(
            settings.paths.logs, level=settings.log.level,
            max_bytes=settings.log.max_mb, backup_count=settings.log.backups,
            json_logs=settings.log.json_logs, console=settings.log.console,
            quiet=self.splash is None))
        self._mark("logging", started)

        _LOG.info("=== %s %s starting ===", "Shifa Clinic Suite", version_string())
        for line in environment.summary_lines():
            _LOG.info("env | %s", line)

        # 3 - crash guard ------------------------------------------------
        started = time.perf_counter()
        from shifa.core import crashguard

        guard = crashguard.CrashGuard(
            settings.paths.crash_reports, log_dir=settings.paths.logs,
            env_snapshot=lambda: environment.to_dict(redact=True),
            enable_faulthandler=settings.log.faulthandler,
            safe_mode=self.safe_mode)
        result.crash_guard = crashguard.install_crash_guard(guard)
        if crashguard.is_safe_mode_recommended(guard) and not self.safe_mode:
            _LOG.warning("repeated crashes detected - safe mode is recommended")
            result.safe_mode = True
        self._mark("crash_guard", started)

        # 4 - key vault + database ---------------------------------------
        started = time.perf_counter()
        from shifa.core.database import Database
        from shifa.core.migrations import migrate, verify_schema
        from shifa.security.keyvault import KeyVault

        vault = KeyVault(settings.paths.vault)
        vault.open()
        database = Database(
            settings.paths.database,
            busy_timeout_ms=settings.env_int("DB_BUSY_TIMEOUT_MS", 5_000),
            cache_size_kb=max(2_000, settings.performance.cache_max_items // 2))
        migration = migrate(database.connection)
        schema = verify_schema(database.connection)
        if not schema["up_to_date"]:
            _LOG.error("schema is not up to date: %s", schema)
        _LOG.info("database ready (schema v%s, %d tables, integrity=%s, migrated=%s)",
                  schema["schema_version"], schema["table_count"],
                  schema["integrity_check"], migration.applied or "nothing")
        self._mark("database", started)

        # 5 - application context ----------------------------------------
        started = time.perf_counter()
        from shifa.security.audit import AuditTrail
        from shifa.security.session import SessionManager
        from shifa.services.app_context import AppContext

        audit = AuditTrail(database)
        context = AppContext(
            database, settings, vault,
            sessions=SessionManager(
                database, audit,
                max_attempts=settings.security.max_login_attempts,
                lockout_minutes=settings.security.lockout_minutes,
                idle_lock_minutes=settings.security.idle_lock_minutes),
        )
        # AppContext builds its own AuditTrail; reuse the one the session
        # manager already holds so there is a single writer.
        context.audit = audit
        context.service_context.audit = audit
        result.context = context
        result.first_run = not database.exists("users")
        self._mark("services", started)

        # 6 - resilience managers ----------------------------------------
        started = time.perf_counter()
        from shifa.core.autosave import AutoSaveManager
        from shifa.core.backup import BackupManager
        from shifa.core.scheduler import Scheduler

        autosave = AutoSaveManager(
            settings.paths.autosave,
            interval_sec=settings.autosave.interval_sec,
            keep_generations=settings.autosave.keep_generations,
            db=database,
            enabled=settings.autosave.enabled and not self.safe_mode)
        result.recovered = autosave.pending_recovery()
        if result.recovered:
            _LOG.warning("found %d unfinished record(s) from a previous session",
                         len(result.recovered))
        result.autosave = autosave

        backups = BackupManager(
            settings.paths.database, settings.paths.backups,
            cipher=vault.cipher() if settings.backup.encrypt else None,
            secondary_dir=settings.backup.secondary_path,
            keep_daily=settings.backup.keep_daily,
            keep_weekly=settings.backup.keep_weekly,
            keep_monthly=settings.backup.keep_monthly,
            encrypt=settings.backup.encrypt, db=database)
        result.backups = backups
        self._mark("resilience", started)

        # 7 - background jobs --------------------------------------------
        started = time.perf_counter()
        if not self.safe_mode:
            scheduler = Scheduler(tick_sec=10)
            scheduler.add("backup", lambda: self._backup_job(backups, settings),
                          interval_sec=settings.backup.interval_min * 60)
            scheduler.add("expire_stock", lambda: self._expire_job(context),
                          interval_sec=6 * 3600)
            scheduler.add("autosave_prune", lambda: autosave.purge_recovered(),
                          interval_sec=12 * 3600)
            scheduler.add("stale_sessions", lambda: context.sessions.close_stale(),
                          interval_sec=3600)
            scheduler.add("audit_prune",
                          lambda: context.audit.prune(keep_days=730),
                          interval_sec=24 * 3600)
            result.scheduler = scheduler
        self._mark("scheduler", started)

        # 8 - networking --------------------------------------------------
        started = time.perf_counter()
        if settings.network.enabled and not self.safe_mode and not self.offline:
            self._start_networking(context, settings)
        self._mark("network", started)

        autosave.start()
        if result.scheduler is not None:
            result.scheduler.start()
        if settings.backup.run_on_startup and not self.safe_mode:
            try:
                backups.create(kind="full", trigger="startup")
            except Exception as exc:
                _LOG.warning("start-up backup failed: %s", exc)

        result.timings["total"] = round((time.perf_counter() - self._t0) * 1000, 1)
        _LOG.info("bootstrap complete in %.0f ms (safe_mode=%s)",
                  result.timings["total"], result.safe_mode)
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def _backup_job(backups, settings: Settings) -> dict[str, Any]:
        if not backups.due_for_backup(settings.backup.interval_min):
            return {"skipped": True}
        info = backups.create(kind="full", trigger="scheduled")
        return {"created": info.filename, "size_mb": info.as_dict()["size_mb"],
                "verified": info.verified}

    @staticmethod
    def _expire_job(context) -> dict[str, Any]:
        try:
            expired = context.products.expire_stock()
        except Exception as exc:
            return {"skipped": str(exc)}
        return {"expired_batches": expired}

    def _start_networking(self, context, settings: Settings) -> None:
        from shifa.net.client import ClinicClient
        from shifa.net.discovery import DiscoveryBrowser
        from shifa.net.identity import CertStore

        role = settings.network.role
        store = CertStore(settings.paths.tls)
        if role in ("auto", "server") and settings.paths.database.exists():
            try:
                from shifa.net.server import ClinicServer

                server = ClinicServer(
                    context, store, port=settings.network.port,
                    clinic_name=settings.clinic.name,
                    require_client_cert=True)
                if server.start(advertise=True,
                                discovery_port=settings.network.discovery_port):
                    context.server = server
                    _LOG.info("running as LAN server on port %d", settings.network.port)
                    return
            except Exception as exc:
                _LOG.warning("could not start the LAN server: %s", exc)
        if role in ("auto", "client"):
            client = ClinicClient(settings.paths.tls)
            client._load_identity()
            context.client = client
            if client.has_identity() and client.server is not None:
                try:
                    client.ping()
                    _LOG.info("connected to the clinic server at %s",
                              client.server.label)
                except Exception as exc:
                    _LOG.info("clinic server not reachable yet: %s", exc)
            elif settings.network.auto_connect_client:
                client.browser = DiscoveryBrowser(
                    port=settings.network.discovery_port)
                client.discover(timeout=1.5)


def print_startup_report(result: BootstrapResult) -> None:
    """Human-readable start-up timings (``--report`` on the command line)."""
    print("Shifa Clinic Suite - start-up report")
    print(f"  version      : {version_string()}")
    print(f"  safe mode    : {result.safe_mode}")
    print(f"  first run    : {result.first_run}")
    print(f"  recovered    : {len(result.recovered)} unfinished record(s)")
    for label, elapsed in result.timings.items():
        print(f"  {label:<12}: {elapsed:>8.1f} ms")
    if result.environment is not None:
        print("  environment  :")
        for line in result.environment.summary_lines():
            print(f"    {line}")


def run_headless(*, data_root: Path | None = None, safe_mode: bool = False,
                 offline: bool = True) -> BootstrapResult:
    """Bootstrap without any Qt dependency (used by the CLI and the tests)."""
    return Bootstrap(data_root=data_root, safe_mode=safe_mode, splash=None,
                     offline=offline).run()


def main(argv: list[str] | None = None) -> int:
    """Console entry point: ``python -m shifa``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--report" in argv:
        result = run_headless(
            safe_mode="--safe-mode" in argv, offline="--offline" in argv
            or "--report" in argv)
        print_startup_report(result)
        if result.context is not None:
            result.context.shutdown()
        return 0
    # Normal start-up goes through the Qt launcher.
    from shifa.ui.app import launch

    return launch(argv, safe_mode="--safe-mode" in argv)
