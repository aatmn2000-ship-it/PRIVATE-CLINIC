"""Repository fingerprinting.

``collect_repo_facts`` walks a repository (skipping vendored/build trees) and
builds a compact, leak-free description of what it is: languages, size,
manifests, CI, containers, IaC, crypto usage, secret-shaped files and
frameworks. The result drives two things:

1. which scanners are worth running (``Scanner.applies``), and
2. the context given to the LLM / heuristic architecture review.

Facts are deliberately structural - no file contents are stored except a
truncated README head, so they are safe to put in reports.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

# Directory names that are never part of the "real" source tree.
SKIP_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "virtualenv",
        "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
        ".cache", ".npm", ".yarn", "dist", "build", "out", "target", "coverage",
        ".next", ".nuxt", ".output", ".parcel-cache", ".turbo", ".svelte-kit",
        ".idea", ".vscode", ".terraform", ".build", ".gradle",
    }
)

MAX_FILE_BYTES = 2_000_000  # skip huge blobs when counting LOC
MAX_FILES = 50_000

EXT_LANG: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript",
    ".go": "Go", ".rs": "Rust", ".java": "Java", ".rb": "Ruby", ".php": "PHP",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".cs": "C#",
    ".kt": "Kotlin", ".swift": "Swift", ".dart": "Dart", ".sh": "Shell",
    ".bash": "Shell", ".sql": "SQL", ".scala": "Scala", ".ex": "Elixir",
    ".exs": "Elixir", ".lua": "Lua", ".r": "R",
}

_PY_FRAMEWORKS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^\s*(?:import|from)\s+flask\b"), "Flask"),
    (re.compile(r"^\s*(?:import|from)\s+django\b"), "Django"),
    (re.compile(r"^\s*(?:import|from)\s+fastapi\b"), "FastAPI"),
    (re.compile(r"^\s*(?:import|from)\s+PySide6\b"), "PySide6"),
    (re.compile(r"^\s*(?:import|from)\s+PySide2\b"), "PySide2"),
    (re.compile(r"^\s*(?:import|from)\s+PyQt[256]\b"), "PyQt"),
    (re.compile(r"^\s*(?:import|from)\s+bottle\b"), "Bottle"),
    (re.compile(r"^\s*(?:import|from)\s+aiohttp\b"), "aiohttp"),
    (re.compile(r"^\s*(?:import|from)\s+sanic\b"), "Sanic"),
    (re.compile(r"^\s*(?:import|from)\s+tornado\b"), "Tornado"),
]

_NODE_FRAMEWORKS = {
    "express": "Express", "react": "React", "next": "Next.js", "vue": "Vue",
    "angular": "Angular", "svelte": "Svelte",
}

CRYPTO_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("aes/cryptography-lib", re.compile(
        r"\bAESGCM\b|Cipher\.algorithms\.AES|\bFernet\b|cryptography\.(fernet|hazmat|x509)")),
    ("bcrypt", re.compile(r"\bbcrypt\b")),
    ("scrypt/pbkdf2", re.compile(r"\bscrypt\b|\bPBKDF2\b|derive_key|derive_pbkdf")),
    ("hashlib.md5/sha1", re.compile(r"hashlib\.(md5|sha1)\b")),
    ("non-crypto-random", re.compile(r"\brandom\.(randint|random|choice|shuffle|uniform|sample)\b")),
    ("secrets-module", re.compile(r"\bsecrets\.(token_|SystemRandom|choice)\b")),
]

SECRET_FILE_RE = re.compile(
    r"(^\.env(\.|$)|\.env\.[A-Za-z0-9_-]+$"
    r"|\.(pem|key|p12|pfx|jks|keystore|p7b)$"
    r"|^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$"
    r"|^secrets?(\.|$)|^credentials(\.|$)|^\.netrc$|\.kdbx$)",
    re.IGNORECASE,
)

MANIFEST_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("python-requirements", re.compile(r"^requirements.*\.txt$")),
    ("python-pipenv", re.compile(r"^Pipfile(\.lock)?$")),
    ("python-pyproject", re.compile(r"^pyproject\.toml$")),
    ("python-setup", re.compile(r"^setup\.(py|cfg)$")),
    ("node-package", re.compile(r"^package\.json$")),
    ("node-lock", re.compile(r"^(package-lock\.json|yarn\.lock|pnpm-lock\.yaml)$")),
    ("go", re.compile(r"^go\.(mod|sum)$")),
    ("rust", re.compile(r"^Cargo\.(toml|lock)$")),
    ("java-maven", re.compile(r"^pom\.xml$")),
    ("java-gradle", re.compile(r"^(build|settings)\.(gradle|kts)$")),
    ("ruby", re.compile(r"^(Gemfile|Gemfile\.lock)$")),
]

CI_CHECKS: list[tuple[str, re.Pattern]] = [
    ("github-actions", re.compile(r"^\.github/workflows/.+\.(yml|yaml)$")),
    ("gitlab-ci", re.compile(r"^\.gitlab-ci\.yml$")),
    ("circleci", re.compile(r"^\.circleci/config\.yml$")),
    ("jenkins", re.compile(r"^Jenkinsfile$")),
    ("drone", re.compile(r"^\.drone\.yml$")),
    ("azure-devops", re.compile(r"^azure-pipelines\.yml$")),
]

DOCKERFILE_RE = re.compile(r"^(Dockerfile[A-Za-z0-9._-]*|docker-compose.*\.(yml|yaml)$)")
IAC_NAMES = {"kustomization.yaml", "kustomization.yml"}


@dataclass
class RepoFacts:
    root: str
    name: str
    remote: Optional[str] = None
    commit: Optional[str] = None
    files: int = 0
    loc: int = 0
    languages: dict[str, int] = field(default_factory=dict)  # language -> LOC
    manifests: dict[str, str] = field(default_factory=dict)  # kind -> relpath
    ci: list[str] = field(default_factory=list)
    containers: list[str] = field(default_factory=list)
    iac: list[str] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    crypto_usage: dict[str, int] = field(default_factory=dict)  # pattern -> occurrences
    secret_like_files: list[str] = field(default_factory=list)
    top_files: list[str] = field(default_factory=list)
    readme_head: Optional[str] = None

    @property
    def uses_cryptography(self) -> bool:
        positive = ("aes/cryptography-lib", "bcrypt", "scrypt/pbkdf2")
        return any(k in self.crypto_usage for k in positive)

    def to_dict(self) -> dict:
        return asdict(self)

    def brief(self) -> str:
        """Short human/LLM-oriented summary of the stack."""
        langs = ", ".join(f"{k} ({v} LOC)" for k, v in
                          sorted(self.languages.items(), key=lambda kv: -kv[1])[:5]) or "none"
        fw = ", ".join(self.frameworks) or "none detected"
        man = ", ".join(sorted(self.manifests)) or "none"
        lines = [
            f"Repository: {self.name} ({self.loc} LOC, {self.files} files)",
            f"Languages: {langs}",
            f"Frameworks: {fw}",
            f"Dependency manifests: {man}",
            f"CI: {', '.join(self.ci) if self.ci else 'none detected'}",
            f"Containers: {', '.join(self.containers[:3]) if self.containers else 'none'}",
            f"IaC: {', '.join(self.iac[:3]) if self.iac else 'none'}",
            f"Crypto usage: {self.crypto_usage if self.crypto_usage else 'none detected'}",
            f"Secret-shaped files in repo: {', '.join(self.secret_like_files[:5]) or 'none'}",
        ]
        return "\n".join(lines)


def _git(root: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if out.returncode == 0:
            return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _is_skipped_dir(name: str) -> bool:
    if name in SKIP_DIRS:
        return True
    # Skip dot-dirs (cache/config noise) except .github which matters for CI.
    return name.startswith(".") and name != ".github"


def _manifest_kind(fn: str) -> Optional[str]:
    for kind, rx in MANIFEST_PATTERNS:
        if rx.match(fn):
            return kind
    return None


def _ci_name(rel: str) -> Optional[str]:
    for name, rx in CI_CHECKS:
        if rx.match(rel):
            return name
    return None


def collect_repo_facts(root: Path) -> RepoFacts:
    root = root.resolve()
    facts = RepoFacts(root=str(root), name=root.name)
    facts.commit = _git(root, "rev-parse", "--short", "HEAD")
    facts.remote = _git(root, "config", "--get", "remote.origin.url")

    sizes: list[tuple[int, str]] = []
    py_files: list[tuple[str, int, str]] = []
    files = 0

    for dirpath, dirnames, filenames in os.walk(root):
        if files > MAX_FILES:
            break
        dirnames[:] = [d for d in dirnames if not _is_skipped_dir(d)]
        for fn in filenames:
            files += 1
            path = Path(dirpath) / fn
            rel = path.relative_to(root).as_posix()
            try:
                size = path.stat().st_size
            except OSError:
                continue
            sizes.append((size, rel))

            if rel.count("/") == 0:
                kind = _manifest_kind(fn)
                if kind:
                    facts.manifests.setdefault(kind, rel)

            ci = _ci_name(rel)
            if ci and ci not in facts.ci:
                facts.ci.append(ci)

            if DOCKERFILE_RE.match(fn) and len(facts.containers) < 10:
                facts.containers.append(rel)
            if fn.endswith((".tf", ".tfvars")) or fn in IAC_NAMES:
                if len(facts.iac) < 20:
                    facts.iac.append(rel)
            if SECRET_FILE_RE.search(fn) and len(facts.secret_like_files) < 50:
                facts.secret_like_files.append(rel)

            ext = path.suffix.lower()
            lang = EXT_LANG.get(ext)
            if lang is None or size > MAX_FILE_BYTES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            n_lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            facts.languages[lang] = facts.languages.get(lang, 0) + n_lines
            facts.loc += n_lines
            if ext == ".py":
                py_files.append((rel, size, text))

    facts.files = files

    # Frameworks: scan the largest Python files plus package.json dependencies.
    seen_fw: set[str] = set()
    for _rel, _size, text in sorted(py_files, key=lambda t: -t[1])[:40]:
        for line in text.splitlines()[:400]:
            for rx, name in _PY_FRAMEWORKS:
                if rx.match(line):
                    seen_fw.add(name)
    pkg = root / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8", errors="ignore"))
            deps = set(data.get("dependencies", {})) | set(data.get("devDependencies", {}))
            for dep, name in _NODE_FRAMEWORKS.items():
                if dep in deps:
                    seen_fw.add(name)
        except (OSError, ValueError):
            pass
    facts.frameworks = sorted(seen_fw)

    # Crypto usage: cheap regex over the Python files we already read.
    for _rel, _size, text in py_files[:200]:
        for name, rx in CRYPTO_PATTERNS:
            hits = len(rx.findall(text))
            if hits:
                facts.crypto_usage[name] = facts.crypto_usage.get(name, 0) + hits

    # Largest code files (context for the architecture review).
    exts = set(EXT_LANG)
    code = [(s, r) for s, r in sizes if Path(r).suffix.lower() in exts and s <= MAX_FILE_BYTES]
    facts.top_files = [r for _s, r in sorted(code, key=lambda t: -t[0])[:20]]

    # README head (truncated; it is the repo's own documentation).
    for candidate in ("README.md", "readme.md", "README.rst", "README.txt"):
        readme = root / candidate
        if readme.exists():
            try:
                facts.readme_head = readme.read_text(encoding="utf-8", errors="ignore")[:2500]
            except OSError:
                pass
            break

    return facts
