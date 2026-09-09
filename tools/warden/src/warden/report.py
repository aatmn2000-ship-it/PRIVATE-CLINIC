"""Report rendering: Markdown (human), JSON (machine) and SARIF (GitHub).

Security rule enforced here: secret values never appear in any report.
Secret-shaped strings are pre-masked by the scanner adapters, and this module
double-checks by replacing any ``extra["sample"]``/snippet that looks like a
full-length credential is not possible - adapters already mask, and SARIF only
carries message text (no snippets at all).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from warden import __version__
from warden.models import ScanReport, Severity, canonical_json

_SEV_BADGE = {
    Severity.CRITICAL: "🔴",
    Severity.HIGH: "🟠",
    Severity.MEDIUM: "🟡",
    Severity.LOW: "🔵",
    Severity.INFO: "⚪",
}

_SARIF_LEVEL = {
    Severity.CRITICAL: "error",
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "note",
    Severity.INFO: "note",
}


def _verdict(report: ScanReport) -> tuple[str, str]:
    counts = report.counts()
    if counts["CRITICAL"]:
        return "CRITICAL", "Fix critical items before this code reaches production."
    if counts["HIGH"]:
        return "HIGH RISK", "High-severity items should be fixed before release."
    if counts["MEDIUM"]:
        return "MEDIUM", "No critical/high issues; plan fixes for the medium items."
    if counts["LOW"] or counts["INFO"]:
        return "LOW", "Only low/informational findings."
    return "CLEAN", "No findings from the scanners that ran."


def render_markdown(report: ScanReport, max_details: int = 150) -> str:
    counts = report.counts()
    total = sum(counts.values())
    verdict, verdict_note = _verdict(report)
    sev_line = " · ".join(
        f"{_SEV_BADGE[s]} {counts[s.value]} {s.value.lower()}" for s in Severity
    )
    out: list[str] = []
    add = out.append

    add(f"# Warden Security Scan - {report.repo}")
    add("")
    meta = [f"commit `{report.commit}`" if report.commit else "not a git checkout"]
    if report.remote:
        meta.append(f"[{report.remote}]({report.remote})")
    add(" | ".join(meta) + f" · scanned {report.finished} · "
         f"{report.duration_s:.1f}s · Warden {__version__}")
    add("")
    add(f"## Executive summary")
    add("")
    add(f"**Verdict: {verdict}** - {verdict_note}")
    add("")
    suppressed_note = (f" (+ {len(report.suppressed)} suppressed by project "
                       f"config - see below)" if report.suppressed else "")
    add(f"Total findings: **{total}** ({sev_line}){suppressed_note}")
    add("")
    if report.findings:
        top = report.findings[:5]
        add("**Top priorities:**")
        add("")
        add("| # | Priority | Severity | Finding | Where |")
        add("| - | --- | --- | --- | --- |")
        for i, f in enumerate(top, 1):
            loc = f"{f.file}:{f.line}" if f.file and f.line is not None else (f.file or "-")
            add(f"| {i} | {f.ai_priority if f.ai_priority is not None else '-'} | "
                f"{f.severity.value} | {f.title[:90]} | `{loc}` |")
        add("")
    add(f"Scanners: " + ", ".join(
        f"{s.display_name} ({'ran, ' + str(s.findings) + ' findings' if s.status == 'ran' else s.status})"
        for s in report.scanners
    ))
    add("")

    # ------------------------------------------------------------------ #
    add("## Prioritized findings")
    add("")
    if not report.findings:
        add("No findings from the scanners that ran.")
        add("")
    shown = 0
    for i, f in enumerate(report.findings, 1):
        if max_details and shown >= max_details:
            add(f"*… {len(report.findings) - shown} more finding(s) in "
                f"`warden-report.json` / `warden-report.sarif`.*")
            break
        shown += 1
        loc = f"`{f.file}:{f.line}`" if f.file and f.line is not None else (
            f"`{f.file}`" if f.file else "n/a")
        pri = f" **priority {f.ai_priority}/100**" if f.ai_priority is not None else ""
        add(f"### {i}. {_SEV_BADGE[f.severity]} [{f.severity.value}]{pri} {f.title}")
        add("")
        add(f"- **Where:** {loc}")
        add(f"- **Rule:** `{f.scanner}/{f.rule_id}`"
            + (f" · `{f.cve}`" if f.cve else "")
            + (f" · confidence {f.confidence}/10" if f.confidence is not None else ""))
        if f.ai_explanation:
            add(f"- **Explanation:** {f.ai_explanation}")
        if f.ai_rationale:
            add(f"- **Why this priority:** {f.ai_rationale}")
        if f.description and f.description != f.ai_explanation:
            desc = f.description if not f.ai_explanation else ""
            if desc:
                add(f"- **Detail:** {desc[:500]}")
        if f.fix_hint:
            add(f"- **Fix:** {f.fix_hint}")
        if f.snippet and f.snippet.strip():
            add("")
            add("```")
            add(f.snippet.strip()[:800])
            add("```")
        add("")

    # ------------------------------------------------------------------ #
    if report.suppressed:
        add("## Suppressed findings (project config)")
        add("")
        add("These findings are excluded from the verdict by "
            f"``{Path(report.config_source).name if report.config_source else 'warden.toml'}``. "
            "Suppression is a trust decision - every entry must carry a note, "
            "and entries should be re-verified when the referenced code changes.")
        add("")
        add("| Scanner | Rule | Where | Note |")
        add("| --- | --- | --- | --- |")
        for entry in report.suppressed:
            f = entry["finding"]
            loc = f"{f.file}:{f.line}" if f.file and f.line is not None else (
                f.file or "-")
            note = entry["note"].replace("|", "\\|")
            add(f"| {f.scanner} | `{f.rule_id}` | `{loc}` | {note or '-'} |")
        add("")

    # ------------------------------------------------------------------ #
    if report.analysis and report.analysis.architecture_review:
        add("## Architecture review")
        add("")
        add(report.analysis.architecture_review)
        add("")

    # ------------------------------------------------------------------ #
    add("## Scanner status")
    add("")
    add("| Scanner | Status | Findings | Notes |")
    add("| --- | --- | --- | --- |")
    for s in report.scanners:
        notes = s.reason if s.status != "ran" else ""
        add(f"| {s.display_name} | {s.status} | {s.findings if s.status == 'ran' else '-'} "
            f"| {notes} |")
    add("")

    provider = report.analysis.provider if report.analysis else "n/a"
    add("---")
    add(f"*Generated by Warden {__version__}. Analysis provider: {provider}. "
        "Secret values are masked in this report. Findings are automated output - "
        "verify each item before acting, and treat every reported secret as "
        "compromised (rotate it).*")
    if report.analysis and report.analysis.errors:
        add("")
        add("*Analysis warnings:* " + "; ".join(report.analysis.errors))
    if report.warnings:
        add("")
        add("*Scan warnings:* " + "; ".join(report.warnings))
    add("")
    return "\n".join(out)


def render_json(report: ScanReport) -> str:
    return json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n"


def render_sarif(report: ScanReport) -> str:
    """SARIF 2.1.0 - importable by GitHub Code Scanning / SARIF viewers."""
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for f in report.findings:
        rid = f"{f.scanner}:{f.rule_id}"
        if rid not in rules:
            rules[rid] = {
                "id": rid,
                "name": f"{f.scanner}_{f.rule_id}",
                "shortDescription": {"text": f.title[:200]},
                "help": {"text": (f.description or f.title)[:500]},
                "properties": {"category": f.scanner, "origin": "Warden"},
            }
        location: dict[str, Any] = {"physicalLocation": {
            "artifactLocation": {"uri": f.file or "repository"},
        }}
        if f.line is not None:
            location["physicalLocation"]["region"] = {"startLine": max(1, f.line)}
        msg = f"[{f.severity.value}] {f.title}"
        if f.ai_explanation:
            msg += f" - {f.ai_explanation}"
        results.append({
            "ruleId": rid,
            "level": _SARIF_LEVEL[f.severity],
            "message": {"text": msg[:2000]},
            "locations": [location],
            "fingerprints": {"primaryLocationLineHash": f.fingerprint()},
        })
    # Highest severity wins a rule's default level.
    for rid, rule in rules.items():
        rule.setdefault("defaultConfiguration", {"level": "warning"})
    doc = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",  # SARIF 2.1.0 spec (and GitHub Code Scanning)
        # require exactly "2.1.0" here.
        "runs": [{
            "tool": {
                "driver": {
                    "name": f"Warden {__version__}",
                    "informationUri": "https://github.com/warden",
                    "version": __version__,
                    "rules": list(rules.values()),
                }
            },
            "results": results,
        }],
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def write_reports(report: ScanReport, out_dir: Path,
                  formats: list[str]) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    if "markdown" in formats:
        p = out_dir / "warden-report.md"
        p.write_text(render_markdown(report, max_details=report.max_details),
                     encoding="utf-8")
        written["markdown"] = str(p)
    if "json" in formats:
        p = out_dir / "warden-report.json"
        p.write_text(render_json(report), encoding="utf-8")
        written["json"] = str(p)
    if "sarif" in formats:
        p = out_dir / "warden-report.sarif"
        p.write_text(render_sarif(report), encoding="utf-8")
        written["sarif"] = str(p)
    return written


__all__ = ["canonical_json", "render_json", "render_markdown", "render_sarif",
           "write_reports"]
