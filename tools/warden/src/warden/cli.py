"""Warden command line.

    warden scan [target] [options]   scan a path or git URL
    warden doctor                    show which scanners are installed

Exit codes: 0 = within policy, 1 = findings at/above --fail-on, 2 = fatal.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from warden import __version__
from warden.orchestration_helpers import (
    parse_comma_list,
    validate_formats,
    validate_scanner_names,
)
from warden.clone import TargetError
from warden.orchestrator import (
    FAIL_LEVELS,
    OrchestrationError,
    ScanOptions,
    exit_code_for,
    run_scan,
)
from warden.scanners import ALL_SCANNERS


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="warden",
        description="Warden - AI-powered automated security scanner for "
                    "GitHub repositories.",
    )
    p.add_argument("--version", action="version", version=f"warden {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="scan a repository (local path or git URL)")
    s.add_argument("target", nargs="?", default=".",
                   help="local path or git URL (default: current directory)")
    s.add_argument("--scanners", default=None,
                   help=f"comma list; default: all known "
                        f"({', '.join(cls.name for cls in ALL_SCANNERS)})")
    s.add_argument("--out", default="warden-report",
                   help="output directory (default: ./warden-report)")
    s.add_argument("--format", default="markdown,json,sarif",
                   help="comma list of: markdown,json,sarif")
    s.add_argument("--config", default=None,
                   help="path to a warden.toml project config (default: "
                        "auto-discover warden.toml/.warden.toml in the target)")
    s.add_argument("--llm", choices=["auto", "llm", "off"], default="auto",
                   help="analysis backend: auto (LLM if WARDEN_API_KEY set), "
                        "llm (require LLM), off (offline heuristics only)")
    s.add_argument("--model", default=None,
                   help="LLM model (default: $WARDEN_MODEL or gpt-4o-mini)")
    s.add_argument("--base-url", default=None,
                   help="OpenAI-compatible base URL (default: $WARDEN_BASE_URL "
                        "or https://api.openai.com/v1)")
    s.add_argument("--fail-on", choices=sorted(FAIL_LEVELS), default=None,
                   help="fail (exit 1) when findings at/above this severity "
                        "(default: warden.toml [scan].fail_on, else 'high'; "
                        "'none' = info mode)")
    s.add_argument("--timeout", type=int, default=None,
                   help="per-scanner timeout in seconds (default: warden.toml, "
                        "else 300; 600 for semgrep/pip-audit/trivy/checkov)")
    s.add_argument("--max-details", type=int, default=None,
                   help="max findings rendered in detail in Markdown "
                        "(default: warden.toml, else 150)")
    s.add_argument("--clone-timeout", type=int, default=600,
                   help="timeout for git clone of URL targets (default 600s)")
    s.add_argument("--keep-clone", action="store_true",
                   help="keep the temporary clone of a URL target")
    s.add_argument("--json-summary", action="store_true",
                   help="print a machine-readable summary JSON to stdout at the end")
    s.add_argument("-q", "--quiet", action="store_true", help="suppress progress")

    d = sub.add_parser("doctor", help="show scanner availability on this machine")
    return p


def cmd_doctor() -> int:
    print(f"warden {__version__} - scanner availability\n")
    missing = 0
    for cls in ALL_SCANNERS:
        sc = cls()
        ok, reason = sc.available()
        mark = "OK      " if ok else "MISSING "
        if not ok:
            missing += 1
        print(f"  [{mark}] {sc.name:<14} {sc.display_name}")
        if not ok:
            print(f"             install: {sc.install_hint}")
    print()
    print(f"{len(ALL_SCANNERS) - missing}/{len(ALL_SCANNERS)} scanners available."
          + ("  (a scan still works with fewer - Warden skips what is missing)"
             if missing else ""))
    return 0


def cmd_scan(args: argparse.Namespace) -> int:
    try:
        scanner_names = parse_comma_list(args.scanners) if args.scanners else None
        if scanner_names:
            validate_scanner_names(scanner_names)
        formats = validate_formats(parse_comma_list(args.format))
    except ValueError as exc:
        print(f"[warden] ERROR: {exc}", file=sys.stderr)
        return 2

    opts = ScanOptions(
        target=args.target,
        scanner_names=scanner_names,
        out_dir=Path(args.out),
        formats=formats,
        llm_mode=args.llm,
        model=args.model,
        base_url=args.base_url,
        fail_on=args.fail_on,
        timeout=args.timeout,
        max_details=args.max_details,
        quiet=args.quiet,
        keep_clone=args.keep_clone,
        clone_timeout=args.clone_timeout,
        config_path=Path(args.config) if args.config else None,
    )
    try:
        report = run_scan(
            opts,
            progress=lambda m: print(f"[warden] {m}", file=sys.stderr, flush=True),
        )
    except (OrchestrationError, ValueError, TargetError) as exc:
        print(f"[warden] ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - last-resort guard for clean UX
        print(f"[warden] UNEXPECTED ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    code = exit_code_for(report, report.fail_on)
    counts = report.counts()
    verdict_counts = (f"{counts['CRITICAL']} critical, {counts['HIGH']} high, "
                      f"{counts['MEDIUM']} medium, {counts['LOW']} low, "
                      f"{counts['INFO']} info")
    print(f"\nWarden scan of {report.repo}: {sum(counts.values())} finding(s) "
          f"({verdict_counts}) - exit {code}")
    for fmt, path in report.reports.items():
        print(f"  {fmt:<10} {path}")
    if args.json_summary:
        summary = report.to_dict()
        summary.pop("findings", None)  # keep stdout small; full data in the JSON file
        print("\n" + json.dumps(summary, indent=2, ensure_ascii=False))
    return code


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "doctor":
            return cmd_doctor()
        return cmd_scan(args)
    except KeyboardInterrupt:
        print("\n[warden] interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
