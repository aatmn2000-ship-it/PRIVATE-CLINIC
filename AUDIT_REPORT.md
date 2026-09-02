# Clinic Management System - Audit Report

Generated 2026-09-02 20:03 UTC on Linux-6.1.158+-x86_64-with-glibc2.36

**Overall: WARN** - 6 passed, 2 warnings, 0 failed, 0 skipped.

## Summary

| Check | Status | Result | Time |
| --- | --- | --- | --- |
| environment | PASS | Python 3.11.2 \| SQLite 3.40.1 \| PySide6 6.11.2 \| cryptography 50.0.1 | 0.06s |
| schema | PASS | 49 tables, 49 indexes, 8 triggers, schema v1, wal journal | 0.09s |
| boot | PASS | 266.2 ms cold start (budget 2500 ms), tier=modest | 0.21s |
| structure | PASS | 17125 LOC \| 13 lazy modules \| 5 packages \| 13 UI modules | 0.06s |
| resilience | PASS | backup verify/restore, autosave journal and crash guard all round-trip | 0.14s |
| tests | PASS | 445 passed in 92.78s (0:01:32), 75.9% coverage | 93.59s |
| lint | WARN | 255 finding(s) | 0.07s |
| security | WARN | 14307 LOC scanned \| HIGH 0, MEDIUM 25, LOW 48 | 1.85s |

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

266.2 ms cold start (budget 2500 ms), tier=modest

| Metric | Value |
| --- | --- |
| timings | environment=12.6, logging=0.0, crash_guard=55.7, database=44.3, services=12.8, resilience=5.4, scheduler=0.0, network=0.0, total=135.4 |
| total_ms | 266.2 |
| first_run | True |
| safe_mode | False |
| tier | modest |
| budget_ms | 2500.0 |

### structure - PASS

17125 LOC \| 13 lazy modules \| 5 packages \| 13 UI modules

| Metric | Value |
| --- | --- |
| ui_modules | 13 |
| registry_modules | 13 |
| packages | core, net, security, services, ui |
| empty_dirs | - |
| loc | 17125 |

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

445 passed in 92.78s (0:01:32), 75.9% coverage

| Metric | Value |
| --- | --- |
| coverage_pct | 75.9 |
| passed | 445 |
| failed | 0 |
| errors | 0 |

### lint - WARN

255 finding(s)

| Metric | Value |
| --- | --- |
| total | 255 |
| by_rule | ARG001=58, ARG005=41, SIM105=34, S608=20, S110=20, RUF001=10, PT018=9, T201=8, PTH105=5, PT006=4, B017=3, SIM102=3, SIM118=3, PT011=3, RUF046=3, RUF100=3, RUF005=2, UP017=2, S104=2, PTH109=2 |

### security - WARN

14307 LOC scanned \| HIGH 0, MEDIUM 25, LOW 48

| Metric | Value |
| --- | --- |
| by_severity | LOW=48, MEDIUM=25 |
| loc | 14307 |
| nosec | 0 |
