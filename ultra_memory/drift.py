"""Git-aware Code-Drift Detection for Coding Agent memories.

Automatically extracts referenced workspace file paths from memory text,
snapshots their content hash at write time, and flags memories as STALE
at recall time if the referenced code has since been modified or deleted.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any


_FILE_PATH_RE = re.compile(
    r"(?:^|[\s`\"'(])([a-zA-Z0-9_.\-/]+\.(?:py|ts|tsx|js|jsx|go|rs|java|cpp|c|h|md|json|yaml|yml|toml|sql|sh))\b"
)


def extract_referenced_files(text: str, cwd: str | Path | None = None) -> list[str]:
    """Find workspace-relative file paths mentioned in text that actually exist."""
    base = Path(cwd) if cwd else Path.cwd()
    found: list[str] = []
    for m in _FILE_PATH_RE.finditer(text):
        rel = m.group(1).lstrip("./")
        candidate = (base / rel)
        if candidate.is_file():
            found.append(rel)
    return list(dict.fromkeys(found))[:5]


def hash_file(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()[:12]
    except Exception:
        return None


def snapshot_file_hashes(text: str, cwd: str | Path | None = None) -> dict[str, str]:
    """Return {relative_path: sha1_prefix} for existing files referenced in text."""
    base = Path(cwd) if cwd else Path.cwd()
    snaps: dict[str, str] = {}
    for rel in extract_referenced_files(text, cwd=base):
        h = hash_file(base / rel)
        if h:
            snaps[rel] = h
    return snaps


def check_code_drift(file_hashes: dict[str, str] | None, cwd: str | Path | None = None) -> list[dict[str, str]]:
    """Compare stored file hashes against current workspace files.

    Returns a list of drift alerts: [{"file": rel, "status": "modified" | "deleted"}].
    """
    if not file_hashes:
        return []
    base = Path(cwd) if cwd else Path.cwd()
    drifts: list[dict[str, str]] = []
    for rel, old_hash in file_hashes.items():
        target = base / rel
        if not target.exists():
            drifts.append({"file": rel, "status": "deleted"})
            continue
        cur_hash = hash_file(target)
        if cur_hash and cur_hash != old_hash:
            drifts.append({"file": rel, "status": "modified"})
    return drifts


def estimate_tokens(text: str) -> int:
    """Fast CJK+English token count estimator (~1.5 chars/token for CJK, ~4 chars/token for ASCII)."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = max(0, len(text) - cjk)
    return max(1, int(cjk * 0.75 + other / 4.0))
