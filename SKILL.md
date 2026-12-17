---
name: ultra-memory
description: Cross-agent local cognitive memory system (v5, SQLite FTS5 + MCP). Use when the user asks to remember/recall project decisions, bug root causes, preferences, or continue cross-session work across Claude Code, Cursor, Codex, or OpenClaw.
---

# ultra-memory v5 Skill

Use `ultra-memory` as a **high-signal engineering memory layer** (decisions, lessons learned, user preferences, project facts) shared across AI coding agents. Do **not** log trivial file reads or ephemeral chatter.

## When to Trigger
- **Remember**: User explicitly asks to remember something, or a durable architecture decision, bug root cause, or coding preference is established.
- **Recall**: User asks about past decisions, previous bugs/fixes, or project conventions ("记住", "上次", "之前怎么解决的", "remember", "recall", "what did we decide").
- **Consolidate**: Before context compaction or at the end of a major task.

## Preferred Interface (MCP)
When the `ultra-memory` MCP server is connected, prefer calling its tools directly:
1. `memory_context` — Load concise project decisions & preferences at session start.
2. `memory_recall(query)` — Hybrid FTS5 + Weibull decay search across current project + global scope.
3. `memory_remember(content, kind="decision"|"lesson"|"preference"|"fact", title?, tags?)` — Store durable knowledge (auto-detects Git scope, deduplicates, and resolves conflicts).
4. `memory_consolidate(text)` — Extract durable memories from a task summary.
5. `memory_profile(action="get"|"set", key?, value?)` — Read/update user preferences.
6. `memory_forget(id)` — Remove an outdated or wrong memory.

## CLI Fallback
If MCP is not connected, invoke the CLI directly (zero external dependencies):
```bash
python3 -m ultra_memory context
python3 -m ultra_memory recall "<query>"
python3 -m ultra_memory remember "<content>" --kind decision --tags tag1,tag2
python3 -m ultra_memory export-md --output .ultra-memory.md
```
