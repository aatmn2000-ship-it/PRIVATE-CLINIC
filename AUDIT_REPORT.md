# Clinic Management System - Audit Report

Generated 2026-09-02 22:03 UTC on Linux-6.1.158+-x86_64-with-glibc2.36

**Overall: WARN** - 6 passed, 2 warnings, 0 failed, 0 skipped.

## Summary

| Check | Status | Result | Time |
| --- | --- | --- | --- |
| environment | PASS | Python 3.11.2 \| SQLite 3.40.1 \| PySide6 6.11.2 \| cryptography 50.0.1 | 0.06s |
| schema | PASS | 49 tables, 49 indexes, 8 triggers, schema v1, wal journal | 0.09s |
| boot | PASS | 269.6 ms cold start (budget 2500 ms), tier=modest | 0.22s |
| structure | PASS | 17211 LOC \| 13 lazy modules \| 5 packages \| 13 UI modules | 0.06s |
| resilience | PASS | backup verify/restore, autosave journal and crash guard all round-trip | 0.15s |
| tests | PASS | 455 passed in 108.32s (0:01:48), 79.9% coverage | 109.21s |
| lint | WARN | 266 finding(s) | 0.08s |
| security | WARN | 14376 LOC scanned \| HIGH 0, MEDIUM 25, LOW 49 | 2.21s |

## Detail

### environment - PASS

Python 3.11.2 \| SQLite 3.40.1 \| PySide6 6.11.2 \| cryptography 50.0.1

| Metric | Value |
| --- | --- |
| python | 3.11.2 |
| platform | Linux-6.1.158+-x86_64-with-glibc2.36 |
| sqlite | 3.40.1 |
| cpus | 2 |
| PySide6 | 6.11.2 |
| cryptography | 50.0.1 |
| psutil | 7.2.2 |

### schema - PASS

49 tables, 49 indexes, 8 triggers, schema v1, wal journal

| Metric | Value |
| --- | --- |
| objects | 106 |
| tables | 49 |
| indexes | 49 |
| triggers | 8 |
| foreign_keys_pragma | 1 |
| journal_mode | wal |
| schema_version | 1 |
| fk_violations | 0 |
| integrity | ok |

### boot - PASS

269.6 ms cold start (budget 2500 ms), tier=modest

| Metric | Value |
| --- | --- |
| timings | environment=12.7, logging=0.0, crash_guard=57.7, database=42.9, services=13.3, resilience=5.8, scheduler=0.0, network=0.0, total=137.2 |
| total_ms | 269.6 |
| first_run | True |
| safe_mode | False |
| tier | modest |
| budget_ms | 2500.0 |

### structure - PASS

17211 LOC \| 13 lazy modules \| 5 packages \| 13 UI modules

| Metric | Value |
| --- | --- |
| ui_modules | 13 |
| registry_modules | 13 |
| packages | core, net, security, services, ui |
| empty_dirs | - |
| loc | 17211 |

### resilience - PASS

backup verify/restore, autosave journal and crash guard all round-trip

| Metric | Value |
| --- | --- |
| backup_ok | True |
| standalone_ok | True |
| restored_from | True |
| journal_cleared | True |
| crash_reports | 1 |

### tests - PASS

455 passed in 108.32s (0:01:48), 79.9% coverage

| Metric | Value |
| --- | --- |
| coverage_pct | 79.9 |
| passed | 455 |
| failed | 0 |
| errors | 0 |

### lint - WARN

266 finding(s)

| Metric | Value |
| --- | --- |
| total | 266 |
| by_rule | ARG001=63, ARG005=46, SIM105=34, S608=20, S110=20, RUF001=10, PT018=9, T201=8, PTH105=5, PT006=4, B017=3, SIM102=3, SIM118=3, PT011=3, S112=3, RUF046=3, RUF100=3, RUF005=2, UP017=2, S104=2 |

### security - WARN

14376 LOC scanned \| HIGH 0, MEDIUM 25, LOW 49

| Metric | Value |
| --- | --- |
| by_severity | LOW=49, MEDIUM=25 |
| loc | 14376 |
| nosec | 0 |
