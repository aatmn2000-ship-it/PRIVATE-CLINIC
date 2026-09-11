# Windows offline installer — build and deployment

This directory produces a **fully offline, one-file Windows installer** for
Shifa Clinic Suite. Everything the application needs travels inside the
single `.exe`: a private Python 3.11 runtime, Qt/PySide6, cryptography,
psutil, tzdata and the application itself.

Target laptops need **nothing**:

| Requirement on the clinic laptop | Needed? |
| --- | --- |
| Internet connection | **No** |
| Python installed | **No** |
| Administrator rights | **No** |
| Windows version | Windows 10 version 1803 or newer (64-bit) |

The installer places the program in `%LOCALAPPDATA%\Programs\Shifa Clinic
Suite`, creates Start Menu and Desktop shortcuts, registers itself in
*Settings → Apps* (per-user uninstaller, kept patient data by default) and
can launch the application immediately. Patient data always lives in
`C:\ProgramData\Shifa Clinic` (see `src/shifa/core/paths.py`), independent
of the install folder.

---

## What is in the box

```
release/ShifaClinicSuite-<v>-Offline-Setup.exe   the installer (one file)
release/ShifaClinicSuite-<v>-Portable.zip        same payload, unzip & run
release/BUILD-INFO.txt                           sizes + SHA-256 checksums
```

The installer is a small native Win32 stub (compiled with `zig cc`) with a
ZIP payload appended and a 16-byte trailer:

```
[stub exe][zip payload][u64 payload length]["SHIFASTB"]
```

On double-click it (1) asks for confirmation, (2) copies the payload to a
temp file, (3) extracts it with Windows' built-in `tar.exe` (Windows 10
1803+) with a PowerShell `Expand-Archive` fallback, (4) runs
`_setup\install.cmd` → `install.ps1`, which creates shortcuts, the
per-user uninstall entry (HKCU, *Apps & features*) and best-effort
firewall rules, and (5) offers to launch the app.

The installed folder layout:

```
ShifaClinicSuite.exe      tiny launcher → runtime\pythonw.exe -X utf8 -m shifa
shifa.ico
runtime\                  Python 3.11.9 embeddable (python311._pth patched)
site-packages\            PySide6 (trimmed), shiboken6, cryptography, cffi,
                          pycparser, psutil, tzdata
app\src\shifa\            the application source (with precompiled .pyc)
app\docs\                 USER_GUIDE.md, INSTALL.md, SECURITY.md
_setup\                   install/uninstall scripts
README.txt, VERSION.txt, LICENSES\, THIRD-PARTY-NOTICES.txt
```

### Why this design (and not PyInstaller)

The repository also ships `packaging/shifa.spec` (PyInstaller). PyInstaller
produces an excellent onedir bundle, **but it cannot cross-build**: you need
a Windows machine with Python to produce a Windows build. This installer is
built entirely on Linux from official artifacts:

* Python runtime — the official `python-3.11.9-embed-amd64` distribution.
* Libraries — the official PyPI Windows wheels (never modified, only
  *pruned*: unused Qt modules are deleted to keep the size and attack
  surface down; the app uses only QtCore/QtGui/QtWidgets).
* The two tiny executables are cross-compiled from the auditable C sources
  in `stub/`.

Every bundled binary's import table is audited during the build
(`pefile`), so a pruned bundle that is missing a dependency fails the build
instead of failing at a clinic reception desk.

---

## Building it

On any Linux/macOS build machine with Python 3.11+, `git`, and internet
access to PyPI and GitHub:

```bash
# one-time build prerequisites
pip install ziglang pefile        # cross-compiler + PE audit

# build (downloads/caches runtime + wheels under /tmp/shifa-build-cache)
python3 packaging/windows/build_offline_installer.py

# useful variants
python3 packaging/windows/build_offline_installer.py --no-portable-zip
python3 packaging/windows/build_offline_installer.py --keep-staging    # inspect payload
python3 packaging/windows/build_offline_installer.py --python-embed /path/python-3.11.9-embed-amd64.zip
python3 packaging/windows/build_offline_installer.py --force-exe-rebuild
```

Inputs are cached, so a rebuild after changing only the application source
takes seconds. `--keep-staging` leaves the assembled folder in the cache
directory if you want to inspect exactly what ships.

If the mirror for the embeddable Python is unreachable from your network,
download `python-3.11.9-embed-amd64.zip` from python.org yourself and pass
it via `--python-embed` (the build verifies it is a complete runtime).

The two small executables are committed prebuilt
(`stub/ShifaClinicSuite.exe`, `stub/ShifaSetup.exe`); pass
`--force-exe-rebuild` (with `ziglang` installed) after editing the C
sources in `stub/`.

---

## Deploying to the clinic laptops

1. Copy `ShifaClinicSuite-<v>-Offline-Setup.exe` to a USB stick.
2. On each laptop: double-click the file → confirm → done.
   (Windows SmartScreen may show "unknown publisher" for the unsigned
   installer — choose *More info → Run anyway*. This is expected for
   private, non-certified software.)
3. First launch: create the owner account (see `docs/INSTALL.md`,
   "First launch: create the owner account").

For the LAN setup (one server PC + workstations) follow
`docs/INSTALL.md`, section "Setting up a LAN". The installer opens the
required firewall rules when run elevated; otherwise Windows asks the
first time the server starts (allow on *Private networks*).

### Portable variant

`ShifaClinicSuite-<v>-Portable.zip` extracts to a folder that runs from
anywhere — USB stick, `D:\`, a user folder — without installing. Double-click
`ShifaClinicSuite.exe` inside it. Useful for locked-down machines where
running installers is restricted.

---

## Upgrading an existing installation

Run the new installer on the laptop; the stub offers *Repair / upgrade*
and re-extracts over the existing folder. Patient data in
`C:\ProgramData\Shifa Clinic` is never touched by an upgrade.

## Uninstalling

Start Menu → *Uninstall Shifa Clinic Suite* (or Windows Settings → Apps).
The uninstaller keeps patient data unless the operator explicitly confirms
deletion — by design.
