"""Lightweight Temporal Knowledge Graph (SQLite-backed) for ultra-memory.

Stores (subject, predicate, object) triples with temporal validity
(valid_from / valid_to) so superseded facts remain auditable while
active 1-hop and 2-hop graph traversal boosts hybrid recall.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
import uuid
from typing import Any


# Heuristic relation patterns (English + Chinese) for zero-dependency extraction
_RELATION_PATTERNS = [
    # "A uses B", "A depends on B", "A replaced B", "A connects to B"
    (re.compile(r"\b([A-Za-z][A-Za-z0-9_.\-]{1,30})\s+(uses|depends on|replaced|connects to|calls|extends|implements)\s+([A-Za-z][A-Za-z0-9_.\-]{1,30})\b", re.I), None),
    # Chinese: "X 采用/使用/依赖/替代/连接 Y"
    (re.compile(r"([A-Za-z0-9_\u4e00-\u9fff]{2,16})(采用|使用|依赖|替代|换成|连接)([A-Za-z0-9_\u4e00-\u9fff]{2,20})"), None),
]


def extract_triples_llm(text: str) -> list[tuple[str, str, str]]:
    """Extract (subject, predicate, object) triples via configured LLM if available."""
    llm_url = os.environ.get("ULTRA_MEMORY_LLM_URL", "").strip()
    llm_model = os.environ.get("ULTRA_MEMORY_LLM_MODEL", "").strip()
    if not llm_url or not llm_model or len(text.strip()) < 12:
        return []

    api_key = os.environ.get("ULTRA_MEMORY_API_KEY", os.environ.get("OPENAI_API_KEY", ""))
    url = llm_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    prompt = (
        "Extract concise knowledge graph triples from the text below.\n"
        "Return a JSON array of [subject, predicate, object] string arrays (at most 6). "
        "Return [] if no clear entity relations exist.\n\n"
        f"TEXT:\n{text[:1000]}"
    )
    payload = json.dumps(
        {
            "model": llm_model,
            "temperature": 0.0,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            msg = data["choices"][0]["message"]["content"]
            match = re.search(r"\[.*\]", msg, re.DOTALL)
            if match:
                raw = json.loads(match.group(0))
                triples: list[tuple[str, str, str]] = []
                for item in raw:
                    if isinstance(item, list) and len(item) == 3:
                        s, p, o = str(item[0]).strip(), str(item[1]).strip().lower(), str(item[2]).strip()
                        if s and p and o and s.lower() != o.lower():
                            triples.append((s, p, o))
                return triples[:6]
    except Exception:
        pass
    return []


def extract_triples_rule(text: str) -> list[tuple[str, str, str]]:
    """Extract (subject, predicate, object) triples using lightweight rules."""
    triples: list[tuple[str, str, str]] = []
    for pat, _ in _RELATION_PATTERNS:
        for m in pat.finditer(text):
            subj = m.group(1).strip()
            pred = m.group(2).strip().lower()
            obj = m.group(3).strip()
            if subj and pred and obj and subj.lower() != obj.lower():
                triples.append((subj, pred, obj))
    return list(dict.fromkeys(triples))[:10]


class TemporalGraph:
    """SQLite-backed temporal entity-relation graph sharing the same DB connection."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS graph_edges (
                id TEXT PRIMARY KEY,
                scope TEXT NOT NULL,
                subject TEXT NOT NULL,
                predicate TEXT NOT NULL,
                object TEXT NOT NULL,
                memory_id TEXT DEFAULT NULL,
                valid_from REAL NOT NULL,
                valid_to REAL DEFAULT NULL
            );
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_subj ON graph_edges(scope, subject);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_obj ON graph_edges(scope, object);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_mem ON graph_edges(memory_id);")
        self._conn.commit()

    def add_triple(
        self,
        scope: str,
        subject: str,
        predicate: str,
        obj: str,
        *,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        """Insert a temporal edge; automatically invalidate conflicting (scope, subject, predicate)."""
        now = time.time()
        subj_n = subject.strip()
        pred_n = predicate.strip().lower()
        obj_n = obj.strip()

        # Check if exact active edge already exists
        existing = self._conn.execute(
            """
            SELECT id FROM graph_edges
            WHERE scope = ? AND lower(subject) = lower(?) AND predicate = ?
              AND lower(object) = lower(?) AND valid_to IS NULL
            """,
            (scope, subj_n, pred_n, obj_n),
        ).fetchone()
        if existing:
            return {"id": existing["id"], "status": "existing"}

        # Invalidate previous active edge for same (subject, predicate) if object changed
        with self._conn:
            self._conn.execute(
                """
                UPDATE graph_edges
                SET valid_to = ?
                WHERE scope = ? AND lower(subject) = lower(?) AND predicate = ?
                  AND valid_to IS NULL
                """,
                (now, scope, subj_n, pred_n),
            )
            eid = f"edge_{uuid.uuid4().hex[:10]}"
            self._conn.execute(
                """
                INSERT INTO graph_edges (id, scope, subject, predicate, object, memory_id, valid_from, valid_to)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (eid, scope, subj_n, pred_n, obj_n, memory_id, now),
            )
        return {"id": eid, "status": "created"}

    def ingest_text(self, scope: str, text: str, memory_id: str | None = None, use_llm: bool = True) -> int:
        triples = extract_triples_rule(text)
        if use_llm:
            llm_triples = extract_triples_llm(text)
            if llm_triples:
                triples = list(dict.fromkeys([*triples, *llm_triples]))
        for s, p, o in triples:
            self.add_triple(scope, s, p, o, memory_id=memory_id)
        return len(triples)

    def query_as_of(
        self,
        *,
        scope: str,
        entity: str | None = None,
        as_of: float | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Point-in-time temporal query: return edges that were valid at timestamp `as_of`."""
        ts = as_of if as_of is not None else time.time()
        clauses = ["scope = ?", "valid_from <= ?", "(valid_to IS NULL OR valid_to > ?)"]
        params: list[Any] = [scope, ts, ts]
        if entity:
            pat = f"%{entity.strip()}%"
            clauses.append("(lower(subject) LIKE lower(?) OR lower(object) LIKE lower(?))")
            params.extend([pat, pat])

        sql = f"""
            SELECT id, scope, subject, predicate, object, memory_id, valid_from, valid_to
            FROM graph_edges
            WHERE {' AND '.join(clauses)}
            ORDER BY valid_from DESC
            LIMIT ?
        """
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def query_related_memory_ids(
        self,
        entities: list[str],
        *,
        scope: str,
        include_global: bool = True,
        hops: int = 2,
        limit: int = 20,
    ) -> list[tuple[str, float]]:
        """Traverse 1-hop and 2-hop active edges from seed entities to find related memory IDs."""
        if not entities:
            return []

        scope_clause = "scope IN (?, 'global')" if (include_global and scope != "global") else "scope = ?"
        frontier = {e.lower() for e in entities if len(e.strip()) >= 2}
        visited = set(frontier)
        mem_scores: dict[str, float] = {}

        for hop in range(1, max(1, hops) + 1):
            if not frontier:
                break
            next_frontier: set[str] = set()
            weight = 1.0 / hop
            for ent in list(frontier)[:12]:
                pat = f"%{ent}%"
                rows = self._conn.execute(
                    f"""
                    SELECT subject, object, memory_id FROM graph_edges
                    WHERE {scope_clause} AND valid_to IS NULL
                      AND (lower(subject) LIKE ? OR lower(object) LIKE ?)
                    LIMIT 30
                    """,
                    (scope, pat, pat),
                ).fetchall()
                for r in rows:
                    if r["memory_id"]:
                        mem_scores[r["memory_id"]] = max(mem_scores.get(r["memory_id"], 0.0), weight)
                    for neighbor in (r["subject"].lower(), r["object"].lower()):
                        if neighbor not in visited:
                            visited.add(neighbor)
                            next_frontier.add(neighbor)
            frontier = next_frontier

        ranked = sorted(mem_scores.items(), key=lambda x: x[1], reverse=True)
        return ranked[:limit]

    def list_edges(self, scope: str | None = None, active_only: bool = True, limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if active_only:
            clauses.append("valid_to IS NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM graph_edges {where} ORDER BY valid_from DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
        return [dict(r) for r in rows]
