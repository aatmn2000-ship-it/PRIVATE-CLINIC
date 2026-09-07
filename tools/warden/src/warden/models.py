"""Core data models: severities, findings, repo facts and scan reports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class Severity(str, Enum):
    """Unified severity scale used across all scanners and reports."""

    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"

    @property
    def rank(self) -> int:
        """0 (most severe) .. 4 (least severe)."""
        return _SEVERITY_RANK[self]

    @classmethod
    def from_any(cls, value: Any) -> "Severity":
        """Tolerant mapping of the many spellings scanners use."""
        if isinstance(value, cls):
            return value
        raw = str(value or "").strip().lower()
        return _SEVERITY_ALIASES.get(raw, cls.INFO)


_SEVERITY_RANK = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}

_SEVERITY_ALIASES: dict[str, Severity] = {}
for _alias, _sev in [
    ("critical", Severity.CRITICAL),
    ("crit", Severity.CRITICAL),
    ("fatal", Severity.CRITICAL),
    ("blocker", Severity.CRITICAL),
    ("high", Severity.HIGH),
    ("error", Severity.HIGH),
    ("moderate", Severity.MEDIUM),
    ("medium", Severity.MEDIUM),
    ("med", Severity.MEDIUM),
    ("warning", Severity.MEDIUM),
    ("warn", Severity.MEDIUM),
    ("insecure", Severity.MEDIUM),
    ("low", Severity.LOW),
    ("info", Severity.INFO),
    ("informational", Severity.INFO),
    ("note", Severity.INFO),
    ("unknown", Severity.INFO),
    ("negligible", Severity.INFO),
    ("experimental", Severity.INFO),
]:
    _SEVERITY_ALIASES[_alias] = _sev


def mask_secret(value: str, keep: int = 4) -> str:
    """Mask a secret so reports never carry the full credential.

    Keeps at most the first ``keep`` characters (enough to identify *which*
    secret it is in a short report) and hides the rest.
    """
    value = str(value or "").strip()
    if not value:
        return ""
    if len(value) <= keep:
        return "*" * len(value)
    return f"{value[:keep]}…(masked, {len(value)} chars)"


@dataclass
class Finding:
    """One normalized security finding from any scanner."""

    scanner: str
    rule_id: str
    severity: Severity
    title: str
    description: str = ""
    file: Optional[str] = None
    line: Optional[int] = None
    snippet: Optional[str] = None
    fix_hint: Optional[str] = None
    # Dependency findings:
    package: Optional[str] = None
    version: Optional[str] = None
    cve: Optional[str] = None
    # 0..10 confidence when the scanner provides one (gitleaks, bandit).
    confidence: Optional[int] = None
    extra: dict[str, Any] = field(default_factory=dict)
    # AI enrichment (filled by the analysis stage; None until then):
    ai_explanation: Optional[str] = None
    ai_priority: Optional[int] = None
    ai_rationale: Optional[str] = None

    def fingerprint(self) -> str:
        """Stable identity used to dedupe findings and attach AI commentary."""
        parts = (
            self.scanner,
            self.rule_id,
            self.file or "",
            self.line if self.line is not None else "",
            self.title,
            self.cve or "",
        )
        digest = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
        return digest[:16]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["severity"] = self.severity.value
        data["fingerprint"] = self.fingerprint()
        return data


@dataclass
class ScannerStatus:
    """What happened with each scanner during a run."""

    name: str
    display_name: str
    status: str  # "ran" | "skipped" | "error"
    reason: str = ""
    findings: int = 0
    duration_s: float = 0.0
    install_hint: str = ""


@dataclass
class AnalysisResult:
    """Output of the explanation/prioritization stage (LLM or heuristic)."""

    provider: str
    explanations: dict[str, str] = field(default_factory=dict)  # fingerprint -> text
    priorities: dict[str, tuple[int, str]] = field(default_factory=dict)  # fp -> (score, rationale)
    architecture_review: str = ""
    errors: list[str] = field(default_factory=list)


@dataclass
class ScanReport:
    """Everything one scan produced."""

    repo: str
    remote: Optional[str]
    commit: Optional[str]
    started: str
    finished: str
    duration_s: float
    facts: dict[str, Any]
    findings: list[Finding] = field(default_factory=list)
    suppressed: list[dict[str, Any]] = field(default_factory=list)  # {finding, note}
    scanners: list[ScannerStatus] = field(default_factory=list)
    analysis: Optional[AnalysisResult] = None
    warnings: list[str] = field(default_factory=list)
    config_source: Optional[str] = None
    fail_on: str = "high"                 # resolved policy for this run
    max_details: int = 150                # findings rendered in detail (Markdown)
    reports: dict[str, str] = field(default_factory=dict)  # format -> path

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in Severity}
        for f in self.findings:
            out[f.severity.value] += 1
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "remote": self.remote,
            "commit": self.commit,
            "started": self.started,
            "finished": self.finished,
            "duration_s": round(self.duration_s, 2),
            "facts": self.facts,
            "counts": self.counts(),
            "findings": [f.to_dict() for f in self.findings],
            "suppressed": [
                {"note": entry["note"], "finding": entry["finding"].to_dict()}
                for entry in self.suppressed
            ],
            "config_source": self.config_source,
            "scanners": [asdict(s) for s in self.scanners],
            "analysis": {
                "provider": self.analysis.provider if self.analysis else None,
                "architecture_review": self.analysis.architecture_review if self.analysis else "",
                "errors": self.analysis.errors if self.analysis else [],
            },
            "warnings": self.warnings,
            "fail_on": self.fail_on,
            "reports": self.reports,
        }


def canonical_json(obj: Any) -> str:
    """Deterministic JSON used for hashing and LLM payloads."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
