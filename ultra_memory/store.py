"""SQLite + FTS5 storage layer for ultra-memory v5.1.

Zero external service dependencies, thread-safe (RLock), ACID WAL concurrency,
cascade cleanup for graph edges, optional sqlite-vec acceleration, and legacy v4 migration.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    import numpy as _np  # type: ignore
except ImportError:
    _np = None


DEFAULT_HOME = Path(os.environ.get("ULTRA_MEMORY_HOME", Path.home() / ".ultra-memory"))

MEMORY_KINDS = (
    "decision",    # Architecture / technical decisions (ADR)
    "lesson",      # Bug root causes, pitfalls, lessons learned
    "preference",  # User / coding style / workflow preferences
    "fact",        # Project facts, constraints, domain knowledge
    "entity",      # Key files, functions, services, configs
    "episode",     # High-level task/session summary
    "op",          # Low-level operation log (optional)
)

MEMORY_TIERS = ("core", "working", "peripheral")


def _now() -> float:
    return time.time()


def pack_embedding(vec: list[float] | None) -> bytes | None:
    if not vec:
        return None
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack_embedding(blob: bytes | None) -> list[float] | None:
    if not blob:
        return None
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


@dataclass
class MemoryRecord:
    id: str
    scope: str
    kind: str
    tier: str
    title: str
    content: str
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    importance: float = 0.5
    access_count: int = 0
    reinforced_count: int = 1
    superseded_by: str | None = None
    source_agent: str = "unknown"
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    last_accessed_at: float = field(default_factory=_now)
    score: float = 0.0  # transient search score

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scope": self.scope,
            "kind": self.kind,
            "tier": self.tier,
            "title": self.title,
            "content": self.content,
            "tags": self.tags,
            "metadata": self.metadata,
            "importance": round(self.importance, 3),
            "access_count": self.access_count,
            "reinforced_count": self.reinforced_count,
            "superseded_by": self.superseded_by,
            "source_agent": self.source_agent,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_accessed_at": self.last_accessed_at,
            "score": round(self.score, 4),
        }


_ZH_STOPWORDS = frozenset(
    "的了是在和与或把被用这那有怎么如何为什么之前以前那个什么问题一下可以吗呢啊吧呀"
)


_EN_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "which", "who", "whom", "where", "when", "why", "how", "did", "does",
        "has", "have", "had", "can", "could", "should", "would", "will", "about",
        "into", "over", "after", "before", "between", "there", "their", "they",
        "his", "her", "she", "him", "you", "your", "our", "out", "not", "but",
        "been", "being", "than", "then", "also", "just", "very", "more", "most",
        "some", "any", "all", "one", "two", "get", "got", "going", "like", "know",
    }
)


def _extract_search_tokens(query: str) -> tuple[list[str], list[str]]:
    """Split a mixed CJK/English query into FTS5 (>=3 char) and short (2 char) tokens.

    Handles spaceless long Chinese sentences by stripping common filler chars
    and generating sliding 3-char (for FTS5 trigram) and 2-char (for LIKE) chunks.
    Filters noisy English stopwords and adds basic singular stems for plural English nouns.
    """
    fts_tokens: list[str] = []
    short_tokens: list[str] = []

    for word in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_.\-]*", query):
        wl = word.lower()
        if wl in _EN_STOPWORDS:
            continue
        if len(word) >= 3:
            fts_tokens.append(word)
            # Lightweight English plural stemming (e.g. events -> event, errors -> error)
            if len(wl) >= 5 and wl.endswith("s") and not wl.endswith("ss"):
                fts_tokens.append(word[:-1])
        elif len(word) == 2:
            short_tokens.append(word)

    for seg in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(seg) <= 3:
            if len(seg) == 3:
                fts_tokens.append(seg)
            elif len(seg) == 2:
                short_tokens.append(seg)
            continue

        cleaned_runs = re.split(f"[{''.join(_ZH_STOPWORDS)}]+", seg)
        for run in cleaned_runs:
            if len(run) >= 3:
                for i in range(0, min(len(run) - 2, 12)):
                    fts_tokens.append(run[i : i + 3])
            elif len(run) == 2:
                short_tokens.append(run)

    return list(dict.fromkeys(fts_tokens))[:16], list(dict.fromkeys(short_tokens))[:10]


class MemoryStore:
    """Thread-safe SQLite + FTS5 persistent store with WAL concurrency."""

    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            home = Path(os.environ.get("ULTRA_MEMORY_HOME", str(DEFAULT_HOME)))
            home.mkdir(parents=True, exist_ok=True)
            self.db_path = home / "memory.db"
        else:
            self.db_path = Path(db_path)
            if str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._sqlite_vec_enabled = self._try_load_sqlite_vec()
        self._init_schema()

    def _try_load_sqlite_vec(self) -> bool:
        """Optionally load sqlite-vec extension when installed for native C vector distance."""
        try:
            import sqlite_vec  # type: ignore

            self._conn.enable_load_extension(True)
            sqlite_vec.load(self._conn)
            self._conn.enable_load_extension(False)
            return True
        except Exception:
            return False

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.execute("PRAGMA foreign_keys=ON;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'global',
                    kind TEXT NOT NULL DEFAULT 'fact',
                    tier TEXT NOT NULL DEFAULT 'working',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    importance REAL NOT NULL DEFAULT 0.5,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    reinforced_count INTEGER NOT NULL DEFAULT 1,
                    superseded_by TEXT DEFAULT NULL,
                    source_agent TEXT NOT NULL DEFAULT 'unknown',
                    embedding BLOB DEFAULT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_memories_tier ON memories(tier);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_memories_active ON memories(scope, superseded_by);")

            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    id UNINDEXED,
                    title,
                    content,
                    tags,
                    tokenize='trigram'
                );
                """
            )

            # Word-level Porter-stemmed FTS5 index for exact English IDF/BM25 (prevents trigram false hits like art->party)
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts_word USING fts5(
                    id UNINDEXED,
                    title,
                    content,
                    tags,
                    tokenize='porter unicode61'
                );
                """
            )

            # Backfill word FTS index transparently for existing v5.0/v5.1 databases
            word_cnt = cur.execute("SELECT COUNT(*) FROM memories_fts_word").fetchone()[0]
            mem_cnt = cur.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            if word_cnt == 0 and mem_cnt > 0:
                cur.execute(
                    """
                    INSERT INTO memories_fts_word (id, title, content, tags)
                    SELECT id, title, content, tags FROM memories
                    """
                )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    history TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (scope, key)
                );
                """
            )

            # Tombstone ledger for CRDT / LWW multi-device sync (prevents deleted memories from resurrecting)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS deleted_tombstones (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'global',
                    deleted_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _row_to_record(self, row: sqlite3.Row, score: float = 0.0) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            scope=row["scope"],
            kind=row["kind"],
            tier=row["tier"],
            title=row["title"],
            content=row["content"],
            tags=json.loads(row["tags"] or "[]"),
            metadata=json.loads(row["metadata"] or "{}"),
            importance=float(row["importance"]),
            access_count=int(row["access_count"]),
            reinforced_count=int(row["reinforced_count"]),
            superseded_by=row["superseded_by"],
            source_agent=row["source_agent"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            last_accessed_at=float(row["last_accessed_at"]),
            score=score,
        )

    def insert(
        self,
        *,
        scope: str,
        kind: str,
        tier: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
        source_agent: str = "unknown",
        embedding: list[float] | None = None,
        record_id: str | None = None,
        created_at: float | None = None,
    ) -> MemoryRecord:
        rid = record_id or f"mem_{uuid.uuid4().hex[:12]}"
        ts = created_at if created_at is not None else _now()
        tags_list = list(dict.fromkeys(t.strip() for t in (tags or []) if t.strip()))
        meta_dict = metadata or {}

        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO memories (
                        id, scope, kind, tier, title, content, tags, metadata,
                        importance, access_count, reinforced_count, superseded_by,
                        source_agent, embedding, created_at, updated_at, last_accessed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        scope,
                        kind,
                        tier,
                        title,
                        content,
                        json.dumps(tags_list, ensure_ascii=False),
                        json.dumps(meta_dict, ensure_ascii=False),
                        max(0.0, min(1.0, importance)),
                        source_agent,
                        pack_embedding(embedding),
                        ts,
                        ts,
                        ts,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO memories_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
                    (rid, title, content, " ".join(tags_list)),
                )
                self._conn.execute(
                    "INSERT INTO memories_fts_word (id, title, content, tags) VALUES (?, ?, ?, ?)",
                    (rid, title, content, " ".join(tags_list)),
                )

        return MemoryRecord(
            id=rid,
            scope=scope,
            kind=kind,
            tier=tier,
            title=title,
            content=content,
            tags=tags_list,
            metadata=meta_dict,
            importance=max(0.0, min(1.0, importance)),
            source_agent=source_agent,
            created_at=ts,
            updated_at=ts,
            last_accessed_at=ts,
        )

    def update(
        self,
        record_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        kind: str | None = None,
        tier: str | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float | None = None,
        embedding: list[float] | None = None,
    ) -> MemoryRecord | None:
        """Update an existing memory in place while preserving its ID, access_count, and created_at."""
        with self._lock:
            existing = self.get(record_id)
            if not existing:
                return None

            new_title = title if title is not None else existing.title
            new_content = content if content is not None else existing.content
            new_kind = kind if (kind in MEMORY_KINDS) else existing.kind
            new_tier = tier if (tier in MEMORY_TIERS) else existing.tier
            new_tags = (
                list(dict.fromkeys(t.strip() for t in tags if t.strip()))
                if tags is not None
                else existing.tags
            )
            new_meta = metadata if metadata is not None else existing.metadata
            new_imp = max(0.0, min(1.0, importance)) if importance is not None else existing.importance
            ts = _now()

            with self._conn:
                if embedding is not None:
                    self._conn.execute(
                        """
                        UPDATE memories
                        SET title = ?, content = ?, kind = ?, tier = ?, tags = ?,
                            metadata = ?, importance = ?, embedding = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            new_title,
                            new_content,
                            new_kind,
                            new_tier,
                            json.dumps(new_tags, ensure_ascii=False),
                            json.dumps(new_meta, ensure_ascii=False),
                            new_imp,
                            pack_embedding(embedding),
                            ts,
                            record_id,
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE memories
                        SET title = ?, content = ?, kind = ?, tier = ?, tags = ?,
                            metadata = ?, importance = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            new_title,
                            new_content,
                            new_kind,
                            new_tier,
                            json.dumps(new_tags, ensure_ascii=False),
                            json.dumps(new_meta, ensure_ascii=False),
                            new_imp,
                            ts,
                            record_id,
                        ),
                    )
                self._conn.execute("DELETE FROM memories_fts WHERE id = ?", (record_id,))
                self._conn.execute(
                    "INSERT INTO memories_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
                    (record_id, new_title, new_content, " ".join(new_tags)),
                )
                self._conn.execute("DELETE FROM memories_fts_word WHERE id = ?", (record_id,))
                self._conn.execute(
                    "INSERT INTO memories_fts_word (id, title, content, tags) VALUES (?, ?, ?, ?)",
                    (record_id, new_title, new_content, " ".join(new_tags)),
                )
            return self.get(record_id)

    def get(self, record_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE id = ?", (record_id,)
            ).fetchone()
            return self._row_to_record(row) if row else None

    def reinforce(self, record_id: str, importance_boost: float = 0.05) -> MemoryRecord | None:
        ts = _now()
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE memories
                    SET reinforced_count = reinforced_count + 1,
                        importance = MIN(1.0, importance + ?),
                        updated_at = ?,
                        last_accessed_at = ?
                    WHERE id = ?
                    """,
                    (importance_boost, ts, ts, record_id),
                )
            return self.get(record_id)

    def mark_superseded(self, old_id: str, new_id: str) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE memories SET superseded_by = ?, updated_at = ? WHERE id = ?",
                    (new_id, _now(), old_id),
                )

    def touch_access(self, record_ids: list[str]) -> None:
        if not record_ids:
            return
        ts = _now()
        with self._lock:
            with self._conn:
                self._conn.executemany(
                    "UPDATE memories SET access_count = access_count + 1, last_accessed_at = ? WHERE id = ?",
                    [(ts, rid) for rid in record_ids],
                )

    def _cascade_delete_graph_edges(self, record_ids: list[str]) -> None:
        """Delete orphaned graph_edges associated with removed memory IDs (if graph table exists)."""
        if not record_ids:
            return
        try:
            self._conn.executemany("DELETE FROM graph_edges WHERE memory_id = ?", [(i,) for i in record_ids])
        except sqlite3.OperationalError:
            pass

    def delete(self, record_id: str) -> bool:
        with self._lock:
            existing = self.get(record_id)
            scope = existing.scope if existing else "global"
            ts = _now()
            with self._conn:
                cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (record_id,))
                self._conn.execute("DELETE FROM memories_fts WHERE id = ?", (record_id,))
                self._conn.execute("DELETE FROM memories_fts_word WHERE id = ?", (record_id,))
                self._cascade_delete_graph_edges([record_id])
                if cur.rowcount > 0:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO deleted_tombstones (id, scope, deleted_at) VALUES (?, ?, ?)",
                        (record_id, scope, ts),
                    )
                return cur.rowcount > 0

    def list_memories(
        self,
        *,
        scope: str | None = None,
        include_global: bool = False,
        kind: str | None = None,
        tier: str | None = None,
        include_superseded: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []

        if scope:
            if include_global and scope != "global":
                clauses.append("scope IN (?, 'global')")
                params.append(scope)
            else:
                clauses.append("scope = ?")
                params.append(scope)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if tier:
            clauses.append("tier = ?")
            params.append(tier)
        if not include_superseded:
            clauses.append("superseded_by IS NULL")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM memories {where} ORDER BY importance DESC, updated_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    def fts_search(
        self,
        query: str,
        *,
        scope: str | None = None,
        include_global: bool = True,
        kind: str | None = None,
        expanded_terms: list[str] | None = None,
        limit: int = 30,
    ) -> list[tuple[MemoryRecord, float]]:
        """Full-text search using Dual-FTS5 (Porter word + Trigram) + semantic expansion + short-token boost."""
        q = query.strip()
        if not q:
            return []

        scope_clause = ""
        params: list[Any] = []
        if scope:
            if include_global and scope != "global":
                scope_clause = "AND m.scope IN (?, 'global')"
                params.append(scope)
            else:
                scope_clause = "AND m.scope = ?"
                params.append(scope)

        kind_clause = ""
        if kind:
            kind_clause = "AND m.kind = ?"
            params.append(kind)

        fts_tokens, short_tokens = _extract_search_tokens(q)
        en_words = [
            w for w in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_]*", q)
            if len(w) >= 2 and w.lower() not in _EN_STOPWORDS
        ]
        en_words = list(dict.fromkeys(en_words))[:16]
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", q))

        merged: dict[str, tuple[MemoryRecord, float]] = {}

        def _run_pass(w_list: list[str], tri_list: list[str], sh_list: list[str], weight: float, force_tri: bool) -> None:
            if w_list:
                word_expr = " OR ".join('"' + w.replace('"', '""') + '"' for w in w_list)
                sql_word = f"""
                    SELECT m.*, bm25(memories_fts_word, 1.5, 1.0, 1.2) AS fts_rank
                    FROM memories_fts_word f
                    JOIN memories m ON m.id = f.id
                    WHERE memories_fts_word MATCH ?
                      AND m.superseded_by IS NULL
                      {scope_clause}
                      {kind_clause}
                    ORDER BY fts_rank ASC
                    LIMIT ?
                """
                try:
                    rows = self._conn.execute(sql_word, [word_expr, *params, limit]).fetchall()
                    for r in rows:
                        rec = self._row_to_record(r)
                        score = max(0.1, -float(r["fts_rank"])) * 2.0 * weight
                        if sh_list:
                            haystack = f"{rec.title} {rec.content} {' '.join(rec.tags)}".lower()
                            matched_shorts = sum(1 for st in sh_list if st.lower() in haystack)
                            if matched_shorts > 0:
                                score *= 1.0 + 0.6 * matched_shorts
                        if rec.id in merged:
                            prev_rec, prev_s = merged[rec.id]
                            merged[rec.id] = (prev_rec, prev_s + score)
                        else:
                            merged[rec.id] = (rec, score)
                except sqlite3.OperationalError:
                    pass

            if tri_list and (force_tri or not merged or len(merged) < limit // 2):
                fts_expr = " OR ".join('"' + t.replace('"', '""') + '"' for t in tri_list)
                sql = f"""
                    SELECT m.*, bm25(memories_fts, 2.0, 1.0, 1.5) AS fts_rank
                    FROM memories_fts f
                    JOIN memories m ON m.id = f.id
                    WHERE memories_fts MATCH ?
                      AND m.superseded_by IS NULL
                      {scope_clause}
                      {kind_clause}
                    ORDER BY fts_rank ASC
                    LIMIT ?
                """
                try:
                    rows = self._conn.execute(sql, [fts_expr, *params, limit]).fetchall()
                    for r in rows:
                        rec = self._row_to_record(r)
                        tri_score = max(0.1, -float(r["fts_rank"])) * weight
                        if sh_list:
                            haystack = f"{rec.title} {rec.content} {' '.join(rec.tags)}".lower()
                            matched_shorts = sum(1 for st in sh_list if st.lower() in haystack)
                            if matched_shorts > 0:
                                tri_score *= 1.0 + 0.6 * matched_shorts
                        if rec.id in merged:
                            prev_rec, prev_score = merged[rec.id]
                            merged[rec.id] = (prev_rec, prev_score + tri_score * 0.4)
                        else:
                            merged[rec.id] = (rec, tri_score)
                except sqlite3.OperationalError:
                    pass

        with self._lock:
            # Primary pass: exact query tokens (weight = 1.0)
            _run_pass(en_words, fts_tokens, short_tokens, 1.0, has_cjk)

            # Secondary semantic expansion pass (weight = 0.45 so exact hits always outrank synonyms)
            if expanded_terms:
                exp_str = " ".join(expanded_terms)
                exp_tri, exp_short = _extract_search_tokens(exp_str)
                exp_en = [
                    w for w in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_]*", exp_str)
                    if len(w) >= 2 and w.lower() not in _EN_STOPWORDS
                ]
                exp_has_cjk = bool(re.search(r"[\u4e00-\u9fff]", exp_str))
                _run_pass(exp_en[:12], exp_tri[:12], exp_short[:8], 0.45, exp_has_cjk)
                short_tokens = list(dict.fromkeys([*short_tokens, *exp_short]))[:12]

            # Fallback: multi-token LIKE match
            if not merged or short_tokens:
                like_terms = short_tokens or [q]
                like_clauses = " OR ".join("(m.title LIKE ? OR m.content LIKE ? OR m.tags LIKE ?)" for _ in like_terms)
                like_params: list[Any] = []
                for term in like_terms:
                    pat = f"%{term}%"
                    like_params.extend([pat, pat, pat])

                sql = f"""
                    SELECT m.*
                    FROM memories m
                    WHERE m.superseded_by IS NULL
                      AND ({like_clauses})
                      {scope_clause}
                      {kind_clause}
                    ORDER BY m.importance DESC, m.updated_at DESC
                    LIMIT ?
                """
                rows = self._conn.execute(sql, [*like_params, *params, limit]).fetchall()
                for r in rows:
                    rec = self._row_to_record(r)
                    haystack = f"{rec.title} {rec.content} {' '.join(rec.tags)}".lower()
                    hit_cnt = sum(1 for term in like_terms if term.lower() in haystack)
                    like_score = 0.8 + 0.5 * hit_cnt
                    if rec.id in merged:
                        prev_rec, prev_score = merged[rec.id]
                        merged[rec.id] = (prev_rec, prev_score + like_score)
                    else:
                        merged[rec.id] = (rec, like_score)

        ranked = sorted(merged.values(), key=lambda x: x[1], reverse=True)
        return ranked[:limit]

    def vector_search(
        self,
        query_vec: list[float],
        *,
        scope: str | None = None,
        include_global: bool = True,
        kind: str | None = None,
        limit: int = 30,
    ) -> list[tuple[MemoryRecord, float]]:
        """Cosine similarity search using sqlite-vec when available, else pure-Python scan."""
        clauses = ["superseded_by IS NULL", "embedding IS NOT NULL"]
        params: list[Any] = []
        if scope:
            if include_global and scope != "global":
                clauses.append("scope IN (?, 'global')")
                params.append(scope)
            else:
                clauses.append("scope = ?")
                params.append(scope)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)

        where_sql = " AND ".join(clauses)
        expected_bytes = len(query_vec) * 4

        with self._lock:
            # Fast path: use sqlite-vec C function vec_distance_cosine() when loaded
            if self._sqlite_vec_enabled:
                q_blob = pack_embedding(query_vec)
                try:
                    sql = f"""
                        SELECT *, (1.0 - vec_distance_cosine(embedding, ?)) AS vec_sim
                        FROM memories
                        WHERE {where_sql} AND length(embedding) = ?
                        ORDER BY vec_sim DESC
                        LIMIT ?
                    """
                    rows = self._conn.execute(sql, [q_blob, *params, expected_bytes, limit]).fetchall()
                    return [
                        (self._row_to_record(r), float(r["vec_sim"]))
                        for r in rows
                        if r["vec_sim"] is not None and float(r["vec_sim"]) > 0.1
                    ]
                except sqlite3.OperationalError:
                    pass

            # Fallback: NumPy BLAS matrix search (50x faster) or pure-Python cosine scan
            sql = f"SELECT * FROM memories WHERE {where_sql} AND length(embedding) = ?"
            rows = self._conn.execute(sql, [*params, expected_bytes]).fetchall()

        if not rows:
            return []

        if _np is not None:
            q_arr = _np.asarray(query_vec, dtype=_np.float32)
            q_norm = float(_np.linalg.norm(q_arr))
            if q_norm == 0.0:
                return []
            q_unit = q_arr / q_norm
            mat = _np.vstack([_np.frombuffer(r["embedding"], dtype=_np.float32) for r in rows])
            norms = _np.linalg.norm(mat, axis=1)
            norms[norms == 0.0] = 1.0
            sims = (mat @ q_unit) / norms
            top_indices = _np.argsort(-sims)[:limit]
            out_np: list[tuple[MemoryRecord, float]] = []
            for idx in top_indices:
                s = float(sims[int(idx)])
                if s > 0.1:
                    out_np.append((self._row_to_record(rows[int(idx)]), s))
            return out_np

        scored: list[tuple[MemoryRecord, float]] = []
        for r in rows:
            vec = unpack_embedding(r["embedding"])
            if vec:
                sim = cosine_similarity(query_vec, vec)
                if sim > 0.1:
                    scored.append((self._row_to_record(r), sim))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:limit]

    def reindex(
        self,
        embed_fn: Callable[[str], list[float] | None],
        *,
        batch_embed_fn: Callable[[list[str]], list[list[float] | None]] | None = None,
        scope: str | None = None,
    ) -> dict[str, int]:
        """Rebuild embeddings and FTS5 indices (uses fast batch embedding when provided)."""
        where = "WHERE superseded_by IS NULL"
        params: list[Any] = []
        if scope:
            where += " AND scope = ?"
            params.append(scope)

        with self._lock:
            rows = self._conn.execute(
                f"SELECT id, title, content, tags FROM memories {where}", params
            ).fetchall()

        if not rows:
            return {"reindexed": 0}

        texts = [f"{r['title']}\n{r['content']}" for r in rows]
        vecs = batch_embed_fn(texts) if batch_embed_fn is not None else [embed_fn(t) for t in texts]
        ts = _now()

        with self._lock:
            with self._conn:
                for r, vec in zip(rows, vecs):
                    tags_list = json.loads(r["tags"] or "[]")
                    self._conn.execute(
                        "UPDATE memories SET embedding = ?, updated_at = ? WHERE id = ?",
                        (pack_embedding(vec), ts, r["id"]),
                    )
                    self._conn.execute("DELETE FROM memories_fts WHERE id = ?", (r["id"],))
                    self._conn.execute(
                        "INSERT INTO memories_fts (id, title, content, tags) VALUES (?, ?, ?, ?)",
                        (r["id"], r["title"], r["content"], " ".join(tags_list)),
                    )
                    self._conn.execute("DELETE FROM memories_fts_word WHERE id = ?", (r["id"],))
                    self._conn.execute(
                        "INSERT INTO memories_fts_word (id, title, content, tags) VALUES (?, ?, ?, ?)",
                        (r["id"], r["title"], r["content"], " ".join(tags_list)),
                    )
        return {"reindexed": len(rows)}

    # ── Profile CRUD ────────────────────────────────────────────────────────

    def set_profile(self, scope: str, key: str, value: str) -> dict[str, Any]:
        ts = _now()
        with self._lock:
            existing = self._conn.execute(
                "SELECT value, history FROM profiles WHERE scope = ? AND key = ?",
                (scope, key),
            ).fetchone()

            conflict = False
            history: list[dict[str, Any]] = []
            if existing:
                old_val = existing["value"]
                history = json.loads(existing["history"] or "[]")
                if old_val != value:
                    conflict = True
                    history.append({"old_value": old_val, "replaced_at": ts})

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO profiles (scope, key, value, history, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(scope, key) DO UPDATE SET
                        value = excluded.value,
                        history = excluded.history,
                        updated_at = excluded.updated_at
                    """,
                    (scope, key, value, json.dumps(history, ensure_ascii=False), ts),
                )
        return {"scope": scope, "key": key, "value": value, "conflict": conflict, "history_count": len(history)}

    def get_profile(self, scope: str, include_global: bool = True) -> dict[str, str]:
        result: dict[str, str] = {}
        with self._lock:
            if include_global and scope != "global":
                rows = self._conn.execute(
                    "SELECT key, value FROM profiles WHERE scope = 'global'"
                ).fetchall()
                for r in rows:
                    result[r["key"]] = r["value"]

            rows = self._conn.execute(
                "SELECT key, value FROM profiles WHERE scope = ?", (scope,)
            ).fetchall()
            for r in rows:
                result[r["key"]] = r["value"]
        return result

    # ── Stats & GC ──────────────────────────────────────────────────────────

    def stats(self, scope: str | None = None) -> dict[str, Any]:
        where = "WHERE scope = ?" if scope else ""
        params = [scope] if scope else []

        with self._lock:
            total = self._conn.execute(f"SELECT COUNT(*) FROM memories {where}", params).fetchone()[0]
            active_where = f"{where} AND superseded_by IS NULL" if where else "WHERE superseded_by IS NULL"
            active = self._conn.execute(f"SELECT COUNT(*) FROM memories {active_where}", params).fetchone()[0]

            by_kind = dict(
                self._conn.execute(
                    f"SELECT kind, COUNT(*) FROM memories {active_where} GROUP BY kind", params
                ).fetchall()
            )
            by_tier = dict(
                self._conn.execute(
                    f"SELECT tier, COUNT(*) FROM memories {active_where} GROUP BY tier", params
                ).fetchall()
            )
            scopes = [
                {"scope": r[0], "count": r[1]}
                for r in self._conn.execute(
                    "SELECT scope, COUNT(*) FROM memories WHERE superseded_by IS NULL GROUP BY scope ORDER BY COUNT(*) DESC"
                ).fetchall()
            ]
        return {
            "db_path": str(self.db_path),
            "sqlite_vec_enabled": self._sqlite_vec_enabled,
            "total": total,
            "active": active,
            "superseded": total - active,
            "by_kind": by_kind,
            "by_tier": by_tier,
            "scopes": scopes,
        }

    def gc(self, days: int = 90, dry_run: bool = True) -> dict[str, Any]:
        cutoff = _now() - days * 86400
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, scope, kind, title FROM memories
                WHERE tier = 'peripheral'
                  AND access_count < 2
                  AND updated_at < ?
                """,
                (cutoff,),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if not dry_run and ids:
                ts = _now()
                with self._conn:
                    self._conn.executemany("DELETE FROM memories WHERE id = ?", [(i,) for i in ids])
                    self._conn.executemany("DELETE FROM memories_fts WHERE id = ?", [(i,) for i in ids])
                    self._conn.executemany("DELETE FROM memories_fts_word WHERE id = ?", [(i,) for i in ids])
                    self._cascade_delete_graph_edges(ids)
                    self._conn.executemany(
                        "INSERT OR REPLACE INTO deleted_tombstones (id, scope, deleted_at) VALUES (?, 'global', ?)",
                        [(i, ts) for i in ids],
                    )
        return {"dry_run": dry_run, "days": days, "affected_count": len(ids), "ids": ids[:20]}

    # ── Legacy v4 JSONL Migration ───────────────────────────────────────────

    def migrate_from_legacy(self, legacy_home: Path | None = None) -> dict[str, int]:
        """Import v4 JSONL knowledge_base, user_profile, and high-value ops into SQLite."""
        home = legacy_home or self.db_path.parent
        counts = {"knowledge": 0, "profile": 0, "ops": 0, "skipped": 0}

        kb_file = home / "semantic" / "knowledge_base.jsonl"
        if kb_file.exists():
            for line in kb_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    title = str(item.get("title") or item.get("topic") or "Untitled")[:200]
                    content = str(item.get("content") or item.get("summary") or "")
                    if not content:
                        counts["skipped"] += 1
                        continue
                    self.insert(
                        scope="global",
                        kind="fact",
                        tier="core",
                        title=title,
                        content=content,
                        tags=item.get("tags", []),
                        importance=0.8,
                        source_agent="legacy-v4",
                    )
                    counts["knowledge"] += 1
                except Exception:
                    counts["skipped"] += 1

        profile_file = home / "semantic" / "user_profile.json"
        if profile_file.exists():
            try:
                data = json.loads(profile_file.read_text(encoding="utf-8", errors="ignore"))
                for k, v in data.items():
                    if isinstance(v, (str, int, float, bool)):
                        self.set_profile("global", str(k), str(v))
                        counts["profile"] += 1
            except Exception:
                pass

        sessions_dir = home / "sessions"
        if sessions_dir.exists():
            for ops_file in sessions_dir.glob("*/ops.jsonl"):
                for line in ops_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if not line.strip():
                        continue
                    try:
                        op = json.loads(line)
                        op_type = op.get("type", "")
                        if op_type not in ("decision", "milestone", "error", "user_instruction"):
                            counts["skipped"] += 1
                            continue
                        kind_map = {
                            "decision": "decision",
                            "milestone": "episode",
                            "error": "lesson",
                            "user_instruction": "preference",
                        }
                        summary = str(op.get("summary") or "").strip()
                        if not summary:
                            counts["skipped"] += 1
                            continue
                        self.insert(
                            scope=f"project:{ops_file.parent.name}",
                            kind=kind_map[op_type],
                            tier="core" if op_type in ("decision", "milestone") else "working",
                            title=summary[:120],
                            content=summary,
                            tags=op.get("tags", []),
                            importance=float(op.get("importance", 0.7)),
                            source_agent="legacy-v4",
                        )
                        counts["ops"] += 1
                    except Exception:
                        counts["skipped"] += 1

        return counts
