"""Core MemoryEngine: hybrid RRF recall, Weibull decay, dedup/conflict, Markdown sync."""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .consolidator import (
    detect_semantic_conflict_llm,
    extract_memories_from_text,
    get_embedding,
    infer_tier,
    sanitize_text,
    score_importance,
)
from .drift import check_code_drift, estimate_tokens, snapshot_file_hashes
from .graph import TemporalGraph
from .scope import detect_scope, normalize_scope
from .store import MEMORY_KINDS, MemoryRecord, MemoryStore, _extract_search_tokens


# Weibull stretched-exponential decay parameters
WEIBULL_LAMBDA = 86400.0 * 7   # 7-day characteristic life (tuned for cross-session memory)
WEIBULL_K = 0.70               # k < 1: fast initial decay, long tail for durable knowledge


def weibull_retention(age_seconds: float, access_count: int = 0, reinforced_count: int = 1) -> float:
    """Access-frequency-aware Weibull retention factor in [0.15, 1.0]."""
    if age_seconds <= 0:
        return 1.0
    # Frequently accessed or reinforced memories decay much slower
    effective_lambda = WEIBULL_LAMBDA * (1.0 + 0.5 * access_count + 0.8 * max(0, reinforced_count - 1))
    decay = math.exp(-((age_seconds / effective_lambda) ** WEIBULL_K))
    return max(0.15, decay)


def _text_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


class MemoryEngine:
    """High-level cognitive memory API shared by MCP server, Hooks, and CLI."""

    def __init__(
        self,
        store: MemoryStore | None = None,
        db_path: str | Path | None = None,
        default_agent: str = "ultra-memory",
    ):
        self.store = store or MemoryStore(db_path=db_path)
        self.graph = TemporalGraph(self.store._conn)
        self.default_agent = default_agent

    def close(self) -> None:
        self.store.close()

    def resolve_scope(self, scope: str | None = None, cwd: str | Path | None = None) -> str:
        if scope:
            return normalize_scope(scope)
        return detect_scope(cwd=cwd)

    def remember(
        self,
        content: str,
        *,
        title: str | None = None,
        kind: str = "fact",
        scope: str | None = None,
        cwd: str | Path | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float | None = None,
        tier: str | None = None,
        source_agent: str | None = None,
        dedup_threshold: float = 0.82,
    ) -> dict[str, Any]:
        """Store a memory with sanitization, deduplication, and conflict resolution."""
        clean_content = sanitize_text(content)
        if not clean_content:
            return {"status": "ignored", "reason": "empty_after_sanitization"}

        safe_kind = kind if kind in MEMORY_KINDS else "fact"
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        clean_title = sanitize_text(title) if title else clean_content.splitlines()[0][:80]

        imp = importance if importance is not None else score_importance(safe_kind, clean_title, clean_content)
        mem_tier = tier or infer_tier(safe_kind, imp)

        # Deduplication & Conflict Check against recent active memories in same scope & kind
        existing = self.store.list_memories(scope=resolved_scope, kind=safe_kind, limit=50)
        superseded_ids: list[str] = []
        for item in existing:
            content_sim = _text_similarity(clean_content, item.content)
            if content_sim >= dedup_threshold:
                reinforced = self.store.reinforce(item.id)
                return {
                    "status": "reinforced",
                    "record": reinforced.to_dict() if reinforced else item.to_dict(),
                    "similarity": round(content_sim, 3),
                }
            # Same title (or very similar title) with different content -> conflict / update
            title_sim = _text_similarity(clean_title, item.title)
            if title_sim >= 0.85 and content_sim < dedup_threshold:
                superseded_ids.append(item.id)

        # Optional LLM semantic conflict arbitration for different-title contradictions
        if not superseded_ids and existing:
            llm_conflicts = detect_semantic_conflict_llm(
                f"{clean_title}: {clean_content}",
                [(e.id, f"{e.title}: {e.content}") for e in existing[:5]],
            )
            superseded_ids.extend(llm_conflicts)

        embedding = get_embedding(f"{clean_title}\n{clean_content}")
        meta = dict(metadata or {})
        file_snaps = snapshot_file_hashes(f"{clean_title} {clean_content}", cwd=cwd)
        if file_snaps:
            meta["file_hashes"] = file_snaps

        rec = self.store.insert(
            scope=resolved_scope,
            kind=safe_kind,
            tier=mem_tier,
            title=clean_title,
            content=clean_content,
            tags=tags or [],
            metadata=meta,
            importance=imp,
            source_agent=source_agent or self.default_agent,
            embedding=embedding,
        )

        for old_id in superseded_ids:
            self.store.mark_superseded(old_id, rec.id)

        # Extract temporal knowledge graph triples from the new memory
        edges_added = self.graph.ingest_text(resolved_scope, f"{clean_title} {clean_content}", memory_id=rec.id)

        return {
            "status": "created",
            "record": rec.to_dict(),
            "superseded_ids": superseded_ids,
            "graph_edges_added": edges_added,
        }

    def recall(
        self,
        query: str,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
        include_global: bool = True,
        kind: str | None = None,
        top_k: int = 8,
    ) -> list[MemoryRecord]:
        """Hybrid RRF recall combining FTS5 BM25, optional vector search, Weibull decay, and importance."""
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        now = time.time()

        fts_hits = self.store.fts_search(
            query, scope=resolved_scope, include_global=include_global, kind=kind, limit=top_k * 3
        )

        vec_hits: list[tuple[MemoryRecord, float]] = []
        q_vec = get_embedding(query)
        if q_vec:
            vec_hits = self.store.vector_search(
                q_vec, scope=resolved_scope, include_global=include_global, kind=kind, limit=top_k * 3
            )

        # 3rd signal: Temporal Knowledge Graph 2-hop traversal
        fts_toks, short_toks = _extract_search_tokens(query)
        seed_entities = fts_toks[:8] + short_toks[:4]
        graph_hits = self.graph.query_related_memory_ids(
            seed_entities, scope=resolved_scope, include_global=include_global, hops=2, limit=top_k * 2
        )

        # Reciprocal Rank Fusion (k=60) across FTS5 + Vector + Temporal Graph
        rrf_k = 60.0
        rrf_scores: dict[str, float] = {}
        records_by_id: dict[str, MemoryRecord] = {}

        for rank, (rec, _raw) in enumerate(fts_hits, start=1):
            records_by_id[rec.id] = rec
            rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + 1.0 / (rrf_k + rank)

        for rank, (rec, _sim) in enumerate(vec_hits, start=1):
            records_by_id[rec.id] = rec
            rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + 1.1 / (rrf_k + rank)

        for rank, (mem_id, _gweight) in enumerate(graph_hits, start=1):
            rec = records_by_id.get(mem_id) or self.store.get(mem_id)
            if rec and rec.superseded_by is None and (kind is None or rec.kind == kind):
                records_by_id[rec.id] = rec
                rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + 0.9 / (rrf_k + rank)

        ranked: list[MemoryRecord] = []
        for rid, base_rrf in rrf_scores.items():
            rec = records_by_id[rid]
            age = max(0.0, now - rec.last_accessed_at)
            retention = weibull_retention(age, rec.access_count, rec.reinforced_count)
            # Project-specific scope gets a slight boost over global
            scope_boost = 1.15 if rec.scope == resolved_scope else 1.0
            final_score = base_rrf * (0.5 + 0.5 * rec.importance) * retention * scope_boost
            rec.score = final_score
            ranked.append(rec)

        ranked.sort(key=lambda r: r.score, reverse=True)
        top_results = ranked[:top_k]

        if top_results:
            self.store.touch_access([r.id for r in top_results])
            for rec in top_results:
                drifts = check_code_drift(rec.metadata.get("file_hashes"), cwd=cwd)
                if drifts:
                    rec.metadata["code_drift"] = drifts

        return top_results

    def consolidate(
        self,
        raw_text: str,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
        source_agent: str | None = None,
    ) -> list[dict[str, Any]]:
        """Extract durable memories from raw text (e.g. PreCompact / Stop hook) and store them."""
        items = extract_memories_from_text(raw_text)
        saved: list[dict[str, Any]] = []
        for item in items:
            res = self.remember(
                content=str(item.get("content", "")),
                title=str(item.get("title", "")) or None,
                kind=str(item.get("kind", "fact")),
                scope=scope,
                cwd=cwd,
                tags=item.get("tags", []),
                source_agent=source_agent or self.default_agent,
            )
            saved.append(res)
        return saved

    def set_profile(
        self,
        key: str,
        value: str,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
    ) -> dict[str, Any]:
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd) if scope else "global"
        return self.store.set_profile(resolved_scope, key.strip(), sanitize_text(value))

    def get_profile(self, *, scope: str | None = None, cwd: str | Path | None = None) -> dict[str, str]:
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        return self.store.get_profile(resolved_scope, include_global=True)

    def build_context_brief(
        self,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
        max_items: int = 12,
        token_budget: int = 1200,
    ) -> str:
        """Build a concise, token-budget-aware Markdown brief with code-drift warnings."""
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        profile = self.store.get_profile(resolved_scope, include_global=True)
        core_memories = self.store.list_memories(
            scope=resolved_scope, include_global=True, tier="core", limit=max_items
        )

        lines = [f"# Ultra-Memory Context (`{resolved_scope}`)", ""]
        used_tokens = estimate_tokens(lines[0])

        if profile:
            lines.append("## User & Project Preferences")
            for k, v in list(profile.items())[:10]:
                entry = f"- **{k}**: {v}"
                cost = estimate_tokens(entry)
                if used_tokens + cost > token_budget:
                    break
                lines.append(entry)
                used_tokens += cost
            lines.append("")

        if core_memories:
            lines.append("## Key Decisions, Lessons & Facts")
            for m in core_memories:
                tag_str = f" [{', '.join(m.tags[:3])}]" if m.tags else ""
                drifts = check_code_drift(m.metadata.get("file_hashes"), cwd=cwd)
                stale_tag = ""
                if drifts:
                    files_str = ", ".join(f"{d['file']}({d['status']})" for d in drifts)
                    stale_tag = f" ⚠️[STALE: {files_str}]"
                entry = f"- **[{m.kind}] {m.title}**{tag_str}{stale_tag}: {m.content[:240]}"
                cost = estimate_tokens(entry)
                if used_tokens + cost > token_budget:
                    break
                lines.append(entry)
                used_tokens += cost
            lines.append("")
        elif not profile:
            lines.append("_No durable memories recorded for this scope yet._")

        return "\n".join(lines).strip()

    def export_markdown(
        self,
        output_path: str | Path,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
    ) -> Path:
        """Export human-readable, auditable Markdown view of all active memories in a scope."""
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        profile = self.store.get_profile(resolved_scope, include_global=True)
        memories = self.store.list_memories(scope=resolved_scope, include_global=False, limit=500)

        ts_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            f"# Ultra-Memory Snapshot — `{resolved_scope}`",
            f"> Generated at {ts_str} · Active memories: {len(memories)}",
            "",
        ]
        if profile:
            lines.append("## Preferences / Profile")
            for k, v in profile.items():
                lines.append(f"- **{k}**: {v}")
            lines.append("")

        grouped: dict[str, list[MemoryRecord]] = {}
        for m in memories:
            grouped.setdefault(m.kind, []).append(m)

        for kind in MEMORY_KINDS:
            items = grouped.get(kind, [])
            if not items:
                continue
            lines.append(f"## {kind.capitalize()} ({len(items)})")
            for m in items:
                tags = f" `{'` `'.join(m.tags)}`" if m.tags else ""
                lines.append(f"- **{m.title}** (`{m.id}`, tier={m.tier}, imp={m.importance:.2f}){tags}")
                if m.content != m.title:
                    lines.append(f"  {m.content}")
            lines.append("")

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        return out

    def import_markdown(
        self,
        input_path: str | Path,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
    ) -> dict[str, int]:
        """Import memories from a human-edited Markdown file back into SQLite (two-way sync)."""
        path = Path(input_path)
        if not path.exists():
            return {"imported": 0, "reinforced": 0}

        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        current_kind = "fact"
        counts = {"imported": 0, "reinforced": 0}

        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            h2 = re.match(r"^##\s+([A-Za-z]+)", s)
            if h2:
                candidate = h2.group(1).lower()
                if candidate in MEMORY_KINDS:
                    current_kind = candidate
                continue

            bullet = re.match(r"^-\s+\*\*(.+?)\*\*(?:\s*\(`mem_[a-f0-9]+`[^)]*\))?[:：]?\s*(.*)", s)
            if bullet:
                title = bullet.group(1).strip()
                body = bullet.group(2).strip() or title
                res = self.remember(
                    content=body,
                    title=title,
                    kind=current_kind,
                    scope=resolved_scope,
                    source_agent="markdown-sync",
                )
                if res.get("status") == "created":
                    counts["imported"] += 1
                elif res.get("status") == "reinforced":
                    counts["reinforced"] += 1

        return counts
