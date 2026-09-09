"""The scan pipeline.

    target (path | git URL)
      -> ensure_local (shallow clone if URL)
      -> collect_repo_facts
      -> select scanners (installed AND relevant)
      -> run each scanner, normalize to Finding
      -> dedupe (same scanner+rule+file+line+title)
      -> analyze (LLM or heuristic): explain + prioritize + architecture review
      -> attach AI commentary, sort by priority
      -> write Markdown / JSON / SARIF
      -> exit code from --fail-on policy
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from warden import __version__
from warden.clone import TargetError, cleanup_clone, ensure_local
from warden.config import (ConfigError, ProjectConfig, apply_suppressions,
                           in_excluded_path, load_config)
from warden.facts import RepoFacts, collect_repo_facts
from warden.llm import Analyzer, build_analyzer
from warden.models import (
    AnalysisResult,
    Finding,
    ScanReport,
    ScannerStatus,
    Severity,
)
from warden.report import write_reports
from warden.scanners import Scanner, ScannerError, instantiate

FAIL_LEVELS = {
    "critical": Severity.CRITICAL,
    "high": Severity.HIGH,
    "medium": Severity.MEDIUM,
    "low": Severity.LOW,
    "none": None,
}

ProgressFn = Callable[[str], None]


class OrchestrationError(Exception):
    pass


@dataclass
class ScanOptions:
    target: str = "."
    scanner_names: Optional[list[str]] = None
    out_dir: Path = Path("warden-report")
    formats: list[str] = field(default_factory=lambda: ["markdown", "json", "sarif"])
    llm_mode: str = "auto"
    model: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    fail_on: Optional[str] = None          # None -> project config -> "high"
    timeout: Optional[int] = None          # None -> project config -> scanner default
    max_details: Optional[int] = None      # None -> project config -> 150
    quiet: bool = False
    keep_clone: bool = False
    clone_timeout: int = 600
    config_path: Optional[Path] = None     # explicit warden.toml; None = auto-discover

    def resolved_fail_on(self, cfg: ProjectConfig) -> str:
        return self.fail_on or cfg.fail_on or "high"

    def resolved_max_details(self, cfg: ProjectConfig) -> int:
        return self.max_details if self.max_details is not None else (
            cfg.max_details if cfg.max_details is not None else 150)

    def resolved_scanners(self, cfg: ProjectConfig) -> Optional[list[str]]:
        return self.scanner_names or cfg.scanners

    def resolved_timeout(self, cfg: ProjectConfig) -> Optional[int]:
        return self.timeout if self.timeout is not None else cfg.timeout


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _progress(fn: Optional[ProgressFn], msg: str, quiet: bool) -> None:
    if fn and not quiet:
        fn(msg)


def run_scan(opts: ScanOptions, progress: Optional[ProgressFn] = None) -> ScanReport:
    started = _now()
    t0 = time.monotonic()

    # 1. Get the code. ------------------------------------------------- #
    _progress(progress, f"Acquiring {opts.target!r} ...", opts.quiet)
    root, cloned, tmp_root = ensure_local(opts.target, clone_timeout=opts.clone_timeout)
    try:
        return _run_on_root(root, opts, progress, started, t0)
    finally:
        if cloned and not opts.keep_clone:
            cleanup_clone(tmp_root)


def _run_on_root(
    root: Path,
    opts: ScanOptions,
    progress: Optional[ProgressFn],
    started: str,
    t0: float,
) -> ScanReport:
    # 1b. Project config (warden.toml). -------------------------------- #
    try:
        cfg = load_config(opts.config_path, root)
    except ConfigError as exc:
        raise OrchestrationError(str(exc))
    if cfg.fail_on is not None and cfg.fail_on not in FAIL_LEVELS:
        raise OrchestrationError(
            f"project config: invalid [scan].fail_on '{cfg.fail_on}' "
            f"(choose from {', '.join(sorted(FAIL_LEVELS))})")
    if cfg.source:
        _progress(progress,
                  f"Loaded {cfg.source} ({len(cfg.suppressions)} suppression(s))",
                  opts.quiet)

    # 2. Fingerprint. --------------------------------------------------- #
    facts: RepoFacts = collect_repo_facts(root)
    _progress(progress,
              f"Repo {facts.name}: {facts.loc} LOC, languages="
              f"{list(facts.languages) or 'none'}, manifests={list(facts.manifests) or 'none'}",
              opts.quiet)

    # 3. Select scanners. ---------------------------------------------- #
    scanners = instantiate(opts.resolved_scanners(cfg),
                           timeout=opts.resolved_timeout(cfg))
    statuses: list[ScannerStatus] = []
    active: list[Scanner] = []
    for sc in scanners:
        ok, reason = sc.available()
        if not ok:
            statuses.append(ScannerStatus(sc.name, sc.display_name, "skipped", reason,
                                          install_hint=sc.install_hint))
            _progress(progress, f"  skip {sc.display_name} ({reason})", opts.quiet)
            continue
        if not sc.applies(facts):
            statuses.append(ScannerStatus(sc.name, sc.display_name, "skipped",
                                          "not relevant for this repo",
                                          install_hint=sc.install_hint))
            _progress(progress, f"  skip {sc.display_name} (not relevant)", opts.quiet)
            continue
        active.append(sc)

    # 4. Run scanners. -------------------------------------------------- #
    findings: list[Finding] = []
    warnings: list[str] = []

    for sc in active:
        _progress(progress, f"  run  {sc.display_name} ...", opts.quiet)
        t1 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=f"warden-{sc.name}-") as workdir:
            try:
                got = sc.run(root, Path(workdir))
            except ScannerError as exc:
                statuses.append(ScannerStatus(
                    sc.name, sc.display_name, "error", str(exc),
                    install_hint=sc.install_hint,
                    duration_s=round(time.monotonic() - t1, 2),
                ))
                warnings.append(f"{sc.display_name}: {exc}")
                _progress(progress, f"  FAIL {sc.display_name}: {exc}", opts.quiet)
                continue
            statuses.append(ScannerStatus(
                sc.name, sc.display_name, "ran", "", findings=len(got),
                duration_s=round(time.monotonic() - t1, 2),
            ))
            findings.extend(got)
            _progress(progress, f"  done {sc.display_name}: {len(got)} finding(s)",
                      opts.quiet)

    if not active:
        warnings.append("No scanners were available to run - install tools "
                        "(`warden doctor` shows what is missing).")

    # 5. Dedupe. --------------------------------------------------------- #
    findings = _dedupe(findings)

    # 5a. Excluded paths (scope control, e.g. vendored third-party code).
    if cfg.exclude:
        before = len(findings)
        findings = [f for f in findings
                    if not in_excluded_path(f.file, cfg.exclude)]
        if len(findings) < before:
            _progress(progress,
                      f"  excluded {before - len(findings)} finding(s) in "
                      f"{', '.join(cfg.exclude)}",
                      opts.quiet)

    # 5b. Project suppressions (visible in the report, out of the verdict).
    findings, suppressed = apply_suppressions(findings, cfg.suppressions)

    # 6. Analyze. --------------------------------------------------------- #
    _progress(progress, "Analyzing findings ...", opts.quiet)
    analyzer: Analyzer = build_analyzer(opts.llm_mode, model=opts.model,
                                        base_url=opts.base_url, api_key=opts.api_key)
    _progress(progress, f"  analyzer: {analyzer.name}", opts.quiet)
    analysis = analyzer.analyze(findings, facts)
    for f in findings:
        fp = f.fingerprint()
        if fp in analysis.explanations:
            f.ai_explanation = analysis.explanations[fp]
        if fp in analysis.priorities:
            f.ai_priority, f.ai_rationale = analysis.priorities[fp]

    # 7. Order: AI priority first (fall back to severity). ---------------- #
    findings.sort(key=lambda f: (
        f.ai_priority if f.ai_priority is not None else -1,
    ), reverse=True)
    findings.sort(key=lambda f: (
        0 if f.ai_priority is not None else 1,
        -(f.ai_priority or 0),
        f.severity.rank,
        f.file or "",
        f.line or 0,
    ))

    # 8. Report. ---------------------------------------------------------- #
    finished = _now()
    report = ScanReport(
        repo=facts.name,
        remote=facts.remote,
        commit=facts.commit,
        started=started,
        finished=finished,
        duration_s=round(time.monotonic() - t0, 2),
        facts=facts.to_dict(),
        findings=findings,
        suppressed=[{"finding": f, "note": note} for f, note in suppressed],
        scanners=statuses,
        analysis=analysis,
        warnings=warnings,
        config_source=cfg.source,
        fail_on=opts.resolved_fail_on(cfg),
        max_details=opts.resolved_max_details(cfg),
    )
    report.reports = write_reports(report, Path(opts.out_dir), opts.formats)
    return report


def exit_code_for(report: ScanReport, fail_on: str) -> int:
    """0 = within policy, 1 = policy violated, 2 = nothing could be scanned."""
    if fail_on not in FAIL_LEVELS:
        raise OrchestrationError(f"unknown --fail-on '{fail_on}'")
    threshold = FAIL_LEVELS[fail_on]
    if threshold is None:
        return 0
    if any(f.severity.rank <= threshold.rank for f in report.findings):
        return 1
    if all(s.status != "ran" for s in report.scanners) and report.findings:
        return 2
    if all(s.status != "ran" for s in report.scanners) and not report.scanners:
        return 2
    return 0


def _dedupe(findings: list[Finding]) -> list[Finding]:
    seen: dict[str, Finding] = {}
    for f in findings:
        fp = f.fingerprint()
        if fp in seen:
            keep = seen[fp]
            # Keep the more severe / more confident duplicate.
            if f.severity.rank < keep.severity.rank:
                f.extra = {**f.extra, **keep.extra}
                seen[fp] = f
            elif f.confidence is not None and (
                keep.confidence is None or f.confidence > keep.confidence
            ):
                f.extra = {**f.extra, **keep.extra}
                seen[fp] = f
        else:
            seen[fp] = f
    return list(seen.values())


__all__ = ["OrchestrationError", "ScanOptions", "exit_code_for", "run_scan",
           "ProgressFn", "AnalysisResult", "Finding", "ScanReport", "Scanner",
           "Severity", "TargetError", "__version__", "sys"]
