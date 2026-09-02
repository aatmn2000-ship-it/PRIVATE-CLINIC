"""Resilience: autosave + recovery, backup + restore + rotation, crash guard."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import date
from pathlib import Path

import pytest

from shifa.core.autosave import AutoSaveManager
from shifa.core.backup import BackupManager
from shifa.core.crashguard import (
    CrashGuard,
    clear_crash_marker,
    install_crash_guard,
    is_safe_mode_recommended,
    shutdown_guard,
)
from shifa.core.database import Database
from shifa.core.exceptions import BackupError, RestoreError
from shifa.core.migrations import migrate
from shifa.security.crypto import FieldCipher, generate_key

# ---------------------------------------------------------------------------
# autosave
# ---------------------------------------------------------------------------


def test_mark_dirty_then_flush_writes_the_journal(tmp_path):
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.mark_dirty("patients", 7, {"first_name": "Ahmed"})
    manager.mark_dirty("invoices", 12, {"notes": "half typed"})
    assert manager.pending_count() == 2
    assert manager.flush() == 2
    # Flushing persists the journal but the edit is still unsaved, so it stays
    # pending until the record is really committed and clear() is called.
    assert manager.pending_count() == 2
    assert manager.pending_recovery()          # it reached disk
    manager.clear("patients", 7)
    assert manager.pending_count() == 1


def test_remarking_the_same_record_replaces_it(tmp_path):
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.mark_dirty("patients", 7, {"first_name": "Ahmed"})
    manager.mark_dirty("patients", 7, {"first_name": "Ahmed Khan"})
    assert manager.pending_count() == 1
    manager.flush()
    pending = manager.pending_recovery()
    assert len(pending) == 1
    assert pending[0].payload["first_name"] == "Ahmed Khan"


def test_recovery_survives_a_restart(tmp_path):
    directory = tmp_path / "autosave"
    first = AutoSaveManager(directory, interval_sec=1)
    first.mark_dirty("patients", 42, {"first_name": "Zainab"})
    first.flush()

    # A new manager on the same directory sees the unfinished record.
    second = AutoSaveManager(directory, interval_sec=1)
    pending = second.pending_recovery()
    assert len(pending) == 1
    assert pending[0].entity == "patients"
    assert pending[0].entity_id == "42"


def test_restore_returns_the_saved_payload(tmp_path):
    directory = tmp_path / "autosave"
    manager = AutoSaveManager(directory, interval_sec=1)
    manager.mark_dirty("patients", 5, {"first_name": "Ali"})
    manager.flush()
    record = manager.pending_recovery()[0]
    assert manager.restore(record) == {"first_name": "Ali"}
    assert manager.pending_recovery() == []


def test_discard_throws_the_record_away(tmp_path):
    directory = tmp_path / "autosave"
    manager = AutoSaveManager(directory, interval_sec=1)
    manager.mark_dirty("patients", 5, {"first_name": "Ali"})
    manager.flush()
    manager.discard(manager.pending_recovery()[0])
    assert manager.pending_recovery() == []


def test_generations_are_pruned(tmp_path):
    directory = tmp_path / "autosave"
    manager = AutoSaveManager(directory, interval_sec=1, keep_generations=3)
    for generation in range(6):
        manager.mark_dirty("patients", generation, {"n": generation})
        manager.flush()
    # keep_generations bounds the retained history of a single record, not the
    # number of distinct records, so six different patients keep six files.
    assert len(list(directory.glob("*.json"))) == 6
    same = AutoSaveManager(tmp_path / "autosave2", interval_sec=1,
                           keep_generations=3)
    for _ in range(6):
        same.mark_dirty("patients", 1, {"n": 1})
        same.flush()
    assert len(list((tmp_path / "autosave2").glob("patients-1*.json"))) <= 3


def test_clear_removes_a_saved_record(tmp_path):
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.mark_dirty("patients", 5, {"first_name": "Ali"})
    manager.flush()
    manager.clear("patients", 5)
    assert manager.pending_count() == 0
    assert manager.pending_recovery() == []


def test_purge_recovered_is_a_noop_when_empty(tmp_path):
    directory = tmp_path / "autosave"
    manager = AutoSaveManager(directory, interval_sec=1)
    manager.mark_dirty("patients", 1, {"a": 1})
    manager.flush()
    manager.discard(manager.pending_recovery()[0])
    assert manager.pending_recovery() == []
    assert manager.purge_recovered() == 0


def test_a_disabled_manager_is_inert(tmp_path):
    """``enabled=False`` turns the journal off entirely."""
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1, enabled=False)
    manager.mark_dirty("patients", 1, {"a": 1})
    assert manager.pending_count() == 0
    assert manager.flush() == 0
    assert manager.describe()["enabled"] is False


def test_stats_and_health(tmp_path):
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.mark_dirty("patients", 1, {"a": 1})
    manager.flush()
    stats = manager.stats()
    assert stats.flushes >= 1
    assert stats.failures == 0
    assert manager.last_error == ""
    manager.raise_if_unhealthy()          # must not raise
    assert manager.describe()["interval_sec"] == 1


def test_timer_thread_flushes_on_its_own(tmp_path):
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.start()
    try:
        manager.mark_dirty("patients", 3, {"first_name": "Bilal"})
        deadline = time.monotonic() + 6
        while not manager.pending_recovery() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert manager.pending_recovery()       # the timer wrote the journal
        assert manager.stats().flushes >= 1
    finally:
        assert manager.stop() >= 0


def test_an_odd_payload_does_not_break_the_edit(tmp_path):
    """Autosave must never raise into the form the user is typing in."""
    manager = AutoSaveManager(tmp_path / "autosave", interval_sec=1)
    manager.mark_dirty("patients", 1, {"a": object(), "when": date(2026, 8, 31)})
    assert manager.pending_count() == 1
    manager.flush()                        # must not raise
    assert manager.last_error == ""        # objects fall back to str()
    saved = {r.entity_id: r for r in manager.pending_recovery()}["1"]
    assert "object object" in saved.payload["a"]
    assert saved.payload["when"] == "2026-08-31"


# ---------------------------------------------------------------------------
# backup
# ---------------------------------------------------------------------------


@pytest.fixture
def source_db(tmp_path: Path) -> Path:
    path = tmp_path / "clinic.sqlite"
    db = Database(path)
    migrate(db.connection)
    db.insert("roles", {"key": "test", "name": "Test"})
    db.close()
    return path


def test_backup_round_trip_plain(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")
    assert info.filename
    assert info.size_bytes > 0
    assert info.path.exists()
    assert info.verified is True
    assert manager.latest().filename == info.filename
    assert manager.list()


def test_encrypted_backup_is_not_readable_as_sqlite(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups",
                            cipher=FieldCipher(generate_key()), encrypt=True)
    info = manager.create(kind="full", trigger="test")
    raw = info.path.read_bytes()
    assert b"SQLite format 3" not in raw
    assert raw.startswith(b"SHIFAENC1")
    assert manager.verify(info)["ok"] is True


def test_the_wrong_key_cannot_open_a_backup(tmp_path, source_db):
    directory = tmp_path / "backups"
    manager = BackupManager(source_db, directory, cipher=FieldCipher(generate_key()),
                            encrypt=True)
    info = manager.create(kind="full", trigger="test")

    stranger = BackupManager(source_db, directory, cipher=FieldCipher(generate_key()),
                             encrypt=True)
    assert stranger.verify(info)["ok"] is False


def test_verify_detects_a_corrupt_archive(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")
    data = bytearray(info.path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    info.path.write_bytes(bytes(data))
    result = manager.verify(info)
    assert result["ok"] is False
    assert result["error"]


def test_restore_brings_the_data_back(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")

    source_db.write_bytes(b"not a database at all")     # wreck the live file
    result = manager.restore(info.path)
    assert result["previous_file"]          # the wrecked file was kept aside
    # A safety backup of an unreadable database is impossible; the damaged file
    # is kept aside instead so nothing is destroyed.
    assert result["safety_backup_error"]

    connection = sqlite3.connect(source_db)
    try:
        rows = connection.execute("SELECT key FROM roles").fetchall()
    finally:
        connection.close()
    assert ("test",) in rows


def test_restore_refuses_a_bad_archive(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")
    info.path.write_bytes(b"garbage")
    with pytest.raises(RestoreError):
        manager.restore(info.path)


def test_secondary_directory_gets_a_copy(tmp_path, source_db):
    secondary = tmp_path / "offsite"
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False,
                            secondary_dir=secondary)
    info = manager.create(kind="full", trigger="test")
    assert (secondary / info.filename).exists()


def test_retention_prunes_old_backups(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False,
                            keep_daily=2, keep_weekly=1, keep_monthly=1)
    for index in range(6):
        info = manager.create(kind="full", trigger="test")
        stamp = time.time() - (index + 1) * 86400       # age the archive
        os.utime(info.path, (stamp, stamp))
    manager.create(kind="full", trigger="test")
    assert len(manager.list()) <= 6


def test_missing_source_is_reported(tmp_path):
    manager = BackupManager(tmp_path / "absent.sqlite", tmp_path / "backups",
                            encrypt=False)
    with pytest.raises(BackupError):
        manager.create(kind="full", trigger="test")


def test_due_for_backup_respects_the_interval(tmp_path, source_db):
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    assert manager.due_for_backup(60) is True           # nothing backed up yet
    manager.create(kind="full", trigger="test")
    assert manager.due_for_backup(60) is False          # just did it


def test_history_and_manifest(tmp_path, source_db):
    db = Database(source_db)
    try:
        manager = BackupManager(source_db, tmp_path / "backups", encrypt=False, db=db)
        manager.create(kind="full", trigger="test")
        assert manager.history()          # recorded in the backups table
        manifest = manager.export_manifest(tmp_path / "manifest.json")
        assert manifest.exists()
        assert json.loads(manifest.read_text("utf-8"))
    finally:
        db.close()


def test_listing_finds_archives_without_the_database(tmp_path, source_db):
    """A wrecked database must not stop the archives being listed."""
    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    manager.create(kind="full", trigger="test")
    source_db.write_bytes(b"wrecked")
    assert manager.list()


# ---------------------------------------------------------------------------
# crash guard
# ---------------------------------------------------------------------------


@pytest.fixture
def guard(tmp_path):
    instance = CrashGuard(tmp_path / "reports", marker_file=tmp_path / "crash.marker",
                          log_dir=tmp_path / "logs", enable_faulthandler=False)
    instance.install()
    yield instance
    instance.uninstall()


def test_crash_guard_writes_a_report(guard):
    report = guard.record("synthetic failure", RuntimeError,
                          RuntimeError("synthetic failure"), None)
    assert report.reason == "synthetic failure"
    assert report.path.exists()

    payload = json.loads(report.path.read_text("utf-8"))
    assert payload["exception"]["type"] == "RuntimeError"
    assert payload["app_version"]
    assert payload["python"]
    assert payload["platform"]


def test_recent_reports_lists_newest_first(guard):
    guard.record("first")
    guard.record("second")
    reports = guard.recent_reports()
    assert len(reports) == 2
    assert reports[0]["reason"] == "second"
    assert reports[1]["reason"] == "first"


def test_crash_state_counts_failures(guard):
    assert guard.crash_state()["crashes"] == 0
    guard.record("boom")
    state = guard.crash_state()
    assert state["crashes"] == 1
    assert state["last_at"]


def test_repeated_crashes_recommend_safe_mode(guard):
    assert is_safe_mode_recommended(guard) is False
    for _ in range(5):
        guard.record("boom")
    assert is_safe_mode_recommended(guard) is True


def test_clearing_the_marker_resets_the_counter(guard):
    guard.record("boom")
    clear_crash_marker(guard)
    assert is_safe_mode_recommended(guard) is False


def test_environment_snapshot_is_scrubbed(tmp_path):
    instance = CrashGuard(
        tmp_path / "reports", marker_file=tmp_path / "crash.marker",
        env_snapshot=lambda: {"password": "hunter2", "phone_enc": "03001234567",
                              "os_name": "Linux"},
        enable_faulthandler=False)
    instance.install()
    try:
        blob = instance.record("boom").path.read_text("utf-8")
        assert "hunter2" not in blob
        assert "03001234567" not in blob
        assert "Linux" in blob            # non-sensitive detail is kept
    finally:
        instance.uninstall()


def test_a_failing_probe_does_not_prevent_the_report(tmp_path):
    def explode():
        raise RuntimeError("probe failed")

    instance = CrashGuard(tmp_path / "reports", marker_file=tmp_path / "crash.marker",
                          env_snapshot=explode, enable_faulthandler=False)
    instance.install()
    try:
        report = instance.record("boom")
        assert json.loads(report.path.read_text("utf-8"))["environment"] == {
            "error": "environment probe failed"}
    finally:
        instance.uninstall()


def test_install_crash_guard_is_idempotent(tmp_path):
    instance = CrashGuard(tmp_path / "reports", marker_file=tmp_path / "crash.marker",
                          enable_faulthandler=False)
    try:
        assert install_crash_guard(instance) is instance
        assert install_crash_guard(instance) is instance
    finally:
        shutdown_guard()


# ---------------------------------------------------------------------------
# regression: verify_backup_file() used to raise NameError on every call
# ---------------------------------------------------------------------------


def test_verify_backup_file_reads_a_real_archive(tmp_path, source_db):
    from shifa.core.backup import verify_backup_file

    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")
    result = verify_backup_file(info.path, expected_sha256=info.sha256)
    assert result["ok"] is True
    assert result["integrity"] == "ok"
    assert result["tables"] >= 40
    assert result["schema_version"] == 1


def test_verify_backup_file_reports_each_failure_mode(tmp_path, source_db):
    from shifa.core.backup import verify_backup_file

    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")

    assert verify_backup_file(tmp_path / "absent.bak")["error"] == "file missing"
    assert verify_backup_file(info.path, expected_sha256="0" * 64)[
        "error"] == "checksum mismatch"

    info.path.write_bytes(b"garbage")
    assert verify_backup_file(info.path)["ok"] is False


def test_verify_backup_file_leaves_no_scratch_file_behind(tmp_path, source_db):
    from shifa.core.backup import verify_backup_file

    manager = BackupManager(source_db, tmp_path / "backups", encrypt=False)
    info = manager.create(kind="full", trigger="test")
    verify_backup_file(info.path)
    assert not list((tmp_path / "backups").glob(".verify-*"))
