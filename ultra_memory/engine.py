"""Core MemoryEngine: hybrid RRF recall, Weibull decay, dedup/conflict, Markdown two-way sync."""

from __future__ import annotations

import math
import os
import re
import threading
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .consolidator import (
    analyze_memory_llm,
    extract_memories_from_text,
    get_embedding,
    get_embedding_backend_name,
    get_embeddings_batch,
    infer_tier,
    sanitize_text,
    score_importance,
)
from .drift import check_code_drift, estimate_tokens, snapshot_file_hashes
from .graph import TemporalGraph
from .procedural import compile_rules_markdown, write_rules_to_file
from .scope import detect_scope, normalize_scope
from .semantics import expand_semantic_terms, extract_prf_expansion_terms, mmr_diversify
from .store import MEMORY_KINDS, MemoryRecord, MemoryStore, _extract_search_tokens


# Weibull stretched-exponential decay parameters
WEIBULL_LAMBDA = 86400.0 * 7   # 7-day characteristic life (tuned for cross-session memory)
WEIBULL_K = 0.70               # k < 1: fast initial decay, long tail for durable knowledge


def weibull_retention(age_seconds: float, access_count: int = 0, reinforced_count: int = 1) -> float:
    """Access-frequency-aware Weibull retention factor in [0.15, 1.0]."""
    if age_seconds <= 0:
        return 1.0
    effective_lambda = WEIBULL_LAMBDA * (1.0 + 0.5 * access_count + 0.8 * max(0, reinforced_count - 1))
    decay = math.exp(-((age_seconds / effective_lambda) ** WEIBULL_K))
    return max(0.15, decay)


def _text_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def _is_same_topic_title(title_a: str, title_b: str) -> bool:
    """Return True only if two titles genuinely refer to the same decision/topic.

    Prevents false-positive superseding on dated/numbered titles like
    '2026-03-15' vs '2026-03-18' or 'Service 1' vs 'Service 2'.
    """
    na = title_a.lower().strip()
    nb = title_b.lower().strip()
    if not na or not nb:
        return False
    if na == nb:
        return True
    # Different numbers/dates in titles almost always indicate distinct items or timelines
    nums_a = re.findall(r"\d+", na)
    nums_b = re.findall(r"\d+", nb)
    if nums_a != nums_b:
        return False
    return len(na) >= 12 and len(nb) >= 12 and _text_similarity(na, nb) >= 0.92


class MemoryEngine:
    """High-level cognitive memory API shared by MCP server, Hooks, Web UI, and CLI."""

    def __init__(
        self,
        store: MemoryStore | None = None,
        db_path: str | Path | None = None,
        default_agent: str = "ultra-memory",
    ):
        self.store = store or MemoryStore(db_path=db_path)
        self.graph = TemporalGraph(self.store._conn, lock=self.store._lock)
        self.default_agent = default_agent

    def close(self) -> None:
        self.store.close()

    def resolve_scope(self, scope: str | None = None, cwd: str | Path | None = None) -> str:
        if scope:
            return normalize_scope(scope)
        return detect_scope(cwd=cwd)

    def _run_llm_enrichment(
        self,
        *,
        record_id: str,
        resolved_scope: str,
        full_text: str,
        candidates: list[tuple[str, str]],
        check_conflicts: bool,
    ) -> tuple[list[str], int]:
        """Single combined LLM round-trip for semantic conflict arbitration + graph triples."""
        conflicts, llm_triples = analyze_memory_llm(full_text, candidates if check_conflicts else [])
        superseded: list[str] = []
        if check_conflicts and conflicts:
            for old_id in conflicts:
                if old_id != record_id:
                    self.store.mark_superseded(old_id, record_id)
                    superseded.append(old_id)
        added = 0
        if llm_triples:
            added = self.graph.add_triples(resolved_scope, llm_triples, memory_id=record_id)
        return superseded, added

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
        async_llm: bool | None = None,
    ) -> dict[str, Any]:
        """Store a memory with sanitization, deduplication, conflict resolution, and graph ingestion."""
        clean_content = sanitize_text(content)
        if not clean_content:
            return {"status": "ignored", "reason": "empty_after_sanitization"}

        safe_kind = kind if kind in MEMORY_KINDS else "fact"
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        clean_title = sanitize_text(title) if title else clean_content.splitlines()[0][:80]

        imp = importance if importance is not None else score_importance(safe_kind, clean_title, clean_content)
        mem_tier = tier or infer_tier(safe_kind, imp)

        # Deduplication & lexical conflict check against recent active memories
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
            if _is_same_topic_title(clean_title, item.title) and content_sim < dedup_threshold:
                superseded_ids.append(item.id)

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

        # Fast rule-based graph extraction runs immediately (sub-ms)
        full_text = f"{clean_title} {clean_content}"
        edges_added = self.graph.ingest_text(resolved_scope, full_text, memory_id=rec.id, use_llm=False)

        # Optional single combined LLM enrichment (conflict arbitration + LLM graph triples)
        has_llm = bool(
            os.environ.get("ULTRA_MEMORY_LLM_URL", "").strip()
            and os.environ.get("ULTRA_MEMORY_LLM_MODEL", "").strip()
        )
        if has_llm:
            use_bg = (
                async_llm
                if async_llm is not None
                else os.environ.get("ULTRA_MEMORY_ASYNC_WRITE", "").strip().lower() in ("1", "true", "yes")
            )
            candidates = [(e.id, f"{e.title}: {e.content}") for e in existing[:5]]
            check_conflicts = not superseded_ids and bool(candidates)
            if use_bg:
                t = threading.Thread(
                    target=self._run_llm_enrichment,
                    kwargs={
                        "record_id": rec.id,
                        "resolved_scope": resolved_scope,
                        "full_text": f"{clean_title}: {clean_content}",
                        "candidates": candidates,
                        "check_conflicts": check_conflicts,
                    },
                    daemon=True,
                )
                t.start()
            else:
                llm_superseded, llm_edges = self._run_llm_enrichment(
                    record_id=rec.id,
                    resolved_scope=resolved_scope,
                    full_text=f"{clean_title}: {clean_content}",
                    candidates=candidates,
                    check_conflicts=check_conflicts,
                )
                superseded_ids.extend(llm_superseded)
                edges_added += llm_edges

        return {
            "status": "created",
            "record": rec.to_dict(),
            "superseded_ids": superseded_ids,
            "graph_edges_added": edges_added,
        }

    def update_memory(
        self,
        record_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        kind: str | None = None,
        tier: str | None = None,
        tags: list[str] | None = None,
        importance: float | None = None,
        cwd: str | Path | None = None,
    ) -> dict[str, Any]:
        """Update an existing memory in place while refreshing embeddings, file hashes, and graph edges."""
        existing = self.store.get(record_id)
        if not existing:
            return {"status": "not_found", "id": record_id}

        new_title = sanitize_text(title) if title is not None else existing.title
        new_content = sanitize_text(content) if content is not None else existing.content
        if not new_content:
            return {"status": "ignored", "reason": "empty_after_sanitization"}

        new_meta = dict(existing.metadata)
        file_snaps = snapshot_file_hashes(f"{new_title} {new_content}", cwd=cwd)
        if file_snaps:
            new_meta["file_hashes"] = file_snaps
        elif content is not None or title is not None:
            new_meta.pop("file_hashes", None)

        new_emb = get_embedding(f"{new_title}\n{new_content}")
        updated = self.store.update(
            record_id,
            title=new_title,
            content=new_content,
            kind=kind,
            tier=tier,
            tags=tags,
            metadata=new_meta,
            importance=importance,
            embedding=new_emb,
        )
        if updated:
            self.graph.delete_by_memory_id(record_id)
            self.graph.ingest_text(updated.scope, f"{new_title} {new_content}", memory_id=record_id, use_llm=False)
            return {"status": "updated", "record": updated.to_dict()}
        return {"status": "not_found", "id": record_id}

    def reindex(self, *, scope: str | None = None) -> dict[str, Any]:
        """Rebuild embeddings and FTS5 index using batch embedding acceleration."""
        resolved = normalize_scope(scope) if scope else None
        res = self.store.reindex(get_embedding, batch_embed_fn=get_embeddings_batch, scope=resolved)
        res["backend"] = get_embedding_backend_name()
        return res

    def compile_rules(
        self,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
        target_file: str | Path | None = None,
        min_importance: float = 0.75,
        max_rules: int = 20,
        exclude_stale: bool = True,
    ) -> dict[str, Any]:
        """Distill durable memories into procedural rules and optionally sync into AGENTS.md / CLAUDE.md."""
        res = compile_rules_markdown(
            self,
            scope=scope,
            cwd=cwd,
            min_importance=min_importance,
            max_rules=max_rules,
            exclude_stale=exclude_stale,
        )
        if target_file:
            written = write_rules_to_file(target_file, res["markdown"])
            res["written_to"] = str(written)
        return res

    def recall(
        self,
        query: str,
        *,
        scope: str | None = None,
        cwd: str | Path | None = None,
        include_global: bool = True,
        kind: str | None = None,
        top_k: int = 8,
        mmr_lambda: float = 1.0,
        use_prf: bool = False,
    ) -> list[MemoryRecord]:
        """Hybrid RRF recall combining Dual-FTS5 + Semantic Expansion + Vector + 2-Hop Graph + Episodic Neighbors."""
        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        now = time.time()

        sem_expansions = expand_semantic_terms(query, max_expansions=6)
        fts_hits = self.store.fts_search(
            query,
            scope=resolved_scope,
            include_global=include_global,
            kind=kind,
            expanded_terms=sem_expansions,
            limit=top_k * 3,
        )

        # Optional 2nd-pass Pseudo-Relevance Feedback (PRF) for multi-hop / sparse queries
        if use_prf and fts_hits:
            prf_terms = extract_prf_expansion_terms(
                query, [f"{r.title} {r.content}" for r, _ in fts_hits[:2]], max_terms=3
            )
            if prf_terms:
                prf_hits = self.store.fts_search(
                    " ".join(prf_terms),
                    scope=resolved_scope,
                    include_global=include_global,
                    kind=kind,
                    limit=top_k * 2,
                )
                seen_fts = {r.id for r, _ in fts_hits}
                max_base = fts_hits[0][1] if fts_hits else 1.0
                for pr, ps in prf_hits:
                    if pr.id not in seen_fts:
                        fts_hits.append((pr, min(max_base * 0.35, ps * 0.35)))
                        seen_fts.add(pr.id)

        is_neural_vec = get_embedding_backend_name() != "hash-ngram-128"
        vec_hits: list[tuple[MemoryRecord, float]] = []
        if is_neural_vec or len(fts_hits) < top_k:
            q_vec = get_embedding(query)
            if q_vec:
                vec_hits = self.store.vector_search(
                    q_vec, scope=resolved_scope, include_global=include_global, kind=kind, limit=top_k * 3
                )

        # 3rd signal: Bi-Temporal & Causal Knowledge Graph 2-hop traversal (with semantic expansion seeds)
        fts_toks, short_toks = _extract_search_tokens(query)
        seed_entities = list(dict.fromkeys([*fts_toks[:8], *short_toks[:4], *sem_expansions[:3]]))
        graph_hits = self.graph.query_related_memory_ids(
            seed_entities, scope=resolved_scope, include_global=include_global, hops=2, limit=top_k * 2
        )

        # Score-Preserving RRF (k=60) across Dual-FTS5 + Neural Vector + Temporal Graph + Episodic Neighbors
        rrf_k = 60.0
        rrf_scores: dict[str, float] = {}
        records_by_id: dict[str, MemoryRecord] = {}

        max_fts = max((s for _, s in fts_hits), default=1.0) or 1.0
        vec_weight = 1.15 if is_neural_vec else 0.45

        for rank, (rec, raw_score) in enumerate(fts_hits, start=1):
            records_by_id[rec.id] = rec
            norm_bm25 = max(0.0, raw_score / max_fts)
            rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + (1.15 / (rrf_k + rank)) * (0.65 + 0.70 * norm_bm25)

            # Episodic adjacency: surface immediate conversational continuation (next_id / prev_id) for top-3 hits
            if rank <= 3 and rec.metadata:
                for adj_key, adj_w in (("next_id", 0.38), ("prev_id", 0.25)):
                    adj_id = rec.metadata.get(adj_key)
                    if isinstance(adj_id, str) and adj_id:
                        adj_rec = records_by_id.get(adj_id) or self.store.get(adj_id)
                        if adj_rec and adj_rec.superseded_by is None and (kind is None or adj_rec.kind == kind):
                            records_by_id[adj_rec.id] = adj_rec
                            rrf_scores[adj_rec.id] = rrf_scores.get(adj_rec.id, 0.0) + adj_w / (rrf_k + rank + 2)

        for rank, (rec, _sim) in enumerate(vec_hits, start=1):
            records_by_id[rec.id] = rec
            rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + vec_weight / (rrf_k + rank)

        for rank, (mem_id, _gweight) in enumerate(graph_hits, start=1):
            rec = records_by_id.get(mem_id) or self.store.get(mem_id)
            if rec and rec.superseded_by is None and (kind is None or rec.kind == kind):
                records_by_id[rec.id] = rec
                rrf_scores[rec.id] = rrf_scores.get(rec.id, 0.0) + 0.9 / (rrf_k + rank)

        all_query_terms = [t.lower() for t in (fts_toks + short_toks) if t]
        ranked: list[MemoryRecord] = []
        for rid, base_rrf in rrf_scores.items():
            rec = records_by_id[rid]
            age = max(0.0, now - rec.last_accessed_at)
            retention = weibull_retention(age, rec.access_count, rec.reinforced_count)
            scope_boost = 1.15 if rec.scope == resolved_scope else 1.0
            coverage_boost = 1.0
            if all_query_terms and len(all_query_terms) <= 6:
                haystack = f"{rec.title} {rec.content} {' '.join(rec.tags)}".lower()
                matched = sum(1 for t in all_query_terms if t in haystack)
                coverage_boost = 1.0 + 0.25 * (matched / len(all_query_terms))
            final_score = base_rrf * (0.5 + 0.5 * rec.importance) * retention * scope_boost * coverage_boost
            rec.score = final_score
            ranked.append(rec)

        ranked.sort(key=lambda r: r.score, reverse=True)
        if mmr_lambda < 0.999 and len(ranked) > 1:
            chosen_ids = mmr_diversify(
                [(r.id, r.score, f"{r.title} {r.content}") for r in ranked[: top_k * 3]],
                top_k=top_k,
                mmr_lambda=mmr_lambda,
            )
            by_id = {r.id: r for r in ranked}
            top_results = [by_id[cid] for cid in chosen_ids if cid in by_id]
        else:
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
                    for body_line in m.content.splitlines():
                        lines.append(f"  {body_line}")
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
        """Lossless two-way sync from a human-edited Markdown file back into SQLite.

        Supports both `export_markdown()` multi-line format (title + metadata + backtick tags
        + indented body lines) and hand-written single-line `- **Title**: body` bullets.
        """
        path = Path(input_path)
        if not path.exists():
            return {"imported": 0, "updated": 0, "reinforced": 0}

        resolved_scope = self.resolve_scope(scope=scope, cwd=cwd)
        current_kind = "fact"
        in_profile_section = False
        counts = {"imported": 0, "updated": 0, "reinforced": 0}

        raw_lines = path.read_text(encoding="utf-8").splitlines()
        parsed_entries: list[dict[str, Any]] = []
        current_entry: dict[str, Any] | None = None

        def _flush() -> None:
            nonlocal current_entry
            if current_entry is not None:
                parsed_entries.append(current_entry)
                current_entry = None

        bullet_re = re.compile(
            r"^-\s+\*\*(.+?)\*\*(?:\s*\(`(mem_[a-f0-9]+)`[^)]*\))?(.*)$"
        )

        for raw_line in raw_lines:
            stripped = raw_line.strip()
            if not stripped:
                continue

            h2 = re.match(r"^##\s+(.+)", stripped)
            if h2:
                _flush()
                heading = h2.group(1).strip()
                in_profile_section = heading.lower().startswith("preferences") or "profile" in heading.lower()
                first_word = re.match(r"^([A-Za-z]+)", heading)
                if not in_profile_section and first_word:
                    candidate = first_word.group(1).lower()
                    if candidate in MEMORY_KINDS:
                        current_kind = candidate
                continue

            if in_profile_section:
                prof_m = re.match(r"^-\s+\*\*(.+?)\*\*[:：]\s*(.+)$", stripped)
                if prof_m:
                    self.set_profile(prof_m.group(1).strip(), prof_m.group(2).strip(), scope=resolved_scope)
                continue

            # Indented continuation body line belonging to the current bullet
            if current_entry is not None and (raw_line.startswith("  ") or raw_line.startswith("\t")):
                current_entry["body_lines"].append(stripped)
                continue

            m = bullet_re.match(stripped)
            if m:
                _flush()
                title = m.group(1).strip()
                rec_id = m.group(2)  # may be None for human-authored bullets
                rest = m.group(3).strip()

                # Extract backtick tags like `sqlite` `fts5` when exported format is used
                tags: list[str] = []
                inline_body = ""
                if rec_id is not None:
                    tags = re.findall(r"`([^`]+)`", rest)
                    # Anything left after removing backtick tags and leading colon is inline body
                    rem = re.sub(r"`[^`]+`", "", rest).lstrip(":： ").strip()
                    if rem:
                        inline_body = rem
                else:
                    inline_body = rest.lstrip(":： ").strip()

                current_entry = {
                    "id": rec_id,
                    "kind": current_kind,
                    "title": title,
                    "tags": tags,
                    "body_lines": [inline_body] if inline_body else [],
                }

        _flush()

        for entry in parsed_entries:
            body = "\n".join(entry["body_lines"]).strip() or entry["title"]
            rec_id = entry["id"]
            if rec_id:
                existing = self.store.get(rec_id)
                if existing and existing.superseded_by is None:
                    if (
                        existing.title != entry["title"]
                        or existing.content != body
                        or (entry["tags"] and set(existing.tags) != set(entry["tags"]))
                    ):
                        self.update_memory(
                            rec_id,
                            title=entry["title"],
                            content=body,
                            kind=entry["kind"],
                            tags=entry["tags"] or existing.tags,
                            cwd=cwd,
                        )
                        counts["updated"] += 1
                    else:
                        counts["reinforced"] += 1
                    continue

            res = self.remember(
                content=body,
                title=entry["title"],
                kind=entry["kind"],
                tags=entry["tags"],
                scope=resolved_scope,
                cwd=cwd,
                source_agent="markdown-sync",
            )
            if res.get("status") == "created":
                counts["imported"] += 1
            elif res.get("status") == "reinforced":
                counts["reinforced"] += 1

        return counts
