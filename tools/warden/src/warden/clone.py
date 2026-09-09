"""Repository acquisition: local paths or git URLs (shallow clone)."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional


class TargetError(Exception):
    """Raised when the scan target cannot be resolved to a local directory."""


_GIT_URL_RE = re.compile(r"^(https?://|ssh://|git://|git@|gh:)")


def ensure_local(target: str, clone_timeout: int = 600) -> tuple[Path, bool, Optional[str]]:
    """Resolve ``target`` to a local directory.

    Returns ``(path, cloned, tmp_root)``. When the target was a git URL it is
    shallow-cloned into a temp dir and ``tmp_root`` points at that dir (so the
    caller can clean it up); for local paths ``cloned`` is False.
    """
    text = (target or "").strip()
    if not text or text in {".", ""}:
        p = Path.cwd()
        return p, False, None

    p = Path(text).expanduser()
    if p.exists():
        if not p.is_dir():
            raise TargetError(f"Target is not a directory: {target}")
        return p.resolve(), False, None

    if _GIT_URL_RE.match(text):
        url = text[3:] if text.startswith("gh:") else text
        tmp_root = tempfile.mkdtemp(prefix="warden-clone-")
        argv = ["git", "clone", "--depth", "1", "--quiet", url, tmp_root]
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=clone_timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            _rmtree(tmp_root)
            raise TargetError(f"git clone timed out after {clone_timeout}s: {url}") from exc
        if proc.returncode != 0:
            _rmtree(tmp_root)
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = tail[-1] if tail else f"exit code {proc.returncode}"
            raise TargetError(f"git clone failed for {url}: {detail}")
        return Path(tmp_root), True, tmp_root

    raise TargetError(
        f"Unknown target {target!r}: not an existing path and not a git URL "
        "(expected e.g. /path/to/repo or https://github.com/org/repo)"
    )


def cleanup_clone(tmp_root: Optional[str]) -> None:
    if tmp_root:
        _rmtree(tmp_root)


def _rmtree(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)
