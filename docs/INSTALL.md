# Installing Shifa Clinic Suite

Shifa Clinic Suite is a standalone desktop application. It needs no web
account, no subscription and no internet connection — everything, including
the database and the encryption key, stays on your own machine.

*Clinic owner: Dr. Noor Faraz Afridi · Version 1.0.0 (2026.08.31)*

---

## Contents

1. [What you need](#what-you-need)
2. [Option A — One-file offline installer (recommended)](#option-a--one-file-offline-installer-recommended)
3. [Option B — Run the packaged build](#option-b--run-the-packaged-build)
4. [Option C — Install from source](#option-c--install-from-source)
5. [Option D — Install from a wheel](#option-d--install-from-a-wheel)
6. [First launch: create the owner account](#first-launch-create-the-owner-account)
7. [Where your data is stored](#where-your-data-is-stored)
8. [Setting up a LAN (server + workstations)](#setting-up-a-lan-server--workstations)
9. [Command-line options](#command-line-options)
10. [Configuration](#configuration)
11. [Uninstalling](#uninstalling)
12. [Installation problems](#installation-problems)

---

## What you need

| Requirement | Minimum | Notes |
|---|---|---|
| Operating system | Windows 10/11 (64-bit) | Linux and macOS also work |
| RAM | 4 GB | 8 GB if several staff use one PC |
| Disk | 2 GB free | plus room for backups |
| Python | 3.11 or newer | **only** for Options C and D |
| Network | none | required only for LAN auto-discovery |

Python is **not** required if you use the offline installer (Option A) or the
packaged build (Option B) — they ship with their own runtime.

The application has three runtime dependencies, installed automatically by
Options C and D:

- `PySide6-Essentials >= 6.6` — the Qt 6 interface
- `cryptography >= 41.0` — encryption of data and backups
- `psutil >= 5.9` — machine detection for performance tuning

---

## Option A — One-file offline installer (recommended)

This is the simplest and safest way to set up the clinic PCs. Everything is
inside a single file — **no internet, no Python, no administrator rights**
are needed on the laptop.

1. Copy **`ShifaClinicSuite-<version>-Offline-Setup.exe`** (from the
   `release/` folder of the build) to the laptop — USB stick, network
   share, anything.
2. Double-click it, confirm the prompt, and wait for "installed
   successfully".
3. The app appears on the Desktop and in the Start Menu. Choose *Launch
   now* or start it later from the shortcut.

What it does:

- installs the program to `%LOCALAPPDATA%\Programs\Shifa Clinic Suite`
  (per-user, no admin prompt);
- creates Desktop and Start Menu shortcuts, plus an uninstaller;
- registers the app in Windows *Settings → Apps*;
- if run as administrator, adds firewall rules for the LAN features
  (TCP 8770 / UDP 8771) — otherwise Windows asks the first time the LAN
  server starts (choose **Allow** on *Private networks*).

> **SmartScreen note:** the installer is not code-signed, so Windows may
> show *"Windows protected your PC"*. Choose **More info → Run anyway**.
> This is expected for private clinic software that is not distributed
> through the Windows store.

A **portable** variant, `ShifaClinicSuite-<version>-Portable.zip`, is also
produced: unzip it anywhere (even a USB stick) and run
`ShifaClinicSuite.exe` inside — no installation at all.

Upgrading: run the new installer over the old one and choose *Repair /
upgrade*. Patient data is never touched.

Building these files is documented in
[`packaging/windows/README.md`](../packaging/windows/README.md).

---

## Option B — Run the packaged build

This is an alternative deployment for reception and consulting-room PCs. It is
a self-contained folder: no Python, no installer, nothing to configure — but
it must be built on a Windows machine (see the note below).

1. Copy the folder **`Shifa Clinic Suite`** to the PC — for example to
   `C:\Program Files\Shifa Clinic Suite`.
2. Double-click the launcher inside it:
   - Windows: `ShifaClinicSuite.exe`
   - Linux / macOS: `ShifaClinicSuite`
3. To put it on the desktop, right-click the launcher → **Send to → Desktop
   (create shortcut)**.

**Copy the whole folder, not just the `.exe`.** The launcher needs the files
next to it. It is deliberately a folder rather than a single file so that it
starts quickly — a one-file build would have to unpack about 200 MB of Qt to a
temporary directory on every launch.

### Building that folder yourself

On a development machine with Python 3.11+:

```bash
pip install pyinstaller
pyinstaller packaging/shifa.spec --noconfirm
```

The result appears in `dist/Shifa Clinic Suite/`. Copy that folder to the
clinic PCs. Build on the same operating system you intend to run it on —
PyInstaller cannot cross-build a Windows executable from Linux. If you do
not have a Windows build machine, use **Option A**, which is built entirely
on Linux.

---

## Option C — Install from source

Useful for development, or if you prefer an editable install.

```bash
# 1. Get the source
git clone https://github.com/aatmn2000-ship-it/PRIVATE-CLINIC.git
cd PRIVATE-CLINIC

# 2. Create an isolated environment (keeps it off your system Python)
python3 -m venv .venv
# Windows:  .venv\Scripts\activate
source .venv/bin/activate

# 3. Install
pip install -e .

# 4. Run
shifa
```

Step 3 installs a `shifa` command you can start from anywhere.

**Run without installing**, straight from the source tree:

```bash
python run.py
```

`run.py` adds `src/` to the path for you, so no install step is needed.

### Linux: extra system packages

Qt needs a few shared libraries that are not always present. On Debian /
Ubuntu:

```bash
sudo apt install libgl1 libegl1 libxkbcommon0 libdbus-1-3 libfontconfig1
```

On Fedora / RHEL: `mesa-libGL mesa-libEGL libxkbcommon dbus-libs fontconfig`.

Windows and macOS need nothing extra — the Qt libraries come with PySide6.

---

## Option D — Install from a wheel

Build a wheel on one machine and install it on others without Git:

```bash
pip install build
python -m build --wheel
```

This writes `dist/shifa_clinic_suite-1.0.0-py3-none-any.whl`. Copy it to the
target PC and:

```bash
pip install shifa_clinic_suite-1.0.0-py3-none-any.whl
shifa
```

---

## First launch: create the owner account

The first time the application starts it creates its data folder and database,
then shows **Welcome to Shifa Clinic Suite**. This screen appears once, ever.

It asks for five things, three of them already filled in for you:

| Field | Pre-filled value | Notes |
|---|---|---|
| Owner username | `dr.noor` | at least 3 characters |
| Owner name | `Dr. Noor Faraz Afridi` | |
| Clinic name | `Shifa Clinic` | appears on printed invoices and reports |
| Password | *(empty)* | at least 8 characters |
| Confirm password | *(empty)* | must match |

Press **Create owner account**. The password is never stored as text — it is
hashed with scrypt, and the key that encrypts your data is generated at the
same time and kept in an OS-protected vault.

Then sign in with the username and password you just chose.

### Three things worth knowing

- **The owner account cannot be removed or demoted.** Its role cannot be
  changed and it cannot be disabled — both are refused by the application. In
  fact there is no delete operation for user accounts at all: staff who leave
  are **deactivated**, which keeps the audit trail intact. The owner also holds
  every permission. Create separate accounts for your staff (Settings → Staff)
  rather than sharing the owner login — the audit trail records who did what by
  account.
- **A weak password is refused on the spot.** You will see
  `Password too weak. Use at least 8 characters.` and no account is created.
  If the two password boxes disagree you get
  `The two passwords do not match.`
- **There is no password recovery for the data encryption key.** If you set
  `SHIFA_MASTER_PASSPHRASE` (see [Configuration](#configuration)) and forget
  it, encrypted backups cannot be opened. Back up regularly and test a restore.

### Demo data

To explore the software without typing records, start it once with:

```bash
shifa --demo
```

`--demo` seeds sample patients, appointments and invoices — **but only on a
first-run installation.** It does nothing on an installation that already has
data, so it cannot overwrite a live clinic. To try it safely, point the
software at an empty folder first:

```bash
# Windows (Command Prompt)
set SHIFA_DATA_DIR=C:\Temp\ShifaDemo
shifa --demo

# Linux / macOS
SHIFA_DATA_DIR=/tmp/shifa-demo shifa --demo
```

---

## Where your data is stored

One folder holds everything: the SQLite database, the key vault, logs,
autosave drafts, backups and crash reports.

| Operating system | Default location |
|---|---|
| Windows | `%PROGRAMDATA%\ShifaClinic` (falls back to `%LOCALAPPDATA%\ShifaClinic`) |
| macOS | `~/Library/Application Support/ShifaClinic` |
| Linux | `$XDG_DATA_HOME/ShifaClinic`, normally `~/.local/share/ShifaClinic` |

Override it with `SHIFA_DATA_DIR` — useful for a clinic where you want the
data on a specific drive:

```
SHIFA_DATA_DIR=D:\ClinicData\ShifaClinic
```

**Back this folder up and you have backed up the whole clinic.** The Backup &
Recovery module inside the application does it for you on a schedule.

To confirm where the software is actually looking, run:

```bash
shifa --report
```

This prints start-up timings, the detected machine tier and the resolved
environment — no window opens, so it is safe to run at any time.

---

## Setting up a LAN (server + workstations)

The software runs fine on one PC with nothing configured. To share one
database across several PCs on the clinic network:

**On the server PC** (the one holding the data):

1. Install and run the software normally. The status bar at the bottom reads
   **This computer is the server** — that is all the confirmation you need.
2. Make sure Windows Firewall allows the application, or open two ports:
   - **8770** (TCP) — the application itself
   - **8771** (UDP) — auto-discovery beacon

**On each workstation:**

1. Install and run the software. It listens for the beacon and lists the
   server automatically — **you never type an IP address.**
2. Pair the workstation using the short code shown on the server. Codes are
   single-use and expire in two minutes, so generate one per workstation as
   you go.
3. Once paired, the workstation's status bar reads **Connected to server**.

Pairing installs a client certificate issued by the clinic's own certificate
authority, and connections are mutually authenticated with certificate
pinning. **An unknown machine on the same network cannot talk to the server**
— being on the LAN is not enough.

### Running deliberately offline

On a single PC with no network:

```bash
shifa --offline
```

Nothing is advertised and nothing is browsed. You can also set
`SHIFA_NET_ENABLED=0` permanently, or pin the machine's role with
`SHIFA_ROLE=server` or `SHIFA_ROLE=client`.

---

## Command-line options

| Option | What it does |
|---|---|
| *(none)* | Start the desktop application |
| `--report` | Print start-up timings and environment, then exit. No window. |
| `--safe-mode` | Skip optional modules and the LAN server. Start here if a module is crashing. |
| `--offline` | Do not advertise on or browse the LAN |
| `--demo` | Seed demo data — **first-run installations only** |
| `--no-splash` | Skip the splash screen |

The application also switches to safe mode on its own: after three crashes
inside a five-minute window it starts in safe mode rather than looping on the
same failure.

---

## Configuration

Every setting has a working default, so **the software starts with an empty
environment.** Configure it only where you need to.

Two ways, in order of precedence:

1. **Real environment variables** — highest priority
2. **A `.env` file** next to the source — copy `.env.example` and uncomment
   what you need
3. Built-in defaults

The settings most worth knowing:

| Variable | Default | Purpose |
|---|---|---|
| `SHIFA_DATA_DIR` | per-OS | where all clinic data lives |
| `SHIFA_LANGUAGE` | `auto` | `en`, `ur`, or follow the OS |
| `SHIFA_IDLE_LOCK_MINUTES` | `10` | auto-lock when nobody is at the keyboard; `0` disables |
| `SHIFA_MAX_LOGIN_ATTEMPTS` | `5` | attempts before temporary lockout |
| `SHIFA_AUTOSAVE_INTERVAL_SEC` | `8` | how often open records are written to the journal |
| `SHIFA_BACKUP_INTERVAL_MIN` | `60` | automatic backup frequency |
| `SHIFA_BACKUP_SECONDARY_PATH` | *(none)* | a USB stick or NAS share for a second copy |
| `SHIFA_ROLE` | `auto` | `auto`, `server` or `client` |
| `SHIFA_NET_PORT` / `SHIFA_DISCOVERY_PORT` | `8770` / `8771` | change only if another program uses them |
| `SHIFA_LOG_LEVEL` | `INFO` | use `DEBUG` when diagnosing |
| `SHIFA_MASTER_PASSPHRASE` | *(unset)* | see the warning below |

> **On `SHIFA_MASTER_PASSPHRASE`.** By default the encryption key is protected
> by the operating system — DPAPI on Windows, a `0600` key file elsewhere. That
> is the right choice for a single PC. Setting a passphrase instead makes the
> vault portable between machines, but **there is no recovery**: forget it and
> the data cannot be decrypted. Write it down somewhere safe.

`.env.example` in the project root documents all of these with comments.

---

## Uninstalling

Two independent parts:

**The program.** Use *Start Menu → Shifa Clinic Suite → Uninstall* (or
Windows Settings → Apps) for the offline installer (Option A); delete the
`Shifa Clinic Suite` folder for the packaged build (Option B); or
`pip uninstall shifa-clinic-suite` (Options C and D). For an editable
install, delete the source folder as well.

**Your data.** Uninstalling does *not* delete the data folder — that is
deliberate, so a reinstall or upgrade keeps your clinic's records. To remove
it, delete the folder listed under [Where your data is
stored](#where-your-data-is-stored). Take a backup first.

**Upgrading** is therefore just replacing the program: install the new version
over the old one and your data, users and settings carry across. Database
migrations run automatically at start-up.

---

## Installation problems

**"The application could not start" on launch.**
Read the message, then open `logs/shifa.log` inside the data folder for the
full traceback. Start with `shifa --safe-mode`; if that works, an optional
module or the network listener is at fault.

**Linux: the window never appears, or you see GL / EGL / xkb errors.**
The Qt shared libraries are missing. Install the packages under
[Linux: extra system packages](#linux-extra-system-packages) and try again.

**"database is locked".**
Another copy of the software has the database open. On a LAN there must be
exactly **one** server PC — the others must be paired clients, not second
servers pointing at the same file over a network share. SQLite does not cope
with that.

**Workstations cannot see the server.**
Check, in order: both PCs are on the same subnet; Windows Firewall allows UDP
8771 and TCP 8770; no VLAN or "client isolation" on the router. As a test, run
`shifa --report` on both and compare the reported network addresses.

**Antivirus quarantines the packaged build.**
This is a false positive on unsigned Qt binaries. The build deliberately avoids
UPX compression, the usual trigger. Sign the executable with a code-signing
certificate if your clinic's antivirus policy requires it.

**Start-up is slower than expected.**
Run `shifa --report` and compare the `total` line — on a modest machine this
should be a few hundred milliseconds. The software detects the machine and
sizes its thread pool and caches accordingly; the detected tier is printed in
that report.

---

## Verifying an installation

Two commands prove an installation is sound:

```bash
shifa --report              # environment, timings, resolved paths
python scripts/audit.py     # full audit: schema, boot, resilience, tests, lint, security
```

The audit is for a development checkout (it needs the test suite and dev
dependencies: `pip install -r requirements-dev.txt`). The most recent run on
this build reported **455 tests passed, 79.9% coverage, 269.6 ms cold start,
OVERALL: WARN** — the two warnings being pre-existing lint and security-scan
baselines, with **zero high-severity findings**.

---

## Next step

Read [USER_GUIDE.md](USER_GUIDE.md) for how to use the software day to day:
signing in, the thirteen modules, autosave and recovery, backups, and the
English / اردو switch.
