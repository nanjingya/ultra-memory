"""Automatic project/workspace scope detection for zero-config operation."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path


def normalize_scope(scope: str | None) -> str:
    """Normalize a scope string into 'kind:name' format.

    Examples:
        None / "" -> "global"
        "alice" -> "user:alice"
        "project:my-app" -> "project:my-app"
    """
    if not scope or not scope.strip():
        return "global"
    s = scope.strip()
    if s == "global":
        return "global"
    if ":" not in s:
        s = f"user:{s}"
    kind, _, name = s.partition(":")
    safe_kind = re.sub(r"[^a-zA-Z0-9_-]", "_", kind.lower()) or "user"
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", name.strip()) or "default"
    return f"{safe_kind}:{safe_name}"


def _git_output(args: list[str], cwd: Path) -> str | None:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return None


def detect_scope(cwd: str | Path | None = None, explicit_scope: str | None = None) -> str:
    """Auto-detect project scope from explicit arg, env var, or Git repo / directory.

    Priority:
      1. explicit_scope argument
      2. ULTRA_MEMORY_SCOPE environment variable
      3. Git repository name (from remote origin URL or toplevel dir name)
      4. Current working directory name + short path hash
    """
    if explicit_scope:
        return normalize_scope(explicit_scope)

    env_scope = os.environ.get("ULTRA_MEMORY_SCOPE", "").strip()
    if env_scope:
        return normalize_scope(env_scope)

    target = Path(cwd) if cwd else Path.cwd()
    try:
        target = target.resolve()
    except Exception:
        pass

    # Try git remote origin URL first for cross-worktree/cross-clone consistency
    remote = _git_output(["config", "--get", "remote.origin.url"], target)
    if remote:
        # Extract repo name from git@github.com:org/repo.git or https://.../org/repo.git
        cleaned = re.sub(r"\.git$", "", remote.rstrip("/"))
        parts = re.split(r"[/:]", cleaned)
        if len(parts) >= 2:
            repo_id = f"{parts[-2]}_{parts[-1]}"
            return normalize_scope(f"project:{repo_id}")
        if parts:
            return normalize_scope(f"project:{parts[-1]}")

    # Fallback to git toplevel directory name
    toplevel = _git_output(["rev-parse", "--show-toplevel"], target)
    if toplevel:
        return normalize_scope(f"project:{Path(toplevel).name}")

    # Fallback to directory name + short hash to avoid collisions
    dir_hash = hashlib.sha1(str(target).encode("utf-8")).hexdigest()[:6]
    return normalize_scope(f"project:{target.name}_{dir_hash}")
