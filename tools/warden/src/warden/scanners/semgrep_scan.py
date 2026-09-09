"""Semgrep adapter - multi-language static analysis.

Uses Warden's bundled offline rule pack (``warden/rules/warden-oss.yaml``) by
default: no network, no telemetry, deterministic. Set ``WARDEN_SEMGREP_CONFIG``
(e.g. to ``auto`` or a path) to use a different config.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner

_SEMGREP_SEVERITY = {"ERROR": "HIGH", "WARNING": "MEDIUM", "INVENTORY": "INFO"}

_BUNDLED_RULES = Path(__file__).resolve().parent.parent / "rules" / "warden-oss.yaml"


class SemgrepScanner(Scanner):
    name = "semgrep"
    display_name = "Semgrep (SAST)"
    install_hint = "pip install semgrep"
    default_timeout = 600

    def binary(self) -> str | None:
        return "semgrep"

    def applies(self, facts: RepoFacts) -> bool:
        code_langs = {
            "Python", "JavaScript", "TypeScript", "Go", "Rust", "Java", "Ruby", "PHP",
        }
        return any(lang in facts.languages for lang in code_langs)

    def run(self, root: Path, workdir: Path) -> list[Finding]:
        override = os.environ.get("WARDEN_SEMGREP_CONFIG")
        if override:
            config, cwd = override, root
        else:
            # Copy the bundled pack into the workdir under a plain name:
            # semgrep prefixes rule ids with the config path, and a plain
            # file in the cwd keeps check_ids clean (e.g. warden-py-sql-...).
            local = workdir / "rules.yaml"
            local.write_text(_BUNDLED_RULES.read_text(encoding="utf-8"),
                             encoding="utf-8")
            config, cwd = "rules.yaml", workdir
        argv = ["semgrep", "scan", "--config", config, "--metrics", "off",
                "--quiet", "--json", str(root)]
        # Semgrep exits 1 when it reports findings - that is a success for us.
        _rc, out, _err = self.cmd(argv, cwd=cwd, ok_codes=(0, 1))
        data = self.read_json(out, "semgrep")
        findings = self.parse(data, root)
        # `extra.lines` can be unreliable for matches that span lines; re-read
        # the source directly when possible.
        for f in findings:
            if f.file and f.line is not None:
                s = self.snippet(root, f.file, f.line, context=1)
                if s:
                    f.snippet = s
        return findings

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:
        out: list[Finding] = []
        for res in (data or {}).get("results", []):
            extra = res.get("extra", {}) or {}
            check_id = str(res.get("check_id", "unknown"))
            severity = Severity.from_any(
                _SEMGREP_SEVERITY.get(str(extra.get("severity", "")).upper(), "LOW")
            )
            meta = extra.get("metadata", {}) or {}
            title = str(meta.get("title") or check_id.split(".")[-1].replace("-", " "))
            path = res.get("path", "")
            try:
                file_rel = Path(path).resolve().relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                file_rel = str(path) if path else None
            line = (res.get("start", {}) or {}).get("line")
            snippet = extra.get("lines")
            fix = None
            refs = meta.get("references") or []
            if refs:
                fix = str(refs[0])
            out.append(
                Finding(
                    scanner="semgrep",
                    rule_id=check_id,
                    severity=severity,
                    title=title[:160],
                    description=str(extra.get("message", ""))[:2000],
                    file=file_rel,
                    line=line,
                    snippet=snippet[:2000] if snippet else None,
                    fix_hint=fix,
                    extra={"cwe": meta.get("cwe")} if meta.get("cwe") else {},
                )
            )
        return out
