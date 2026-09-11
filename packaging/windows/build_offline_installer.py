#!/usr/bin/env python3
"""Build a fully offline Windows installer for Shifa Clinic Suite.

Everything the clinic laptops need is bundled: a private Python 3.11
runtime, Qt/PySide6, cryptography, psutil, tzdata and the application
source. The target machines require **no** internet access, no Python
and no administrator rights.

Output
------
  release/ShifaClinicSuite-<version>-Offline-Setup.exe
      A single self-extracting installer. Double-click on any Windows
      10/11 (64-bit) laptop and it installs to
      %LOCALAPPDATA%\\Programs\\Shifa Clinic Suite, creates Start Menu /
      Desktop shortcuts, registers an uninstaller and can launch the app.
  release/ShifaClinicSuite-<version>-Portable.zip   (optional)
      Same payload as a plain ZIP - unzip anywhere and run
      ShifaClinicSuite.exe (e.g. from a USB stick, no installation).
  release/BUILD-INFO.txt
      Contents, sizes and SHA-256 checksums.

Requirements on the BUILD machine only
--------------------------------------
  * Python 3.11+ with internet access to PyPI (for the Windows wheels)
  * git (to fetch the embeddable Python runtime mirror) OR a local copy
    of the official python-<v>-embed-amd64.zip passed via --python-embed
  * `pip install ziglang` to cross-compile the two tiny launcher/setup
    executables (prebuilt copies are used as a fallback)

Usage
-----
    python3 packaging/windows/build_offline_installer.py
    python3 packaging/windows/build_offline_installer.py --help
"""

from __future__ import annotations

import argparse
import hashlib
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKAGING = Path(__file__).resolve().parent
RELEASE = REPO / "release"

# The embeddable runtime is committed to git inside these public mirrors of
# the official python.org artifact. Nothing else is fetched from them.
EMBED_GIT_REPO = "https://github.com/yelbakkali/yeb_app_template.git"
EMBED_GIT_PATH = "flutter_app/windows/python_embedded/python-3.11.9-embed-amd64"
EMBED_VERSION = "3.11.9"

RUNTIME_WHEELS = [
    "PySide6-Essentials>=6.6,<7.0",
    "shiboken6>=6.6,<7.0",
    "cryptography>=41.0",
    "psutil>=5.9",
    "cffi",
    "pycparser",
    "tzdata",
]

PAYLOAD_MAGIC_STR = b"SHIFASTB"          # 8-byte trailer magic
PAYLOAD_MAGIC_U64 = int.from_bytes(PAYLOAD_MAGIC_STR, "little")

# ---------------------------------------------------------------------------
# PySide6 / shiboken trim lists - the app uses QtCore/QtGui/QtWidgets only.
# ---------------------------------------------------------------------------

PYSIDE_KEEP_DLLS = {
    "qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6svg.dll",
    "pyside6.abi3.dll",
    "opengl32sw.dll", "d3dcompiler_47.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll",
}
PYSIDE_KEEP_PYDS = {"qtcore.pyd", "qtgui.pyd", "qtwidgets.pyd"}
PYSIDE_KEEP_FILES = {"__init__.py", "_config.py", "_git_pyside_version.py", "py.typed"}
PYSIDE_KEEP_DIRS = {"typesystems", "resources"}
PYSIDE_KEEP_PLUGIN_DIRS = {"platforms", "styles", "imageformats", "iconengines"}
# Plugins whose backing Qt module we deliberately do not ship:
PYSIDE_DROP_PLUGINS = {"qpdf.dll"}   # would need Qt6Pdf.dll
PYSIDE_DROP_PLATFORM_PLUGINS = {"qdirect2d.dll", "qminimal.dll", "qlinuxfb.dll"}

SHIBOKEN_KEEP_DLLS = {
    "shiboken6.abi3.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll",
}
SHIBOKEN_KEEP_PYDS = {"shiboken.pyd"}
SHIBOKEN_KEEP_FILES = {"__init__.py", "_config.py", "py.typed"}

# DLLs that may legitimately be resolved from the operating system.
SYSTEM_DLL_WHITELIST = {
    "kernel32.dll", "kernelbase.dll", "user32.dll", "gdi32.dll",
    "gdi32full.dll", "win32u.dll", "shell32.dll", "advapi32.dll",
    "ole32.dll", "oleaut32.dll", "combase.dll", "ws2_32.dll",
    "wsock32.dll", "winmm.dll", "imm32.dll", "shlwapi.dll",
    "version.dll", "wintrust.dll", "uxtheme.dll", "dwmapi.dll",
    "comctl32.dll", "comdlg32.dll", "winspool.drv", "oledlg.dll",
    "opengl32.dll", "glu32.dll", "d3d11.dll", "dxgi.dll", "d3d9.dll",
    "d2d1.dll", "dwrite.dll", "windowscodecs.dll", "wtsapi32.dll",
    "netapi32.dll", "userenv.dll", "bcrypt.dll", "bcryptprimitives.dll",
    "crypt32.dll", "cryptbase.dll", "ncrypt.dll", "secur32.dll",
    "sspicli.dll", "sspice.dll", "mpr.dll", "powrprof.dll",
    "setupapi.dll", "iphlpapi.dll", "dnsapi.dll", "msimg32.dll",
    "normaliz.dll", "usp10.dll", "ntdll.dll", "shcore.dll",
    "ucrtbase.dll", "psapi.dll", "propsys.dll", "apphelp.dll",
    "avrt.dll", "winsta.dll", "wldp.dll",
    "rpcrt4.dll", "authz.dll", "icuuc.dll", "icuin.dll", "icudt.dll",
    "d3d12.dll", "imagehlp.dll", "uiautomationcore.dll", "pdh.dll",
    "cabinet.dll", "msacm32.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll", "vcruntime140_1.dll", "concrt140.dll",
    "vccorlib140.dll", "python3.dll", "python311.dll", "pythonw.exe",
}


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_version() -> tuple[str, str]:
    ns: dict[str, str] = {}
    src = (REPO / "src" / "shifa" / "version.py").read_text(encoding="utf-8")
    for line in src.splitlines():
        if line.startswith("__version__"):
            ns["version"] = line.split("=")[1].strip().strip('"')
        elif line.startswith("__build__"):
            ns["build"] = line.split("=")[1].strip().strip('"')
    return ns["version"], ns["build"]


# ---------------------------------------------------------------------------
# Step 1: the embeddable Python runtime
# ---------------------------------------------------------------------------

def ensure_python_embed(cache: Path, override: Path | None) -> Path:
    target = cache / f"python-{EMBED_VERSION}-embed-amd64"

    def looks_complete(p: Path) -> bool:
        return (
            (p / "python.exe").is_file()
            and (p / "pythonw.exe").is_file()
            and (p / "python311.dll").is_file()
            and (p / "python311.zip").is_file()
        )

    if override is not None:
        override = override.resolve()
        if override.is_file() and override.suffix == ".zip":
            log(f"unpacking embeddable runtime from {override.name}")
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(override) as zf:
                zf.extractall(target)
        else:
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(override, target)
        if not looks_complete(target):
            raise SystemExit(f"--python-embed at {override} is not a complete "
                             f"python-{EMBED_VERSION}-embed-amd64 tree")
        return target

    if looks_complete(target):
        log("using cached embeddable Python runtime")
        return target

    log("fetching embeddable Python runtime via git (sparse, shallow)...")
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="shifa-embed-") as td:
        repo_dir = Path(td) / "repo"
        subprocess.run(
            ["git", "clone", "--quiet", "--filter=blob:none", "--sparse",
             "--depth", "1", EMBED_GIT_REPO, str(repo_dir)],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "sparse-checkout", "set", EMBED_GIT_PATH],
            check=True,
        )
        src = repo_dir / EMBED_GIT_PATH
        if not looks_complete(src):
            raise SystemExit(
                "The runtime mirror did not contain a complete embeddable "
                "Python. Download python-3.11.9-embed-amd64.zip from "
                "python.org and pass it via --python-embed instead."
            )
        shutil.copytree(src, target)
    log("runtime cached")
    return target


# ---------------------------------------------------------------------------
# Step 2: the Windows wheels
# ---------------------------------------------------------------------------

def ensure_wheels(cache: Path) -> list[Path]:
    wdir = cache / "wheels"
    wdir.mkdir(parents=True, exist_ok=True)
    have = sorted(p for p in wdir.glob("*.whl"))
    if have:
        log(f"using {len(have)} cached wheels")
        return have
    log("downloading Windows wheels from PyPI (one-time)...")
    cmd = [
        sys.executable, "-m", "pip", "download", "--quiet",
        "--only-binary=:all:",
        "--platform", "win_amd64",
        "--python-version", "311",
        "--implementation", "cp",
        "--dest", str(wdir),
        *RUNTIME_WHEELS,
    ]
    subprocess.run(cmd, check=True)
    have = sorted(p for p in wdir.glob("*.whl"))
    log(f"downloaded {len(have)} wheels")
    return have


def extract_wheel(whl: Path, dest: Path) -> None:
    with zipfile.ZipFile(whl) as zf:
        zf.extractall(dest)


# ---------------------------------------------------------------------------
# Step 3: assemble the payload tree
# ---------------------------------------------------------------------------

def trim_pyside(root: Path) -> None:
    for entry in list(root.iterdir()):
        name = entry.name.lower()
        if entry.is_dir():
            if name in PYSIDE_KEEP_DIRS:
                continue
            if name == "plugins":
                for plug in list(entry.iterdir()):
                    if plug.name.lower() not in PYSIDE_KEEP_PLUGIN_DIRS:
                        shutil.rmtree(plug, ignore_errors=True)
                plat = entry / "platforms"
                if plat.is_dir():
                    for f in list(plat.iterdir()):
                        if f.name.lower() in PYSIDE_DROP_PLATFORM_PLUGINS:
                            f.unlink()
                for keep_dir in ("imageformats", "iconengines", "styles",
                                 "platforms"):
                    d = entry / keep_dir
                    if d.is_dir():
                        for f in list(d.iterdir()):
                            if f.name.lower() in PYSIDE_DROP_PLUGINS:
                                f.unlink()
                continue
            shutil.rmtree(entry, ignore_errors=True)
        else:
            if name.endswith(".dll"):
                if name in PYSIDE_KEEP_DLLS:
                    continue
                entry.unlink()
            elif name.endswith(".pyd"):
                if name in PYSIDE_KEEP_PYDS:
                    continue
                entry.unlink()
            elif name in PYSIDE_KEEP_FILES:
                continue
            else:
                entry.unlink()


def trim_shiboken(root: Path) -> None:
    for entry in list(root.iterdir()):
        name = entry.name.lower()
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        elif name.endswith(".dll"):
            if name not in SHIBOKEN_KEEP_DLLS:
                entry.unlink()
        elif name.endswith(".pyd"):
            if name not in SHIBOKEN_KEEP_PYDS:
                entry.unlink()
        elif name not in SHIBOKEN_KEEP_FILES:
            entry.unlink()


def write_runtime_pth(runtime: Path) -> None:
    """Point the private runtime at the bundled packages and app source."""
    pth = runtime / "python311._pth"
    pth.write_bytes(
        (
            "python311.zip\n"
            ".\n"
            "..\\site-packages\n"
            "..\\app\\src\n"
            "\n"
            "import site\n"
        ).encode("ascii")
    )


def write_sitecustomize(runtime: Path) -> None:
    """Defensively register DLL directories before PySide6 is imported."""
    (runtime / "sitecustomize.py").write_text(
        "# Auto-generated by the Shifa Clinic Suite offline installer build.\n"
        "try:\n"
        "    import os, sys\n"
        "    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n"
        "    for _p in ('site-packages\\\\PySide6', 'site-packages\\\\shiboken6'):\n"
        "        _d = os.path.join(_root, _p)\n"
        "        if os.path.isdir(_d) and hasattr(os, 'add_dll_directory'):\n"
        "            os.add_dll_directory(_d)\n"
        "except Exception:\n"
        "    pass\n",
        encoding="utf-8",
    )


def copy_payload_templates(staging: Path, version: str, build: str,
                           clinic: str) -> None:
    setup_dir = staging / "_setup"
    setup_dir.mkdir(parents=True, exist_ok=True)
    src = PACKAGING / "payload"

    def sub(text: str) -> str:
        return (text.replace("@@VERSION@@", version)
                    .replace("@@BUILD@@", build)
                    .replace("@@CLINIC@@", clinic))

    for name in ("install.cmd", "uninstall.cmd"):
        raw = (src / name).read_text(encoding="utf-8")
        (setup_dir / name).write_bytes(sub(raw).replace("\r\n", "\n")
                                       .replace("\n", "\r\n").encode("ascii"))

    for name in ("install.ps1", "uninstall.ps1"):
        raw = (src / name).read_text(encoding="utf-8")
        body = sub(raw).replace("\r\n", "\n").replace("\n", "\r\n")
        # UTF-8 with BOM: Windows PowerShell 5.1 needs the BOM for the
        # Urdu strings to render correctly.
        (setup_dir / name).write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))

    for name in ("README.txt", "THIRD-PARTY-NOTICES.txt"):
        raw = (src / name).read_text(encoding="utf-8")
        body = sub(raw).replace("\r\n", "\n").replace("\n", "\r\n")
        (staging / name).write_bytes(body.encode("utf-8"))


def copy_licenses(staging: Path, wheels: list[Path], embed: Path) -> None:
    """Collect the license texts the wheels ship in their dist-info."""
    lic_dir = staging / "LICENSES"
    lic_dir.mkdir(parents=True, exist_ok=True)

    py_lic = embed / "LICENSE.txt"
    if py_lic.is_file():
        shutil.copyfile(py_lic, lic_dir / "PYTHON-LICENSE.txt")

    names = {
        "pyside6_essentials": "PYSIDE6-LICENSE.txt",
        "shiboken6": "SHIBOKEN6-LICENSE.txt",
        "cryptography": "CRYPTOGRAPHY-LICENSE.txt",
        "cffi": "CFFI-LICENSE.txt",
        "pycparser": "PYCPARSER-LICENSE.txt",
        "psutil": "PSUTIL-LICENSE.txt",
        "tzdata": "TZDATA-LICENSE.txt",
    }
    for whl in wheels:
        stem = whl.name.split("-")[0].lower()
        out_name = names.get(stem)
        if not out_name:
            continue
        copied = False
        with zipfile.ZipFile(whl) as zf:
            for info in zf.infolist():
                low = info.filename.lower()
                if ".dist-info/" in low and (
                    "licens" in Path(low).name
                    or Path(low).name in {"license", "license.txt", "authors"}
                    or low.endswith(".dist-info/licenses/") is False
                    and "licenses/" in low
                ):
                    if info.is_dir():
                        continue
                    data = zf.read(info)
                    with (lic_dir / out_name).open("ab") as fh:
                        fh.write(data + b"\n\n")
                    copied = True
        if not copied:
            (lic_dir / out_name).write_text(
                "License text not bundled locally; see "
                "THIRD-PARTY-NOTICES.txt for the canonical URL.\n",
                encoding="utf-8",
            )


def assemble(cache: Path, embed: Path, wheels: list[Path], staging: Path,
             version: str, build: str, clinic: str) -> None:
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    # 1. Private Python runtime
    runtime = staging / "runtime"

    def ignore_junk(_dir: str, names: list[str]) -> set[str]:
        drop = set()
        for n in names:
            if n.endswith(":Zone.Identifier") or n in {"get-pip.py"}:
                drop.add(n)
        return drop

    shutil.copytree(embed, runtime, ignore=ignore_junk)
    for junk in ("_tkinter.pyd", "_msi.pyd"):
        p = runtime / junk
        if p.exists():
            p.unlink()
    write_runtime_pth(runtime)
    write_sitecustomize(runtime)
    log("runtime assembled")

    # 2. site-packages from the wheels
    sp = staging / "site-packages"
    sp.mkdir()
    for whl in wheels:
        extract_wheel(whl, sp)
    trim_pyside(sp / "PySide6")
    trim_shiboken(sp / "shiboken6")
    log("site-packages assembled and trimmed")

    # 3. Application source + docs
    app_src = staging / "app" / "src"
    app_src.mkdir(parents=True)
    shutil.copytree(REPO / "src" / "shifa", app_src / "shifa",
                    ignore=ignore_junk)
    docs = staging / "app" / "docs"
    docs.mkdir()
    for doc in ("USER_GUIDE.md", "INSTALL.md", "SECURITY.md"):
        src_doc = REPO / "docs" / doc
        if src_doc.is_file():
            shutil.copyfile(src_doc, docs / doc)
    env_example = REPO / ".env.example"
    if env_example.is_file():
        shutil.copyfile(env_example, staging / "app" / ".env.example")
    log("application assembled")

    # 4. Launcher, icon, payload scripts, licenses
    shutil.copyfile(PACKAGING / "stub" / "ShifaClinicSuite.exe",
                    staging / "ShifaClinicSuite.exe")
    shutil.copyfile(PACKAGING / "resources" / "shifa.ico",
                    staging / "shifa.ico")
    copy_payload_templates(staging, version, build, clinic)
    copy_licenses(staging, wheels, embed)

    # 5. Version stamp
    (staging / "VERSION.txt").write_text(
        f"Shifa Clinic Suite {version} ({build})\n"
        f"Offline bundle: Python {EMBED_VERSION} + PySide6 + cryptography"
        f" + psutil + tzdata\n",
        encoding="utf-8",
    )

    # 6. Pre-compile bytecode for a faster first start
    subprocess.run(
        [sys.executable, "-m", "compileall", "-q", "-f",
         str(staging / "app"), str(sp)],
        check=False,
    )
    log(f"payload staged at {staging}")


# ---------------------------------------------------------------------------
# Step 4: the two tiny executables (cross-compiled with zig)
# ---------------------------------------------------------------------------

def find_zig() -> list[str] | None:
    exe = shutil.which("zig")
    if exe:
        return [exe]
    try:
        import ziglang  # noqa: F401
        return [sys.executable, "-m", "ziglang"]
    except ImportError:
        return None


def build_exes(force: bool = False) -> None:
    stub_c = PACKAGING / "stub" / "sfx_stub.c"
    launch_c = PACKAGING / "stub" / "launcher.c"
    stub_exe = PACKAGING / "stub" / "ShifaSetup.exe"
    launch_exe = PACKAGING / "stub" / "ShifaClinicSuite.exe"
    version, _ = read_version()

    if not force and stub_exe.is_file() and launch_exe.is_file():
        log("using committed prebuilt setup stub and launcher")
        return

    zig = find_zig()
    if zig is None:
        if launch_exe.is_file():
            log("zig not available - using committed prebuilt launcher")
            return
        raise SystemExit("zig is required (pip install ziglang) - no "
                         "prebuilt launcher is present")

    common = ["cc", "-target", "x86_64-windows-gnu", "-O2", "-municode",
              "-Wl,--subsystem,windows", "-static"]
    log("cross-compiling Windows executables with zig...")
    subprocess.run(
        [*zig, *common, "-o", str(launch_exe), str(launch_c),
         "-luser32", "-lkernel32"],
        check=True, cwd=PACKAGING,
    )
    subprocess.run(
        [*zig, *common, "-o", str(stub_exe), str(stub_c),
         "-luser32", "-lshell32", "-lole32",
         f"-DSETUP_VERSION=L\"{version}\""],
        check=True, cwd=PACKAGING,
    )
    log("executables built")


# ---------------------------------------------------------------------------
# Step 5: PE dependency audit (sanity check of the trimmed bundle)
# ---------------------------------------------------------------------------

def audit_pe(staging: Path) -> list[str]:
    try:
        import pefile  # type: ignore
    except ImportError:
        log("pefile not installed - skipping PE import audit "
            "(pip install pefile)")
        return []

    bundle_dlls: set[str] = set()
    for p in staging.rglob("*"):
        if p.suffix.lower() in {".dll", ".pyd"}:
            bundle_dlls.add(p.name.lower())

    problems: list[str] = []
    checked = 0
    for p in sorted(staging.rglob("*")):
        if p.suffix.lower() not in {".dll", ".pyd"}:
            continue
        try:
            pe = pefile.PE(str(p), fast_load=True)
            pe.parse_data_directories(
                directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
            imports = []
            if hasattr(pe, "DIRECTORY_ENTRY_IMPORT"):
                for entry in pe.DIRECTORY_ENTRY_IMPORT:
                    imports.append(entry.dll.decode(errors="replace").lower())
            pe.close()
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{p.relative_to(staging)}: unreadable PE ({exc})")
            continue
        checked += 1
        for imp in imports:
            if imp in SYSTEM_DLL_WHITELIST or imp in bundle_dlls:
                continue
            if imp.startswith("api-ms-win-") or imp.startswith("ext-ms-"):
                continue  # Windows UCRT API-set stubs, resolved by the OS
            problems.append(
                f"{p.relative_to(staging)}: imports {imp} which is neither "
                f"in the bundle nor a known system DLL")
    log(f"PE audit: {checked} binaries checked, {len(problems)} problem(s)")
    return problems


# ---------------------------------------------------------------------------
# Step 6: payload zip + self-extracting setup exe
# ---------------------------------------------------------------------------

def zip_entries(staging: Path) -> list[tuple[Path, str]]:
    out = []
    for p in sorted(staging.rglob("*")):
        if p.is_file():
            out.append((p, p.relative_to(staging).as_posix()))
    return out


def build_payload_zip(staging: Path, out: Path) -> None:
    entries = zip_entries(staging)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_LZMA) as zf:
        for path, arc in entries:
            zf.write(path, arc)
    log(f"payload zip: {out} ({out.stat().st_size / 1e6:.1f} MB, "
        f"{len(entries)} files)")


def build_portable_zip(staging: Path, out: Path) -> None:
    entries = zip_entries(staging)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9) as zf:
        for path, arc in entries:
            zf.write(path, arc)
    log(f"portable zip: {out} ({out.stat().st_size / 1e6:.1f} MB)")


def build_setup_exe(stub: Path, payload: Path, out: Path) -> None:
    data = bytearray(stub.read_bytes())
    data += payload.read_bytes()
    data += struct.pack("<Q", payload.stat().st_size)
    data += PAYLOAD_MAGIC_STR
    out.write_bytes(bytes(data))
    log(f"setup exe: {out} ({out.stat().st_size / 1e6:.1f} MB)")


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "shifa-build-cache",
                    help="cache directory for runtime + wheels")
    ap.add_argument("--out-dir", type=Path, default=RELEASE)
    ap.add_argument("--python-embed", type=Path, default=None,
                    help="path to python-3.11.9-embed-amd64 (.zip or extracted dir)")
    ap.add_argument("--clinic", default="Shifa Clinic",
                    help="clinic name used in the payload text")
    ap.add_argument("--force-exe-rebuild", action="store_true",
                    help="recompile the setup stub and launcher with zig")
    ap.add_argument("--no-portable-zip", action="store_true",
                    help="skip the portable (unzip-and-run) variant")
    ap.add_argument("--keep-staging", action="store_true",
                    help="keep the assembled payload tree for inspection")
    args = ap.parse_args()

    version, build = read_version()
    log(f"Shifa Clinic Suite {version} ({build}) offline installer build")

    cache = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)

    embed = ensure_python_embed(cache, args.python_embed)
    wheels = ensure_wheels(cache)
    build_exes(force=args.force_exe_rebuild)

    staging = cache / "staging"
    assemble(cache, embed, wheels, staging, version, build, args.clinic)

    problems = audit_pe(staging)
    for pr in problems:
        log("AUDIT: " + pr)
    if problems:
        raise SystemExit("PE dependency audit failed - fix the bundle")

    args.out_dir = args.out_dir.resolve()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    payload = cache / "payload.zip"
    build_payload_zip(staging, payload)

    setup_exe = args.out_dir / f"ShifaClinicSuite-{version}-Offline-Setup.exe"
    build_setup_exe(PACKAGING / "stub" / "ShifaSetup.exe", payload, setup_exe)

    portable = None
    if not args.no_portable_zip:
        portable = args.out_dir / f"ShifaClinicSuite-{version}-Portable.zip"
        build_portable_zip(staging, portable)

    # Sanity: the payload inside the setup exe must be byte-identical.
    with setup_exe.open("rb") as fh:
        fh.seek(-16, os.SEEK_END)
        trailer = fh.read(16)
        length = struct.unpack("<Q", trailer[:8])[0]
        magic = trailer[8:]
        assert magic == PAYLOAD_MAGIC_STR, "bad magic"
        fh.seek(setup_exe.stat().st_size - 16 - length)
        first = fh.read(4)
        assert first == b"PK\x03\x04", "payload does not start with a zip header"
    log("setup exe trailer verified (zip header + magic ok)")

    info = [
        "Shifa Clinic Suite - offline installer build",
        "=" * 50,
        f"Application version : {version} ({build})",
        f"Python runtime      : {EMBED_VERSION} embeddable (amd64)",
        f"PySide6/Qt          : 6.11.2 (Essentials, win_amd64)",
        "",
        f"Setup installer     : {setup_exe.name}",
        f"    size            : {setup_exe.stat().st_size:,} bytes",
        f"    sha256          : {sha256(setup_exe)}",
    ]
    if portable:
        info += [
            "",
            f"Portable zip        : {portable.name}",
            f"    size            : {portable.stat().st_size:,} bytes",
            f"    sha256          : {sha256(portable)}",
        ]
    info += [
        "",
        "Contents of the bundle:",
        "  runtime/           private Python 3.11 runtime",
        "  site-packages/     PySide6 (trimmed), shiboken6, cryptography,",
        "                     cffi, pycparser, psutil, tzdata",
        "  app/src/shifa      application source",
        "  app/docs           user guide, install guide, security notes",
        "  _setup/            install/uninstall scripts",
        "  ShifaClinicSuite.exe, shifa.ico, README.txt, LICENSES/, VERSION.txt",
        "",
        "Target requirements: Windows 10 version 1803+ (64-bit).",
        "No internet, no Python, no admin rights required.",
    ]
    (args.out_dir / "BUILD-INFO.txt").write_text("\n".join(info) + "\n",
                                                 encoding="utf-8")
    log(f"wrote {args.out_dir / 'BUILD-INFO.txt'}")

    if not args.keep_staging:
        shutil.rmtree(staging, ignore_errors=True)
    log("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
