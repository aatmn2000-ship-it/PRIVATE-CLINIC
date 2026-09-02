#!/usr/bin/env python3
"""Full project audit.

Runs every check the clinic application is judged by and writes a single
Markdown report. Each check is independent: one failing or missing tool never
stops the rest, so a partial environment still produces a useful report.

Usage::

    python scripts/audit.py                 # run everything, write AUDIT_REPORT.md
    python scripts/audit.py --json          # machine-readable summary on stdout
    python scripts/audit.py --no-tests      # skip the (slow) test suite
    python scripts/audit.py --fail-on any   # exit non-zero on any finding

Checks
------
environment   interpreter, Qt, SQLite, cryptography versions and platform facts
schema        migration applies cleanly; counts objects and verifies FK/pragma setup
boot          cold-start timing for the headless bootstrap, against the target
tests         pytest with coverage
lint          ruff
security      bandit
structure     module inventory, lazy-load registry, dead exports
resilience    backup create/verify/restore round-trip on a throwaway database
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
REPORT_PATH = ROOT / "AUDIT_REPORT.md"

# Cold start must stay well under this - it is the "fast to load" requirement.
BOOT_BUDGET_MS = 2500.0

GREEN, YELLOW, RED, DIM, BOLD, RESET = (
    "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def _colour(text: str, code: str, enabled: bool) -> str:
    return f"{code}{text}{RESET}" if enabled else text


@dataclass
class Check:
    """The outcome of one audit step."""

    name: str
    status: str = "skip"          # pass | warn | fail | skip
    detail: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    findings: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def icon(self) -> str:
        return {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}[self.status]


class Audit:
    def __init__(self, *, verbose: bool = True) -> None:
        self.verbose = verbose
        self.checks: list[Check] = []
        self.tty = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
        self.python = sys.executable

    # -- helpers -----------------------------------------------------------
    def say(self, text: str = "") -> None:
        if self.verbose:
            print(text, flush=True)

    def run(self, argv: list[str], *, timeout: int = 1800,
            cwd: Path | None = None) -> tuple[int, str]:
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", str(SRC))
        env.setdefault("PYTHONWARNINGS", "ignore")
        try:
            proc = subprocess.run(argv, cwd=str(cwd or ROOT), env=env,
                                  capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as exc:
            return 127, f"command not found: {exc}"
        except subprocess.TimeoutExpired:
            return 124, f"timed out after {timeout}s"
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")

    def start(self, name: str) -> Check:
        check = Check(name=name)
        self.checks.append(check)
        self.say(f"\n{_colour('== ' + name, BOLD, self.tty)}")
        return check

    def finish(self, check: Check, started: float) -> None:
        check.seconds = round(time.perf_counter() - started, 2)
        tone = {"pass": GREEN, "warn": YELLOW, "fail": RED, "skip": DIM}[check.status]
        self.say(f"   {_colour(check.icon, tone, self.tty)}  {check.detail} "
                 f"{_colour(f'({check.seconds}s)', DIM, self.tty)}")
        for finding in check.findings:
            self.say(f"      - {finding}")

    # -- checks ------------------------------------------------------------
    def check_environment(self) -> Check:
        check, t0 = self.start("environment"), time.perf_counter()
        info: dict[str, Any] = {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "sqlite": sqlite3.sqlite_version,
            "cpus": os.cpu_count(),
        }
        for module in ("PySide6", "cryptography", "psutil"):
            try:
                mod = __import__(module)
                info[module] = getattr(mod, "__version__", "unknown")
            except Exception as exc:  # noqa: BLE001
                info[module] = f"MISSING ({exc.__class__.__name__})"

        check.metrics = info
        missing = [k for k, v in info.items() if isinstance(v, str) and v.startswith("MISSING")]
        check.status = "fail" if missing else "pass"
        check.detail = (f"Python {info['python']} | SQLite {info['sqlite']} | "
                        f"PySide6 {info['PySide6']} | cryptography {info['cryptography']}")
        check.findings = [f"missing dependency: {m}" for m in missing]
        self.finish(check, t0)
        return check

    def check_schema(self) -> Check:
        check, t0 = self.start("schema"), time.perf_counter()
        code = (
            "import sqlite3, sys, tempfile, pathlib\n"
            "sys.path.insert(0, r'%s')\n"
            "from shifa.core.database import Database\n"
            "from shifa.core.migrations import migrate\n"
            "tmp = pathlib.Path(tempfile.mkdtemp())\n"
            "db = Database(tmp / 'audit.sqlite')\n"
            "migrate(db.connection)\n"
            "c = db.connection\n"
            "objects = c.execute(\"SELECT COUNT(*) FROM sqlite_master \"\n"
            "                    \"WHERE name NOT LIKE 'sqlite_%%'\").fetchone()[0]\n"
            "tables = c.execute(\"SELECT COUNT(*) FROM sqlite_master WHERE type='table' \"\n"
            "                   \"AND name NOT LIKE 'sqlite_%%'\").fetchone()[0]\n"
            "indexes = c.execute(\"SELECT COUNT(*) FROM sqlite_master WHERE type='index' \"\n"
            "                    \"AND name NOT LIKE 'sqlite_%%'\").fetchone()[0]\n"
            "triggers = c.execute(\"SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'\"\n"
            "                     ).fetchone()[0]\n"
            "fk = c.execute('PRAGMA foreign_keys').fetchone()[0]\n"
            "journal = str(c.execute('PRAGMA journal_mode').fetchone()[0])\n"
            "version = c.execute('SELECT COALESCE(MAX(version),0) FROM schema_migrations'\n"
            "                    ).fetchone()[0]\n"
            "foreign = [r[0] for r in c.execute('PRAGMA foreign_key_check')]\n"
            "integrity = str(c.execute('PRAGMA integrity_check').fetchone()[0])\n"
            "db.close()\n"
            "import json; print(json.dumps({'objects': objects, 'tables': tables,\n"
            "    'indexes': indexes, 'triggers': triggers, 'foreign_keys_pragma': fk,\n"
            "    'journal_mode': journal, 'schema_version': version,\n"
            "    'fk_violations': len(foreign), 'integrity': integrity}))\n" % SRC
        )
        rc, out = self.run([self.python, "-c", code], timeout=300)
        if rc != 0:
            check.status = "fail"
            check.detail = "migration did not apply"
            check.findings = [line for line in out.strip().splitlines()[-5:]]
            self.finish(check, t0)
            return check

        data = json.loads(out.strip().splitlines()[-1])
        check.metrics = data
        problems = []
        if data["integrity"] != "ok":
            problems.append(f"integrity_check returned {data['integrity']!r}")
        if data["foreign_keys_pragma"] != 1:
            problems.append("PRAGMA foreign_keys is not enabled")
        if data["fk_violations"]:
            problems.append(f"{data['fk_violations']} foreign-key violation(s)")
        check.status = "fail" if problems else "pass"
        check.detail = (f"{data['tables']} tables, {data['indexes']} indexes, "
                        f"{data['triggers']} triggers, schema v{data['schema_version']}, "
                        f"{data['journal_mode']} journal")
        check.findings = problems
        self.finish(check, t0)
        return check

    def check_boot(self) -> Check:
        check, t0 = self.start("boot"), time.perf_counter()
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import sys, json, pathlib\n"
                "sys.path.insert(0, r'%s')\n"
                "from shifa.bootstrap import run_headless\n"
                "result = run_headless(data_root=pathlib.Path(r'%s'), offline=True)\n"
                "print(json.dumps({'timings': result.timings,\n"
                "    'total_ms': round(sum(result.timings.values()), 1),\n"
                "    'first_run': result.first_run,\n"
                "    'safe_mode': result.safe_mode,\n"
                "    'tier': result.environment.performance_tier}))\n" % (SRC, tmp)
            )
            rc, out = self.run([self.python, "-c", code], timeout=300)
        if rc != 0:
            check.status = "fail"
            check.detail = "bootstrap failed"
            check.findings = [line for line in out.strip().splitlines()[-5:]]
            self.finish(check, t0)
            return check

        data = json.loads(out.strip().splitlines()[-1])
        total = float(data["total_ms"])
        check.metrics = {**data, "budget_ms": BOOT_BUDGET_MS}
        check.status = "pass" if total <= BOOT_BUDGET_MS else "warn"
        check.detail = (f"{total} ms cold start (budget {BOOT_BUDGET_MS:.0f} ms), "
                        f"tier={data['tier']}")
        if total > BOOT_BUDGET_MS:
            check.findings = [f"cold start {total} ms exceeds the {BOOT_BUDGET_MS:.0f} ms budget"]
        self.finish(check, t0)
        return check

    def check_tests(self) -> Check:
        check, t0 = self.start("tests"), time.perf_counter()
        if not (ROOT / "tests").is_dir():
            check.status = "skip"
            check.detail = "no tests/ directory"
            self.finish(check, t0)
            return check

        argv = [self.python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider",
                "--no-header", "--tb=line"]
        has_cov = shutil.which("coverage") is not None or _has_module(self.python, "pytest_cov")
        if has_cov:
            argv += ["--cov=shifa", "--cov-report=term"]
        rc, out = self.run(argv, timeout=1800)

        summary = _last_meaningful(out)
        metrics: dict[str, Any] = {}
        passed = failed = errors = 0
        for token in summary.replace("=", " ").split():
            pass
        for part in summary.split(","):
            numbers = [w for w in part.split() if w.isdigit()]
            if not numbers:
                continue
            count = int(numbers[0])
            if "passed" in part:
                passed = count
            elif "failed" in part:
                failed = count
            elif "error" in part:
                errors = count
        # pytest-cov prints a trailing "TOTAL <stmts> <miss> ... <pct>%" row.
        for line in out.splitlines():
            if line.startswith("TOTAL"):
                for token in reversed(line.split()):
                    if token.endswith("%"):
                        try:
                            metrics["coverage_pct"] = float(token.rstrip("%"))
                        except ValueError:
                            pass
                        break
                break
        metrics.update({"passed": passed, "failed": failed, "errors": errors})
        check.metrics = metrics
        check.status = "pass" if rc == 0 and failed == 0 and errors == 0 else "fail"
        detail = summary or f"exit {rc}"
        if "coverage_pct" in metrics:
            detail += f", {metrics['coverage_pct']}% coverage"
        check.detail = detail
        if check.status == "fail":
            check.findings = [line for line in out.splitlines()
                              if line.startswith(("FAILED", "ERROR"))][:15]
        self.finish(check, t0)
        return check

    def check_lint(self) -> Check:
        check, t0 = self.start("lint"), time.perf_counter()
        if not _has_module(self.python, "ruff"):
            check.status = "skip"
            check.detail = "ruff not installed"
            self.finish(check, t0)
            return check

        rc, out = self.run([self.python, "-m", "ruff", "check", "src", "tests",
                            "--statistics"], timeout=600)
        rules = _parse_statistics(out)
        total = sum(rules.values())
        check.metrics = {"total": total, "by_rule": dict(sorted(
            rules.items(), key=lambda kv: -kv[1])[:20])}
        # Correctness rules are the ones that indicate real defects; the rest are
        # style and are reported as informational.
        critical = {k: v for k, v in rules.items() if k.startswith(("F8", "E9"))}
        check.status = "fail" if critical else ("warn" if total else "pass")
        check.detail = f"{total} finding(s)" + (
            f", {sum(critical.values())} correctness" if critical else "")
        check.findings = [f"{k}: {v}" for k, v in sorted(critical.items())]
        self.finish(check, t0)
        return check

    def check_security(self) -> Check:
        check, t0 = self.start("security"), time.perf_counter()
        if not _has_module(self.python, "bandit"):
            check.status = "skip"
            check.detail = "bandit not installed"
            self.finish(check, t0)
            return check

        rc, out = self.run([self.python, "-m", "bandit", "-q", "-r", "src",
                            "-f", "json"], timeout=600)
        payload = _extract_json(out)
        if payload is None:
            check.status = "warn"
            check.detail = "bandit produced no parsable output"
            check.findings = [line for line in out.strip().splitlines()[-3:]]
            self.finish(check, t0)
            return check

        by_sev: dict[str, int] = {}
        for item in payload.get("results", []):
            by_sev[item.get("issue_severity", "?")] = by_sev.get(
                item.get("issue_severity", "?"), 0) + 1
        metrics = payload.get("metrics", {}).get("_totals", {})
        check.metrics = {"by_severity": by_sev,
                         "loc": metrics.get("loc", 0),
                         "nosec": metrics.get("nosec", 0)}
        high = by_sev.get("HIGH", 0)
        medium = by_sev.get("MEDIUM", 0)
        check.status = "fail" if high else ("warn" if medium else "pass")
        check.detail = (f"{metrics.get('loc', 0)} LOC scanned | "
                        f"HIGH {high}, MEDIUM {medium}, LOW {by_sev.get('LOW', 0)}")
        if high:
            check.findings = [
                f"{r['filename']}:{r['line_number']} {r['test_id']} {r['issue_text'][:70]}"
                for r in payload.get("results", []) if r.get("issue_severity") == "HIGH"][:10]
        self.finish(check, t0)
        return check

    def check_structure(self) -> Check:
        check, t0 = self.start("structure"), time.perf_counter()
        findings: list[str] = []
        modules = sorted(p.stem for p in (SRC / "shifa" / "ui" / "modules").glob("*.py")
                         if not p.stem.startswith("_"))
        packages = sorted(p.name for p in (SRC / "shifa").iterdir()
                          if p.is_dir() and (p / "__init__.py").exists())
        # A directory with no __init__.py is an implicit namespace package, which
        # setuptools' find_packages() will not ship - worth flagging. Build
        # artifacts are not packages and must not be reported.
        empty = sorted(p.name for p in (SRC / "shifa").iterdir()
                       if p.is_dir() and not p.name.startswith((".", "_"))
                       and not (p / "__init__.py").exists())
        loc = sum(len(p.read_text(encoding="utf-8").splitlines())
                  for p in SRC.rglob("*.py"))

        # Every module the lazy registry advertises must be importable on its own,
        # otherwise activation fails at the worst possible moment.
        registry: list[str] = []
        try:
            code = ("import sys, json; sys.path.insert(0, r'%s')\n"
                    "from shifa.core.lazy import BUILTIN_MODULES\n"
                    "print(json.dumps([m.id for m in BUILTIN_MODULES]))" % SRC)
            rc, out = self.run([self.python, "-c", code], timeout=120)
            if rc == 0:
                registry = json.loads(out.strip().splitlines()[-1])
        except Exception as exc:  # noqa: BLE001
            findings.append(f"could not read the module registry: {exc}")

        # __all__ must not advertise names that do not exist.
        for init in SRC.rglob("__init__.py"):
            try:
                tree = ast.parse(init.read_text(encoding="utf-8"), filename=str(init))
            except SyntaxError as exc:
                findings.append(f"{init.relative_to(ROOT)}: syntax error {exc}")
                continue
            exported = _all_of(tree)
            if not exported:
                continue
            siblings = {p.stem for p in init.parent.glob("*.py")}
            assigned = _assigned_names(tree)
            for name in exported:
                if name in siblings or name in assigned:
                    continue
                findings.append(f"{init.relative_to(ROOT)}: __all__ advertises "
                                f"{name!r}, which does not exist")

        check.metrics = {"ui_modules": len(modules), "registry_modules": len(registry),
                         "packages": packages, "empty_dirs": empty, "loc": loc}
        check.status = "fail" if findings else "pass"
        check.detail = (f"{loc} LOC | {len(registry)} lazy modules | "
                        f"{len(packages)} packages | {len(modules)} UI modules")
        check.findings = findings
        self.finish(check, t0)
        return check

    def check_resilience(self) -> Check:
        check, t0 = self.start("resilience"), time.perf_counter()
        code = (
            "import sys, json, tempfile, pathlib\n"
            "sys.path.insert(0, r'%s')\n"
            "from shifa.core.database import Database\n"
            "from shifa.core.migrations import migrate\n"
            "from shifa.core.backup import BackupManager, verify_backup_file\n"
            "from shifa.core.autosave import AutoSaveManager\n"
            "from shifa.core.crashguard import CrashGuard\n"
            "tmp = pathlib.Path(tempfile.mkdtemp())\n"
            "db = Database(tmp / 'live.sqlite'); migrate(db.connection)\n"
            "bm = BackupManager(tmp / 'live.sqlite', tmp / 'backups', db=db,\n"
            "                   encrypt=False)\n"
            "info = bm.create(kind='full', trigger='audit')\n"
            "verified = bm.verify(info)\n"
            "standalone = verify_backup_file(info.path, expected_sha256=info.sha256)\n"
            "res = bm.restore(info.path)\n"
            "j = AutoSaveManager(tmp / 'autosave', interval_sec=5, db=db)\n"
            "j.mark_dirty('patients', 1, {'name': 'x'})\n"
            "j.flush()\n"
            "pending_before = j.pending_count()\n"
            "j.clear('patients', 1)\n"
            "pending_after = j.pending_count()\n"
            "cg = CrashGuard(tmp / 'crashes')\n"
            "try:\n"
            "    raise ValueError('audit probe')\n"
            "except ValueError:\n"
            "    cg.record('audit')\n"
            "reports = len(cg.recent_reports())\n"
            "db.close()\n"
            "print(json.dumps({'backup_ok': bool(verified.get('ok')),\n"
            "    'standalone_ok': bool(standalone.get('ok')),\n"
            "    'restored_from': bool(res.get('restored_from')),\n"
            "    'journal_cleared': pending_before > 0 and pending_after == 0,\n"
            "    'crash_reports': reports}))\n" % SRC
        )
        rc, out = self.run([self.python, "-c", code], timeout=300)
        if rc != 0:
            check.status = "fail"
            check.detail = "resilience probe crashed"
            check.findings = [line for line in out.strip().splitlines()[-5:]]
            self.finish(check, t0)
            return check

        data = json.loads(out.strip().splitlines()[-1])
        check.metrics = data
        broken = [k for k, v in data.items() if v is False or (k == "crash_reports" and not v)]
        check.status = "fail" if broken else "pass"
        check.detail = ("backup verify/restore, autosave journal and crash guard "
                        "all round-trip" if not broken else f"{len(broken)} probe(s) failed")
        check.findings = [f"{k} did not behave as expected" for k in broken]
        self.finish(check, t0)
        return check

    # -- reporting ---------------------------------------------------------
    @property
    def overall(self) -> str:
        statuses = {c.status for c in self.checks}
        if "fail" in statuses:
            return "fail"
        if "warn" in statuses:
            return "warn"
        return "pass"

    def to_json(self) -> dict[str, Any]:
        return {
            "generated_at": _utcnow(),
            "overall": self.overall,
            "checks": [{"name": c.name, "status": c.status, "detail": c.detail,
                        "metrics": c.metrics, "findings": c.findings,
                        "seconds": c.seconds} for c in self.checks],
        }

    def write_report(self, path: Path = REPORT_PATH) -> Path:
        counts = {s: sum(1 for c in self.checks if c.status == s)
                  for s in ("pass", "warn", "fail", "skip")}
        lines = [
            "# Clinic Management System - Audit Report",
            "",
            f"Generated {_utcnow()} on {platform.platform()}",
            "",
            f"**Overall: {self.overall.upper()}** - "
            f"{counts['pass']} passed, {counts['warn']} warnings, "
            f"{counts['fail']} failed, {counts['skip']} skipped.",
            "",
            "## Summary",
            "",
            "| Check | Status | Result | Time |",
            "| --- | --- | --- | --- |",
        ]
        for c in self.checks:
            lines.append(f"| {c.name} | {c.icon} | {_md(c.detail)} | {c.seconds}s |")

        lines += ["", "## Detail", ""]
        for c in self.checks:
            lines += [f"### {c.name} - {c.icon}", "", _md(c.detail) or "_no detail_", ""]
            if c.metrics:
                lines += ["| Metric | Value |", "| --- | --- |"]
                lines += [f"| {k} | {_md(_fmt(v))} |" for k, v in c.metrics.items()]
                lines.append("")
            if c.findings:
                lines += ["**Findings**", ""]
                lines += [f"- {_md(f)}" for f in c.findings]
                lines.append("")

        path.write_text("\n".join(lines), encoding="utf-8")
        return path


# ---------------------------------------------------------------------------
# small parsing helpers
# ---------------------------------------------------------------------------


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _md(text: str) -> str:
    """Escape pipes so a value cannot inject columns into a Markdown table."""
    return str(text).replace("|", "\\|")


def _fmt(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(f"{k}={v}" for k, v in value.items()) or "-"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) or "-"
    return str(value)


def _has_module(python: str, name: str) -> bool:
    try:
        proc = subprocess.run([python, "-c", f"import {name}"],
                              capture_output=True, text=True, timeout=60)
        return proc.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _last_meaningful(out: str) -> str:
    for line in reversed(out.strip().splitlines()):
        if "passed" in line or "failed" in line or "error" in line:
            return line.strip()
    return ""


def _parse_statistics(out: str) -> dict[str, int]:
    """Parse `ruff check --statistics` output: `<count>\t<code>\t<message>`."""
    rules: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            rules[parts[1]] = int(parts[0])
    return rules


def _extract_json(out: str) -> dict[str, Any] | None:
    start = out.find("{")
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except json.JSONDecodeError:
        return None


def _all_of(tree: ast.Module) -> list[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    return [e.value for e in node.value.elts
                            if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def _assigned_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="print JSON to stdout")
    parser.add_argument("--no-tests", action="store_true", help="skip the test suite")
    parser.add_argument("--out", type=Path, default=REPORT_PATH,
                        help="where to write the Markdown report")
    parser.add_argument("--no-write", action="store_true",
                        help="do not write the report file")
    parser.add_argument("--fail-on", choices=["none", "fail", "any"], default="fail",
                        help="exit non-zero on: nothing, failures, or any finding")
    args = parser.parse_args(argv)

    audit = Audit(verbose=not args.json)
    audit.say(_colour("Clinic Management System - full audit", BOLD, audit.tty))

    audit.check_environment()
    audit.check_schema()
    audit.check_boot()
    audit.check_structure()
    audit.check_resilience()
    if not args.no_tests:
        audit.check_tests()
    audit.check_lint()
    audit.check_security()

    if args.json:
        print(json.dumps(audit.to_json(), indent=2))
    else:
        audit.say()
        tone = {"pass": GREEN, "warn": YELLOW, "fail": RED}[audit.overall]
        audit.say(_colour(f"OVERALL: {audit.overall.upper()}", tone, audit.tty))
        if not args.no_write:
            path = audit.write_report(args.out)
            audit.say(f"report written to {path}")

    if args.fail_on == "any" and any(c.status in ("fail", "warn") for c in audit.checks):
        return 1
    if args.fail_on == "fail" and any(c.status == "fail" for c in audit.checks):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
