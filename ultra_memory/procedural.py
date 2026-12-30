"""Procedural Memory Compiler: distill durable memories into reusable coding rules.

Converts high-confidence preferences, recurring bug lessons, and architectural
decisions into structured rules that can be idempotently synced into `AGENTS.md`,
`CLAUDE.md`, or `.cursorrules` using managed markers without overwriting manual edits.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .drift import check_code_drift

if TYPE_CHECKING:
    from .engine import MemoryEngine


START_MARKER = "<!-- ultra-memory:rules:start -->"
END_MARKER = "<!-- ultra-memory:rules:end -->"


def compile_rules_markdown(
    engine: MemoryEngine,
    *,
    scope: str | None = None,
    cwd: str | Path | None = None,
    min_importance: float = 0.75,
    max_rules: int = 20,
    exclude_stale: bool = True,
) -> dict[str, Any]:
    """Compile high-signal preferences, lessons, and decisions into actionable Markdown rules."""
    resolved_scope = engine.resolve_scope(scope=scope, cwd=cwd)
    profile = engine.store.get_profile(resolved_scope, include_global=True)
    candidates = engine.store.list_memories(
        scope=resolved_scope,
        include_global=True,
        limit=200,
    )

    prefs: list[str] = []
    decisions: list[str] = []
    lessons: list[str] = []
    skipped_stale = 0

    for k, v in profile.items():
        prefs.append(f"- **{k}**: {v}")

    # Prioritize by reinforced_count, access_count, and importance
    candidates.sort(
        key=lambda m: (m.reinforced_count * 0.4 + m.access_count * 0.2 + m.importance),
        reverse=True,
    )

    seen_titles: set[str] = set()
    selected = 0
    for m in candidates:
        if selected >= max_rules:
            break
        if m.importance < min_importance and m.reinforced_count < 2:
            continue
        if m.kind not in ("preference", "decision", "lesson"):
            continue
        if exclude_stale and check_code_drift(m.metadata.get("file_hashes"), cwd=cwd):
            skipped_stale += 1
            continue
        norm_key = m.title.lower().strip()
        if norm_key in seen_titles:
            continue
        seen_titles.add(norm_key)

        bullet = f"- **{m.title}**: {m.content}" if m.content != m.title else f"- {m.content}"
        if m.kind == "preference":
            prefs.append(bullet)
        elif m.kind == "decision":
            decisions.append(bullet)
        elif m.kind == "lesson":
            lessons.append(bullet)
        selected += 1

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        START_MARKER,
        f"## Auto-Compiled Engineering Rules (`{resolved_scope}`)",
        f"> Distilled by ultra-memory at {ts} · Do not edit inside markers manually.",
        "",
    ]
    if prefs:
        lines.append("### Preferences & Conventions")
        lines.extend(prefs)
        lines.append("")
    if decisions:
        lines.append("### Active Architecture Decisions")
        lines.extend(decisions)
        lines.append("")
    if lessons:
        lines.append("### Known Pitfalls & Lessons Learned")
        lines.extend(lessons)
        lines.append("")
    if not (prefs or decisions or lessons):
        lines.append("_No high-confidence procedural rules compiled yet._")
        lines.append("")
    lines.append(END_MARKER)

    markdown = "\n".join(lines).strip() + "\n"
    return {
        "scope": resolved_scope,
        "rules_count": len(prefs) + len(decisions) + len(lessons),
        "skipped_stale": skipped_stale,
        "markdown": markdown,
    }


def write_rules_to_file(
    target_path: str | Path,
    compiled_markdown: str,
) -> Path:
    """Idempotently inject/update the managed rules block inside AGENTS.md / CLAUDE.md."""
    path = Path(target_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    block = compiled_markdown.strip()

    if path.exists():
        existing = path.read_text(encoding="utf-8")
        pattern = re.compile(
            re.escape(START_MARKER) + r"[\s\S]*?" + re.escape(END_MARKER),
            re.MULTILINE,
        )
        if pattern.search(existing):
            updated = pattern.sub(lambda _: block, existing, count=1)
        else:
            sep = "\n\n" if existing.strip() else ""
            updated = existing.rstrip() + sep + block + "\n"
        path.write_text(updated, encoding="utf-8")
    else:
        path.write_text(block + "\n", encoding="utf-8")
    return path
