"""Analyzer factory.

``build_analyzer`` picks the explanation/prioritization backend:

* ``mode="off"``  -> heuristic engine (explicit, no LLM)
* ``mode="llm"``  -> OpenAI-compatible endpoint (requires WARDEN_API_KEY)
* ``mode="auto"`` -> LLM when WARDEN_API_KEY is set, else heuristic

The heuristic engine is always available and also serves as the per-chunk
fallback when an LLM call fails.
"""

from __future__ import annotations

import os
from typing import Optional

from warden.llm.base import Analyzer  # noqa: F401
from warden.llm.heuristic import HeuristicAnalyzer
from warden.llm.openai_compat import OpenAICompatAnalyzer


class AnalyzerError(Exception):
    pass


def build_analyzer(
    mode: str = "auto",
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Analyzer:
    mode = (mode or "auto").lower()
    if mode not in {"auto", "llm", "off"}:
        raise AnalyzerError(f"unknown --llm mode '{mode}' (use auto|llm|off)")
    if mode == "off":
        return HeuristicAnalyzer()
    key = api_key or os.environ.get("WARDEN_API_KEY", "")
    if mode == "auto" and not key:
        return HeuristicAnalyzer()
    if not key:
        raise AnalyzerError(
            "--llm llm requires an API key: set WARDEN_API_KEY "
            "(optionally WARDEN_BASE_URL and WARDEN_MODEL, e.g. for Ollama or "
            "LM Studio: WARDEN_BASE_URL=http://localhost:11434/v1)"
        )
    return OpenAICompatAnalyzer(api_key=key, base_url=base_url, model=model)


__all__ = ["Analyzer", "AnalyzerError", "HeuristicAnalyzer", "OpenAICompatAnalyzer",
           "build_analyzer"]
