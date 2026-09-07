"""Warden - AI-powered automated security scanner for GitHub repositories.

Warden is an orchestrator: it clones a repository, fingerprints it, runs the
open-source scanners that are available on the machine (Bandit, Semgrep,
Gitleaks, detect-secrets, pip-audit, npm audit, Trivy, Checkov), normalizes
their output into a single finding model, and then uses an LLM (any
OpenAI-compatible endpoint) - or a fully offline heuristic engine - to
explain, prioritize and review the findings.

The core has no runtime dependencies (stdlib only).
"""

__version__ = "0.1.0"
