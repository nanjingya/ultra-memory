"""Git-aware & AST Symbol-Level Code-Drift Detection for Coding Agent memories.

Automatically extracts referenced workspace file paths AND function/class symbols
from memory text. For Python files, uses stdlib `ast` to hash only the referenced
function/class definition (avoiding false-positive STALE alerts when unrelated lines
or comments in the same file change). Falls back to file-level hash when no symbol
matches, and strictly blocks any path traversal outside the workspace root.
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path


_FILE_PATH_RE = re.compile(
    r"(?:^|[\s`\"'(])([a-zA-Z0-9_.\-/]+\.(?:py|ts|tsx|js|jsx|go|rs|java|cpp|c|h|md|json|yaml|yml|toml|sql|sh))\b"
)

# Match candidate code symbol names like verify_token(), AuthManager, `clean_df`
_SYMBOL_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]{2,})\s*\(\)|`([a-zA-Z_][a-zA-Z0-9_]{2,})`|\bclass\s+([A-Z][a-zA-Z0-9_]{2,})\b|\bdef\s+([a-zA-Z_][a-zA-Z0-9_]{2,})\b")

# Lightweight non-Python function/class header pattern for TS/JS/Go/Rust
_NON_PY_DEF_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?(?:function|class|fn|func|type|interface)\s+(?:\([^)]*\)\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\b"
)


def _safe_resolve_within(base: Path, rel: str) -> Path | None:
    """Resolve `rel` under `base` and reject any path escaping the workspace root."""
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    try:
        base_resolved = base.resolve()
        candidate = (base_resolved / rel).resolve()
        if not candidate.is_relative_to(base_resolved):
            return None
        return candidate
    except Exception:
        return None


def extract_referenced_files(text: str, cwd: str | Path | None = None) -> list[str]:
    """Find workspace-relative file paths mentioned in text that actually exist inside cwd."""
    base = Path(cwd) if cwd else Path.cwd()
    found: list[str] = []
    for m in _FILE_PATH_RE.finditer(text):
        rel = m.group(1).lstrip("./")
        candidate = _safe_resolve_within(base, rel)
        if candidate is not None and candidate.is_file():
            found.append(rel)
    return list(dict.fromkeys(found))[:5]


def extract_candidate_symbols(text: str) -> list[str]:
    """Extract likely function/class names mentioned in text."""
    symbols: list[str] = []
    for m in _SYMBOL_RE.finditer(text):
        for grp in m.groups():
            if grp:
                symbols.append(grp)
    # Also pick snake_case / CamelCase tokens if explicitly paired with a file
    for tok in re.findall(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b", text):
        symbols.append(tok)
    return list(dict.fromkeys(symbols))[:15]


def _extract_python_symbol_source(source: str, symbol: str) -> str | None:
    """Extract AST-normalized source of a Python function, async function, or class."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            # ast.dump ignores comments and whitespace formatting -> zero false positives on comment edits
            return ast.dump(node, include_attributes=False)
    return None


def _extract_generic_symbol_source(source: str, symbol: str) -> str | None:
    """Lightweight brace-balanced symbol block extractor for TS/JS/Go/Rust files."""
    lines = source.splitlines()
    for idx, line in enumerate(lines):
        m = _NON_PY_DEF_RE.match(line.strip())
        if m and m.group(1) == symbol:
            block: list[str] = []
            depth = 0
            opened = False
            for j in range(idx, min(len(lines), idx + 200)):
                cur = lines[j]
                block.append(cur.strip())
                depth += cur.count("{") - cur.count("}")
                if "{" in cur:
                    opened = True
                if opened and depth <= 0:
                    break
            return "\n".join(block)
    return None


def hash_symbol(path: Path, symbol: str) -> str | None:
    """Return SHA1 prefix for a specific function/class symbol inside `path`, or None if absent."""
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None

    if path.suffix == ".py":
        snippet = _extract_python_symbol_source(source, symbol)
    else:
        snippet = _extract_generic_symbol_source(source, symbol)

    if snippet is None:
        return None
    return hashlib.sha1(snippet.encode("utf-8")).hexdigest()[:12]


def hash_file(path: Path) -> str | None:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()[:12]
    except Exception:
        return None


def snapshot_file_hashes(text: str, cwd: str | Path | None = None) -> dict[str, str]:
    """Return {target_key: sha1_prefix} for referenced symbols (preferred) or files.

    If a referenced file contains a referenced function/class symbol, stores
    `rel_path::symbol_name` -> AST/block hash (so unrelated edits to the same file
    never trigger false STALE alerts). Otherwise falls back to whole-file `rel_path`.
    """
    base = Path(cwd) if cwd else Path.cwd()
    candidates = extract_candidate_symbols(text)
    snaps: dict[str, str] = {}

    for rel in extract_referenced_files(text, cwd=base):
        target = _safe_resolve_within(base, rel)
        if target is None:
            continue

        matched_symbol = False
        for sym in candidates:
            sh = hash_symbol(target, sym)
            if sh is not None:
                snaps[f"{rel}::{sym}"] = sh
                matched_symbol = True

        if not matched_symbol:
            h = hash_file(target)
            if h:
                snaps[rel] = h

    return snaps


def check_code_drift(file_hashes: dict[str, str] | None, cwd: str | Path | None = None) -> list[dict[str, str]]:
    """Compare stored symbol/file hashes against current workspace code.

    Returns a list of drift alerts: [{"file": key, "status": "modified" | "deleted"}].
    """
    if not file_hashes:
        return []
    base = Path(cwd) if cwd else Path.cwd()
    drifts: list[dict[str, str]] = []
    for key, old_hash in file_hashes.items():
        if "::" in key:
            rel, _, sym = key.partition("::")
            target = _safe_resolve_within(base, rel)
            if target is None:
                continue
            if not target.exists():
                drifts.append({"file": key, "status": "deleted"})
                continue
            cur_hash = hash_symbol(target, sym)
            if cur_hash is None:
                drifts.append({"file": key, "status": "deleted"})
            elif cur_hash != old_hash:
                drifts.append({"file": key, "status": "modified"})
        else:
            target = _safe_resolve_within(base, key)
            if target is None:
                continue
            if not target.exists():
                drifts.append({"file": key, "status": "deleted"})
                continue
            cur_hash = hash_file(target)
            if cur_hash and cur_hash != old_hash:
                drifts.append({"file": key, "status": "modified"})
    return drifts


def estimate_tokens(text: str) -> int:
    """Fast CJK+English token count estimator (~1.33 chars/token for CJK, ~4 chars/token for ASCII)."""
    if not text:
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = max(0, len(text) - cjk)
    return max(1, int(cjk * 0.75 + other / 4.0))
