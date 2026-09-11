# Shifa Clinic Suite

**Version 1.0.0 (2026.08.31) · codename *Chinar* · schema v1**

A standalone, offline-first desktop clinic-management system for a private
practice in Pakistan. Built for **Dr. Noor Faraz Afridi**'s clinic, and usable
on a single PC or across a small LAN with one server and several workstations.

No cloud, no subscription, no telemetry. Patient data never leaves the building.

> **Just want to install and use it?** This file is the engineering overview.
> For step-by-step instructions see **[docs/INSTALL.md](docs/INSTALL.md)**
> (installation, LAN setup, configuration, uninstall) and
> **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)** (day-to-day use for clinic
> staff).

---

## Contents

- [Installation and user guides](docs/) — start here if you are setting the clinic up
- [Why this stack](#why-this-stack)
- [Install](#install)
- [Running it](#running-it)
- [First run](#first-run)
- [Modules](#modules)
- [How it stays fast](#how-it-stays-fast)
- [Data safety](#data-safety)
- [Security](#security)
- [Bilingual: English and اردو](#bilingual-english-and-اردو)
- [Networking and auto-discovery](#networking-and-auto-discovery)
- [Project layout](#project-layout)
- [Testing and auditing](#testing-and-auditing)
- [Current status](#current-status)

---

## Why this stack

| Choice | Reason |
| --- | --- |
| **Python 3.11** | Fast to develop, and 3.11 is measurably faster than 3.10. |
| **PySide6 (Qt 6)** | Native desktop toolkit. Cold start is ~250 ms — an Electron equivalent ships a browser and starts in seconds. |
| **SQLite (WAL)** | A single self-contained file. No server to install, patch, or keep running on a clinic PC. |
| **cryptography** | AES-256-GCM for field encryption and backups, X.509 for LAN mutual TLS. |

The whole application is one file-backed database plus a vault directory.
Copying the data folder *is* the backup.

---

## Install

**Deploying to clinic laptops?** Use the one-file offline installer —
`release/ShifaClinicSuite-<version>-Offline-Setup.exe` — which bundles
Python, Qt and every dependency: no internet, no Python and no admin
rights are needed on the target machine. See
[docs/INSTALL.md](docs/INSTALL.md) (Option A) and
[packaging/windows/README.md](packaging/windows/README.md).

For development, requires **Python 3.11+**.

```bash
git clone <this repository>
cd PRIVATE-CLINIC

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements.txt    # runtime
pip install -r requirements-dev.txt  # tests, lint, security scanning
```

Runtime dependencies are deliberately short:

```
PySide6-Essentials>=6.6,<7.0
cryptography>=41.0
psutil>=5.9
```

---

## Running it

```bash
python run.py                 # normal start-up
python run.py --report        # print start-up timings, no window
python run.py --safe-mode     # skip optional modules and the LAN server
python run.py --offline       # do not advertise or browse the LAN
python run.py --demo          # seed demo data on a first-run install
python run.py --no-splash     # skip the splash screen
```

`--safe-mode` is the recovery hatch: if the application crashes repeatedly it
will suggest it on its own, bringing up only the core modules so you can still
reach your patients and take a backup.

---

## First run

On the very first start the application creates its data directory, applies the
schema, and walks you through setting up the owner account.

The seeded owner is **Dr. Noor Faraz Afridi**. Choose a strong password when
prompted — the same passphrase derives the encryption key for the database
vault, so it cannot be recovered if lost. Write it down and keep it somewhere
safe.

Data is stored under your platform's standard application-data location, with
logs, backups, crash reports and the key vault in clearly named sibling
directories.

---

## Modules

Thirteen modules cover the whole clinic. Each is loaded on demand — see
[How it stays fast](#how-it-stays-fast).

| Module | Shortcut | Group |
| --- | --- | --- |
| Dashboard | — | overview |
| Patients | `Ctrl+1` | clinical |
| Appointments | `Ctrl+2` | clinical |
| Consultation | `Ctrl+3` | clinical |
| Billing | `Ctrl+4` | finance |
| Pharmacy | `Ctrl+5` | operations |
| Laboratory | — | operations |
| Accounts | — | finance |
| Staff & Payroll | — | operations |
| Reports | — | overview |
| Audit Trail | — | system |
| Backup & Recovery | — | system |
| Settings | — | system |

What each one does:

- **Patients** — registration, encrypted CNIC/contact details, full-text
  search, duplicate detection, document attachments, archiving and merging.
- **Appointments** — booking, rescheduling, and the OPD queue
  (`booked → checked_in → in_consultation → completed`) with token numbers.
- **Consultation** — encounters, diagnoses, vitals, encrypted clinical notes,
  prescriptions.
- **Billing** — invoices in PKR, discounts and tax, payments, refunds, voids.
  All money is stored as **integer paisa**, so there are no floating-point
  rounding errors on anybody's bill.
- **Pharmacy** — products, batches with expiry dates, purchase orders,
  **FEFO dispensing** (first-expired-first-out, so short-dated stock is used
  before it is wasted), low-stock and expiry alerts, stock adjustments.
- **Laboratory** — test orders, reference ranges, results with automatic
  abnormal flagging.
- **Accounts** — chart of accounts, double-entry ledger, expenses, income
  statement.
- **Staff & Payroll** — staff records, salaries, allowances, payroll runs.
- **Reports** — nine reports (daily summary, revenue, income statement,
  patients, top diagnoses, stock, outstanding, staff performance, audit
  summary) with CSV export.
- **Audit Trail** — every privileged action, append-only and tamper-evident.
- **Backup & Recovery** — encrypted backups with verification and safe restore.
- **Settings** — clinic details, users and roles, LAN, security, appearance.

---

## How it stays fast

The application **does not load everything at once**. A lazy module registry
imports a module the first time you open it and keeps only the two most recent
ones warm; older ones are unloaded and their memory reclaimed.

- Cold start to a usable window: **~250 ms** (budget: 2500 ms).
- Opening a module for the first time costs one import; reopening a warm one is
  instant.
- The environment is probed at start-up and the connection pool, cache size and
  autosave interval are tuned to the machine's tier.

The audit measures this on every run and fails the check if it regresses.

---

## Data safety

This is a clinic; losing a patient record is not an acceptable failure mode.

- **Autosave every few seconds.** In-flight edits are journaled continuously and
  survive a crash or a power cut. On restart the application offers to recover
  them rather than silently discarding them. Every field editor reports user
  edits (each widget kind has its own change signal), which starts the periodic
  journal write; loading or clearing a record is suppressed so it does not
  count as an edit. A successful save or delete retires the draft, so recovery
  never offers a record that is already stored or was deliberately removed -
  while a *rejected* save keeps it, so nothing is lost. On start-up the
  recovery prompt puts the draft back into the right module's form - the
  journal stores a *service* name, which is mapped to the module that owns it
  (`products` → Pharmacy, `invoices` → Billing, `encounters` → Consultations,
  `expenses` → Accounts) rather than being compared against module ids.
- **Encrypted backups.** Backups are gzip-compressed and AES-GCM encrypted, with
  a SHA-256 checksum. `verify` re-opens an archive and confirms it is a valid,
  intact database *before* you rely on it.
- **Housekeeping that actually runs.** A background scheduler drives scheduled
  backups, stock-expiry sweeps, autosave pruning, stale-session cleanup and
  audit pruning. Each job becomes due one interval after registration; a job
  that has never run is tracked from the moment it was added, so it cannot sit
  waiting on a timestamp only a successful run would ever write.
- **Safe restore.** Restoring always takes a safety backup of the current
  database first, so a restore can itself be undone.
- **Crash guard.** Unhandled exceptions are captured with a redacted environment
  snapshot and a log tail. Repeated crashes trigger a safe-mode recommendation.
- **Local time, consistently.** Timestamps are stored as ISO-8601 in
  `Asia/Karachi`, and every date filter uses `date(substr(col,1,10))` rather
  than bare `date(col)`. SQLite normalises an `+05:00` offset to UTC, so the
  bare form filed every record created between midnight and 5am on the
  previous day — the daily summary read zero new patients each morning.
- **Logging with redaction.** Rotating logs cover every subsystem, and
  identifiable patient columns are redacted from log output.

---

## Security

- **Field-level encryption.** CNIC, phone numbers, addresses, emergency
  contacts, clinical notes and bank details are encrypted with AES-256-GCM. The
  key lives in a separate key vault, and every ciphertext is bound to its row so
  values cannot be swapped between records.
- **Passwords.** scrypt hashing (N=2¹⁴, r=8, p=1) with a 32-byte salt, plus
  strength checking, lockout after repeated failures and idle session timeout.
- **Idle lock that actually locks.** An application-level event filter records
  the last genuine keystroke, click or scroll, and the 15-second heartbeat
  only resets the idle clock when one happened. A timer that touched the
  session unconditionally would reset the clock itself, so an unattended
  workstation would stay unlocked forever.
- **Role-based access control.** **76 permissions** across **8 built-in roles**
  (`owner`, `admin`, `doctor`, `receptionist`, `pharmacist`, `lab`,
  `accountant`, `auditor`). Every service call checks a permission before it
  touches data.
- **Audit trail.** Logins, deletions, refunds, permission changes and backups
  are all recorded with actor, time and detail.
- **Static analysis.** The audit runs Bandit over the source on every check.

---

## Bilingual: English and اردو

The interface is fully bilingual with a runtime language toggle — no restart
needed. The toggle sits at the bottom of the navigation rail and offers the
*other* language, so it always reads as an action (اردو / English).

- Switching to **Urdu** flips the entire layout to **right-to-left** and swaps in
  a Nastaliq font stack (Noto Nastaliq Urdu → Jameel Noori Nastaleeq → Nafees
  Nastaleeq → Noto Naskh Arabic), so Urdu renders properly instead of as
  disconnected glyphs. The direction is set once on the main window, so it
  propagates to every child — including modules loaded after the switch.
- Qt does not re-read a catalogue on its own, so switching also re-applies every
  catalogue-driven string in the shell (title, brand, group headings, module
  buttons, status bar) and the choice is written to `config/settings.json`.
- **83 translation keys** in each catalogue, both complete (zero missing in
  English and Urdu) and matched on placeholders. A test parses the `ui/`
  source for every `tr()` lookup — including the interpolated `nav.{group}`
  keys — and fails if any key is absent from either language, so the
  interface can never fall back to showing a raw dotted key name.
- English is the source of truth; an untranslated key falls back to English
  rather than showing a placeholder.

---

## Networking and auto-discovery

Designed for one server PC plus workstation clients, and equally happy running
alone on a single machine.

- **Auto-discovery.** The server broadcasts a UDP beacon to
  `239.255.77.88:8771`; workstations listen and list it automatically. No IP
  addresses to configure or remember.
- **Pairing.** A workstation pairs using a short code shown on the server. Codes
  are single-use and expire quickly.
- **Mutual TLS.** Connections require a client certificate issued by the
  clinic's own CA, with certificate pinning. An unknown machine on the network
  cannot talk to the server.
- **Certificate pinning, enforced on every call.** At pairing, the workstation
  verifies that the TLS certificate the server *presents* is the one its
  beacon *advertised*, and cross-checks it against the certificate the pairing
  response carries; only then is the verified fingerprint pinned and stored.
  Every subsequent call re-verifies the presented certificate against that
  pin, so a machine that appears later with a different (even CA-valid)
  certificate is refused outright. The final operator step — comparing the
  beacon's fingerprint with the number shown on the server screen — remains
  the human safeguard; the client can detect any mismatch from that moment
  on.
- **Transport.** JSON messages over the application port (8770), with a size cap
  and per-IP rate limiting.
- **Works standalone.** With `--offline`, or simply with no other machines
  present, everything runs locally and nothing is advertised.

---

## Building a standalone executable

```bash
pip install pyinstaller
pyinstaller packaging/shifa.spec --noconfirm
```

The build lands in `dist/Shifa Clinic Suite/`. Ship that whole folder — the
launcher is `ShifaClinicSuite` (`ShifaClinicSuite.exe` on Windows).

The spec is written for this application rather than being generic:

- **`--onedir`, not `--onefile`.** One-file extracts the whole Qt runtime to a
  temp directory on every launch, which would undo the fast start-up.
- **SQL migrations are bundled as data.** The migration loader falls back to
  `importlib.resources` when the directory is not on disk, which is exactly the
  frozen case.
- **The 13 lazily loaded UI modules are listed as hidden imports.** They are
  imported through the module registry rather than by a literal `import`, so
  PyInstaller's analyser cannot see them on its own.
- **Unused Qt modules are excluded** (WebEngine, 3D, Multimedia, Bluetooth,
  Serial, Positioning) — smaller bundle, less attack surface.
- **No UPX.** Compressed Qt DLLs are a common antivirus false positive on
  Windows, which matters on a clinic PC.

The version string in the spec is read from `shifa/version.py`, so it can never
drift from what the application reports at run time.

---

## Project layout

```
run.py                     launcher and CLI
scripts/audit.py           the full audit (see below)
packaging/shifa.spec       PyInstaller build for a standalone executable
src/shifa/
  bootstrap.py             start-up sequencing and timings
  config.py                settings, paths, per-machine tuning
  environment.py           OS/CPU/RAM/locale/theme probing
  constants.py             policy values (crypto params, ports, clinic identity)
  core/
    database.py            connection pool, transactions, WAL
    migrations/            versioned SQL migrations
    autosave.py            in-flight edit journal and recovery
    backup.py              encrypted backup, verify, restore
    crashguard.py          crash capture, safe-mode detection
    lazy.py                the lazy module registry
    scheduler.py           background jobs
  security/
    crypto.py keyvault.py  AES-256-GCM, key storage
    passwords.py           scrypt hashing, strength checks
    rbac.py                76 permissions, 8 roles
    audit.py session.py    audit trail, sessions and lockout
  services/                one service per domain (patients, billing, ...)
  net/                     discovery, protocol, mutual-TLS server and client
  ui/
    shell.py               main window, navigation, language toggle
    i18n.py theme.py       translations, light/dark themes
    widgets/               reusable cards, forms, record tables
    modules/               the 13 lazily loaded modules
tests/                     454 tests
```

---

## Testing and auditing

```bash
# full audit: environment, schema, boot timing, structure,
# resilience round-trip, tests+coverage, lint, security
python scripts/audit.py

python scripts/audit.py --no-tests     # everything except the test suite
python scripts/audit.py --json         # machine-readable summary
python scripts/audit.py --fail-on any  # non-zero exit on any warning too

# the pieces individually
python -m pytest tests -q
python -m ruff check src tests
python -m bandit -q -r src
```

`scripts/audit.py` writes **`AUDIT_REPORT.md`**. Each check is independent: a
missing tool degrades that one check to `SKIP` instead of aborting the run, so a
partial environment still produces a useful report.

What it verifies:

| Check | Verifies |
| --- | --- |
| `environment` | interpreter, Qt, SQLite and cryptography versions |
| `schema` | migrations apply; FK pragma on; integrity check clean |
| `boot` | cold-start time against the 2500 ms budget |
| `structure` | LOC, module registry, and that `__all__` advertises nothing that does not exist |
| `resilience` | a real backup → verify → restore round-trip, autosave journal and crash guard |
| `tests` | the suite, with coverage |
| `lint` | ruff, failing on correctness rules (`F8xx`, `E9xx`) |
| `security` | Bandit severity counts |

---

## Current status

Latest audit run:

```
environment   PASS  Python 3.11.2 | SQLite 3.40.1 | PySide6 6.11.2 | cryptography 50.0.1
schema        PASS  49 tables, 49 indexes, 8 triggers, schema v1, wal journal
boot          PASS  262.8 ms cold start (budget 2500 ms), tier=modest
structure     PASS  17211 LOC | 13 lazy modules | 5 packages | 13 UI modules
resilience    PASS  backup verify/restore, autosave journal and crash guard all round-trip
tests         PASS  454 passed in 99.57s (0:01:39), 77.0% coverage
lint          WARN  262 finding(s)
security      WARN  14376 LOC scanned | HIGH 0, MEDIUM 25, LOW 49

OVERALL: WARN
```

- **454 tests pass**; 77.0% statement coverage.
- **No high-severity security findings.** All 25 medium findings are known and
  accepted for this design: `B608` ×20 (SQL strings assembled near a literal,
  every one parameterised), `B310` ×3 (`urllib` URL opens, all to a configured
  LAN host), `B104` ×2 (`0.0.0.0` binds, required for LAN auto-discovery).
- The 262 lint findings are **all style-level** — the largest groups are
  `SIM105` ×34, `ARG005` ×30, `S608`/`S110`/`ARG001` ×20 each. Every
  **correctness** rule is clean: `ruff check --select F,E9` reports
  *All checks passed!*
- Coverage is strongest in the business logic — `services/reports.py` is at 98%,
  and the core, security and service layers are all well covered.
- All 13 UI modules are walked through their full lifecycle (build → activate →
  deactivate → shutdown) by `tests/test_all_modules.py`, so a module that would
  crash when a user clicks it fails in CI instead of in front of a patient.
  That lifted `dashboard.py` 9.5% → 77%, `audit_viewer.py` 16% → 89% and
  `settings.py` 21% → 91%.
- The remaining gaps are the Qt entry points, which need a real window:
  `ui/app.py` and `ui/login.py` at 0%, and `ui/modules/backup.py` at 55%.
- The LAN stack is covered end to end: `tests/test_network.py` exercises the
  server and protocol in isolation; `tests/test_client.py` drives a real
  `pair()` → `call()` round-trip over loopback TLS (`net/client.py` 82%,
  `net/server.py` 78%); and `tests/test_discovery.py` runs a real multicast
  broadcaster → browser round-trip (`net/discovery.py` 86%).
- `bootstrap.py` reads 0% under pytest only because the audit exercises it in a
  **subprocess** — the `boot` check measures real cold-start time, which pytest
  coverage cannot see.

See **`AUDIT_REPORT.md`** for the full machine-generated report.

---

## Licence

Private software built for Dr. Noor Faraz Afridi's clinic. Not for
redistribution.
