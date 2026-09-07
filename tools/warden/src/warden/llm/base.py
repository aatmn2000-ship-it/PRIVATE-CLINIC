"""Analyzer interface shared by the LLM and heuristic backends."""

from __future__ import annotations

from typing import Protocol

from warden.facts import RepoFacts
from warden.models import AnalysisResult, Finding


class Analyzer(Protocol):
    """Explains, prioritizes and reviews findings for a scan.

    Implementations must never raise on per-finding errors: a bad LLM response
    degrades to the heuristic answer for that finding, not a crashed scan.
    """

    name: str

    def analyze(self, findings: list[Finding], facts: RepoFacts) -> AnalysisResult:
        """Produce commentary + priorities for every finding (may chunk)."""
        ...
