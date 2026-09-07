"""OpenAI-compatible chat-completions analyzer.

Works with any endpoint that speaks the OpenAI chat API: OpenAI, Groq,
OpenRouter, Together, LM Studio, Ollama, vLLM, LiteLLM, ...

Configuration (environment):

* ``WARDEN_API_KEY``   - API key (required for this provider)
* ``WARDEN_BASE_URL``  - endpoint base, default ``https://api.openai.com/v1``
* ``WARDEN_MODEL``     - model name, default ``gpt-4o-mini``

Design rules:

* findings are chunked (default 30 per call) so context windows never blow up;
* the model is asked for strict JSON and the response is parsed defensively;
* ANY failure (network, auth, malformed JSON) degrades that chunk to the
  offline heuristic answer and records the error in ``AnalysisResult.errors``
  - a scan must never fail because the LLM is down.

Uses only the standard library (urllib) to keep Warden dependency-free.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Optional

from warden.llm.heuristic import HeuristicAnalyzer
from warden.facts import RepoFacts
from warden.models import AnalysisResult, Finding, canonical_json

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
CHUNK_SIZE = 30
MAX_FINDING_CHARS = 12_000  # per-chunk payload budget

FINDINGS_SYSTEM = (
    "You are Warden, a senior application security engineer reviewing automated "
    "scanner output for a GitHub repository. You are precise, concrete and honest "
    "about uncertainty. You never invent files, lines or vulnerabilities."
)

FINDINGS_USER = """REPO CONTEXT:
{facts_brief}

For EACH finding below, produce:
1. "explanation": 2-3 plain-English sentences - what the problem is, why it matters
   in THIS repository, and the concrete fix. Be specific to the file shown.
2. "priority": an integer 0-100 - how urgently a human should fix it. Weigh
   exploitability, sensitivity of the data at stake, ease of the fix and blast
   radius. Secrets and injection in sensitive code score high; test-only and
   easily-fixable dependency upgrades score lower.
3. "rationale": one short sentence justifying that score.

Return STRICT JSON only, no markdown fences, in exactly this shape:
{{"items": [{{"fingerprint": "<fp>", "explanation": "...", "priority": 87, "rationale": "..."}}]}}
Every finding fingerprint must appear exactly once. Never print secret values;
any secret already in the input is masked.

FINDINGS:
{findings_json}
"""

ARCH_SYSTEM = (
    "You are Warden, a senior application security engineer. You write concise, "
    "honest security architecture reviews based ONLY on the facts provided. You "
    "never invent files, services or vulnerabilities."
)

ARCH_USER = """Write a security architecture review of this repository in markdown,
at most 450 words. Use these sections (omit a section only if its facts are absent):
**Stack** (what this system is and how it is built), **Dependencies** (posture,
pinning, update risk), **Secrets & keys** (how credentials are handled, risks),
**Crypto & auth** (patterns seen, weak primitives, guidance), **Attack surface**
(network exposure, containers/IaC, CI/CD hygiene), **Top 5 hardening actions**
(numbered, most impactful first).

FACTS:
{facts_json}

TOP FILES:
{top_files}

README (head):
{readme_head}

FINDINGS SUMMARY (from this scan):
{findings_summary}
"""


class LLMError(Exception):
    pass


class OpenAICompatAnalyzer:
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: int = 180,
        max_retries: int = 2,
    ):
        self.api_key = api_key or os.environ.get("WARDEN_API_KEY", "")
        self.base_url = (base_url or os.environ.get("WARDEN_BASE_URL")
                         or DEFAULT_BASE_URL).rstrip("/")
        self.model = model or os.environ.get("WARDEN_MODEL") or DEFAULT_MODEL
        self.timeout = timeout
        self.max_retries = max_retries
        self.name = f"llm:{self.model}"
        self._fallback = HeuristicAnalyzer()

    # ------------------------------------------------------------------ #
    def analyze(self, findings: list[Finding], facts: RepoFacts) -> AnalysisResult:
        base = self._fallback.analyze(findings, facts)
        result = AnalysisResult(
            provider=self.name,
            explanations=dict(base.explanations),
            priorities=dict(base.priorities),
            architecture_review=base.architecture_review,
        )

        if findings:
            for chunk in self._chunks(findings):
                try:
                    raw = self._chat(
                        [( "system", FINDINGS_SYSTEM), ("user", self._findings_prompt(chunk, facts))],
                        temperature=0.2,
                    )
                    items = self._extract_items(raw)
                    for fp, explanation, priority, rationale in items:
                        if fp in result.explanations:
                            result.explanations[fp] = explanation
                        if priority is not None:
                            result.priorities[fp] = (priority, rationale)
                except LLMError as exc:
                    result.errors.append(f"findings chunk ({len(chunk)} items): {exc}")

        try:
            review = self._chat(
                [("system", ARCH_SYSTEM), ("user", self._arch_prompt(facts, findings))],
                temperature=0.3,
                max_tokens=1100,
            )
            review = review.strip()
            if len(review) > 40:  # reject trivial/empty responses
                result.architecture_review = self._strip_fences(review)
        except LLMError as exc:
            result.errors.append(f"architecture review: {exc}")

        return result

    # ------------------------------------------------------------------ #
    # Prompting helpers
    # ------------------------------------------------------------------ #
    def _findings_prompt(self, chunk: list[Finding], facts: RepoFacts) -> str:
        payload: list[dict[str, Any]] = []
        total = 0
        for f in chunk:
            item = {
                "fingerprint": f.fingerprint(),
                "scanner": f.scanner,
                "rule_id": f.rule_id,
                "severity": f.severity.value,
                "title": f.title,
                "description": (f.description or "")[:600],
                "file": f.file,
                "line": f.line,
                "snippet": (f.snippet or "")[:400],
                "fix_hint": f.fix_hint,
                "package": f.package,
                "version": f.version,
                "cve": f.cve,
                "confidence": f.confidence,
            }
            item = {k: v for k, v in item.items() if v not in (None, "")}
            size = len(canonical_json(item))
            if total + size > MAX_FINDING_CHARS:
                break
            total += size
            payload.append(item)
        return FINDINGS_USER.format(
            facts_brief=facts.brief(),
            findings_json=json.dumps(payload, ensure_ascii=False, indent=1),
        )

    def _arch_prompt(self, facts: RepoFacts, findings: list[Finding]) -> str:
        sev_counts: dict[str, int] = {}
        scan_counts: dict[str, int] = {}
        for f in findings:
            sev_counts[f.severity.value] = sev_counts.get(f.severity.value, 0) + 1
            scan_counts[f.scanner] = scan_counts.get(f.scanner, 0) + 1
        top = sorted(findings, key=lambda f: (
            _sev_rank(f.severity), f.file or "", f.line or 0))[:12]
        summary = (
            json.dumps({"by_severity": sev_counts, "by_scanner": scan_counts},
                       ensure_ascii=False)
            + "\nTop findings:\n"
            + "\n".join(f"- [{f.severity.value}] {f.title} ({f.scanner} @ {f.file}:{f.line})"
                        for f in top)
        )
        return ARCH_USER.format(
            facts_json=json.dumps(facts.to_dict(), ensure_ascii=False, indent=1)[:6000],
            top_files="\n".join(facts.top_files[:20]),
            readme_head=(facts.readme_head or "(none)")[:2000],
            findings_summary=summary,
        )

    def _chunks(self, findings: list[Finding]) -> list[list[Finding]]:
        # Highest severity first so a failed scan still covers the important ones.
        ordered = sorted(findings, key=lambda f: _sev_rank(f.severity))
        return [ordered[i:i + CHUNK_SIZE] for i in range(0, len(ordered), CHUNK_SIZE)]

    # ------------------------------------------------------------------ #
    # Transport
    # ------------------------------------------------------------------ #
    def _chat(self, messages: list[tuple[str, str]], temperature: float = 0.2,
              max_tokens: int = 2200) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [{"role": role, "content": content} for role, content in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        body = json.dumps(payload).encode("utf-8")
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                return str(data["choices"][0]["message"]["content"])
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:  # noqa: BLE001
                    pass
                last_err = LLMError(f"HTTP {exc.code}: {detail}")
                if 400 <= exc.code < 500 and exc.code not in (408, 429):
                    break  # retrying a bad request/auth will not help
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = LLMError(f"network error: {exc}")
            except (KeyError, IndexError, ValueError, json.JSONDecodeError) as exc:
                last_err = LLMError(f"malformed response: {exc}")
                break
            if attempt < self.max_retries:
                import time
                time.sleep(1.5 * (attempt + 1))
        raise LLMError(str(last_err)) if last_err else LLMError("unknown LLM error")

    # ------------------------------------------------------------------ #
    # Response parsing
    # ------------------------------------------------------------------ #
    @staticmethod
    def _strip_fences(text: str) -> str:
        text = text.strip()
        m = re.match(r"^```[a-zA-Z]*\n(.*?)\n```$", text, re.DOTALL)
        return m.group(1).strip() if m else text

    def _extract_items(
        self, raw: str
    ) -> list[tuple[str, str, Optional[int], str]]:
        text = self._strip_fences(raw)
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("no JSON object in LLM response")
        data = json.loads(text[start:end + 1])
        items = data.get("items")
        if not isinstance(items, list):
            raise LLMError("LLM response missing 'items' list")
        out: list[tuple[str, str, Optional[int], str]] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            fp = str(it.get("fingerprint", ""))
            explanation = str(it.get("explanation", "")).strip()
            if not fp or not explanation:
                continue
            try:
                priority = int(it.get("priority"))
                priority = max(0, min(100, priority))
            except (TypeError, ValueError):
                priority = None
            out.append((fp, explanation, priority, str(it.get("rationale", "")).strip()))
        return out


def _sev_rank(sev) -> int:
    return sev.rank
