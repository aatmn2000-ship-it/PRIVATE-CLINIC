# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Shifa Clinic Suite.

Build a single-folder distribution (faster start-up than one-file, and easier to
whitelist in clinic antivirus):

    pip install pyinstaller
    pyinstaller packaging/shifa.spec --noconfirm

Output lands in ``dist/ShifaClinicSuite/``. Ship that whole folder; the launcher
is ``ShifaClinicSuite`` (or ``ShifaClinicSuite.exe`` on Windows).

Notes that matter for this application specifically:

* ``--onedir``, not ``--onefile``. One-file extracts ~200 MB of Qt to a temp dir
  on every launch, which directly contradicts the "fast to load" requirement.
* The SQL migrations are collected as data. ``shifa.core.migrations`` falls back
  to ``importlib.resources`` when the directory is not on disk, which is exactly
  the frozen case.
* ``psutil`` and ``cryptography`` ship native libraries; their hooks handle it,
  but both are listed in ``hiddenimports`` so a future refactor cannot silently
  drop them.
* The Qt platform plugins are collected by PySide6's hook. On Linux the
  ``xcb`` plugin needs system X libraries at *runtime* on the target machine;
  that is a deployment concern, not a build one.
"""

from __future__ import annotations

import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Read the real version from the source tree so the spec can never drift from
# what the application reports at run time.
# ---------------------------------------------------------------------------

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

from shifa.constants import APP_DISPLAY_NAME, APP_ID  # noqa: E402
from shifa.version import __version__  # noqa: E402

APP_NAME = "ShifaClinicSuite"
TITLE = APP_DISPLAY_NAME

# ---------------------------------------------------------------------------
# Data files that must travel inside the bundle
# ---------------------------------------------------------------------------

datas = [
    # Schema migrations - the loader falls back to importlib.resources when the
    # on-disk directory is absent, which is the frozen case.
    (str(SRC / "shifa" / "core" / "migrations" / "*.sql"), "shifa/core/migrations"),
]

# Include the example environment file if it exists; it documents the tunables
# for whoever installs this on the clinic server.
_env_example = ROOT / ".env.example"
if _env_example.exists():
    datas.append((str(_env_example), "."))

hiddenimports = [
    # Native-backed third-party modules.
    "psutil",
    "cryptography",
    "cryptography.hazmat.backends.openssl",
    # SQLite driver, imported indirectly through the connection pool.
    "_sqlite3",
    # Standard library modules PyInstaller sometimes misses when they are
    # imported lazily inside a function (this codebase does that deliberately,
    # to keep cold start low).
    "encodings.idna",
    "unicodedata",
    "zoneinfo",
]

# The lazily loaded UI modules are imported through the module registry, never
# by a literal `import` statement, so the analyser cannot see them.
for _module in (
    "shifa.ui.modules.dashboard",
    "shifa.ui.modules.patients",
    "shifa.ui.modules.appointments",
    "shifa.ui.modules.clinical",
    "shifa.ui.modules.billing",
    "shifa.ui.modules.pharmacy",
    "shifa.ui.modules.lab",
    "shifa.ui.modules.accounts",
    "shifa.ui.modules.staff",
    "shifa.ui.modules.reports",
    "shifa.ui.modules.audit_viewer",
    "shifa.ui.modules.backup",
    "shifa.ui.modules.settings",
):
    hiddenimports.append(_module)

excludes = [
    # Test and tooling code must never reach a shipped build.
    "pytest",
    "_pytest",
    "pydoc_data",
    "doctest",
    "lib2to3",
    "tkinter",
    # Qt modules this application does not use; excluding them shrinks the
    # bundle and removes attack surface.
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.QtMultimedia",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtSerialPort",
    "PySide6.QtPositioning",
]

a = Analysis(
    [str(SRC / "shifa" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                     # UPX-compressed Qt DLLs trip antivirus on Windows
    console=False,                 # GUI application; use True for a debug build
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=f"{__version__}.0",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=TITLE,
)
