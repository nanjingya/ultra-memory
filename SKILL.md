---
name: ultra-memory
description: Cross-agent local cognitive memory system (v5.2, SQLite FTS5 + Bi-Temporal Causal Graph + AST Code-Drift Detection + Procedural Rules + MCP). Use when the user asks to remember/recall/update project decisions, bug root causes, preferences, compile AGENTS.md rules, query historical architecture relations, or continue cross-session work across Claude Code, Cursor, Codex, or OpenClaw.
---

# ultra-memory v5.3 Skill

Use `ultra-memory` as a **high-signal engineering memory layer** (decisions, lessons learned, user preferences, project facts) shared across AI coding agents. Do **not** log trivial file reads or ephemeral chatter.

## When to Trigger
- **Remember**: User explicitly asks to remember something, or a durable architecture decision, bug root cause, or coding preference is established.
- **Recall**: User asks about past decisions, previous bugs/fixes, or project conventions ("记住", "上次", "之前怎么解决的", "remember", "recall", "what did we decide").
- **Update / Forget**: A previously recorded decision changes or becomes invalid.
- **Graph / Historical Lookup**: User asks how services/components relate or what architecture was used at an earlier point in time.
- **Consolidate**: Before context compaction or at the end of a major task.

## Preferred Interface (MCP — 11 Tools + 2 Resources)
When the `ultra-memory` MCP server is connected, prefer calling its tools directly:
1. `memory_context(scope?, max_items?, token_budget?)` — Load token-budget-aware project decisions, preferences, and `[STALE]` code-drift alerts at session start.
2. `memory_recall(query, top_k?, kind?, scope?, include_global?)` — 3-way hybrid RRF search (FTS5 + vector + 2-hop temporal graph + Weibull decay + code-drift detection).
3. `memory_remember(content, kind="decision"|"lesson"|"preference"|"fact", title?, tags?, scope?)` — Store durable knowledge (auto-detects Git scope, redacts secrets, deduplicates, resolves conflicts, and extracts graph triples).
4. `memory_update(id, title?, content?, kind?, tags?)` — Update an existing memory in place while preserving its ID and access history.
5. `memory_consolidate(text, scope?)` — Extract durable memories from a task summary.
6. `memory_profile(action="get"|"set", key?, value?, scope?)` — Read/update user or project preferences with conflict history.
7. `memory_graph_query(mode="edges"|"path"|"causes"|"timeline"|"alias", entity?, target?, as_of?, event_as_of?, edge_type?, scope?, limit?)` — Query & reason over the 4-Timestamp Bi-Temporal & Causal Knowledge Graph.
8. `memory_compile_rules(scope?, target_file?, max_rules?, exclude_stale?)` — Compile procedural rules and optionally sync idempotently into `AGENTS.md` / `CLAUDE.md`.
9. `memory_sync(sync_dir, scope?)` — CRDT / LWW conflict-free multi-device sync (encrypted when `ULTRA_MEMORY_SYNC_KEY` is set).
10. `memory_forget(id)` — Delete an outdated/wrong memory (records sync tombstone + cascade-cleans graph edges).
11. `memory_stats(scope?)` — Inspect active/superseded counts, scopes, and `sqlite-vec` status.

Resources exposed:
- `memory://context/current` (`text/markdown`)
- `memory://profile/current` (`application/json`)

## CLI Fallback
If MCP is not connected, invoke the CLI directly (zero external dependencies):
```bash
python3 -m ultra_memory context
python3 -m ultra_memory recall "<query>"
python3 -m ultra_memory remember "<content>" --kind decision --tags tag1,tag2
python3 -m ultra_memory update <id> --content "<updated>"
python3 -m ultra_memory graph --entity <name>
python3 -m ultra_memory export-md --output .ultra-memory.md
python3 -m ultra_memory import-md --input .ultra-memory.md
python3 -m ultra_memory reindex
python3 -m ultra_memory compile-rules --target AGENTS.md
python3 -m ultra_memory ui --port 3210
```
