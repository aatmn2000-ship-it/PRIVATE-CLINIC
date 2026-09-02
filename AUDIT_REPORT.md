# Clinic Management System - Audit Report

Generated 2026-09-02 20:53 UTC on Linux-6.1.158+-x86_64-with-glibc2.36

**Overall: WARN** - 6 passed, 2 warnings, 0 failed, 0 skipped.

## Summary

| Check | Status | Result | Time |
| --- | --- | --- | --- |
| environment | PASS | Python 3.11.2 \| SQLite 3.40.1 \| PySide6 6.11.2 \| cryptography 50.0.1 | 0.07s |
| schema | PASS | 49 tables, 49 indexes, 8 triggers, schema v1, wal journal | 0.08s |
| boot | PASS | 262.8 ms cold start (budget 2500 ms), tier=modest | 0.21s |
| structure | PASS | 17211 LOC \| 13 lazy modules \| 5 packages \| 13 UI modules | 0.05s |
| resilience | PASS | backup verify/restore, autosave journal and crash guard all round-trip | 0.13s |
| tests | PASS | 454 passed in 99.57s (0:01:39), 77.0% coverage | 100.34s |
| lint | WARN | 262 finding(s) | 0.06s |
| security | WARN | 14376 LOC scanned \| HIGH 0, MEDIUM 25, LOW 49 | 1.85s |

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

262.8 ms cold start (budget 2500 ms), tier=modest

| Metric | Value |
| --- | --- |
| timings | environment=11.1, logging=0.0, crash_guard=60.3, database=40.5, services=11.9, resilience=5.4, scheduler=0.0, network=0.0, total=133.6 |
| total_ms | 262.8 |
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

454 passed in 99.57s (0:01:39), 77.0% coverage

| Metric | Value |
| --- | --- |
| coverage_pct | 77.0 |
| passed | 454 |
| failed | 0 |
| errors | 0 |

### lint - WARN

262 finding(s)

| Metric | Value |
| --- | --- |
| total | 262 |
| by_rule | ARG001=60, ARG005=45, SIM105=34, S608=20, S110=20, RUF001=10, PT018=9, T201=8, PTH105=5, PT006=4, B017=3, SIM102=3, SIM118=3, PT011=3, S112=3, RUF046=3, RUF100=3, RUF005=2, UP017=2, S104=2 |

### security - WARN

14376 LOC scanned \| HIGH 0, MEDIUM 25, LOW 49

| Metric | Value |
| --- | --- |
| by_severity | LOW=49, MEDIUM=25 |
| loc | 14376 |
| nosec | 0 |
