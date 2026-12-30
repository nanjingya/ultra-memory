"""4-Timestamp Bi-Temporal & Causal Knowledge Graph (SQLite-backed, thread-safe).

Capabilities:
  1. True Bi-Temporal Model (4 timestamps):
     - Valid Time Interval   : [event_time, event_end_time) — when true in the real world
     - Transaction Interval  : [valid_from, valid_to) — when recorded/retired in the DB
  2. Rich Natural Date Parsing: ISO (`2026-03-15`), Chinese (`2026年3月15日`),
     English (`7 May 2023`, `May 8, 2023`), and range (`from 2024-01-01 to 2025-06-01`).
  3. Entity Registry & Alias Canonicalization (`graph_entities` + `graph_aliases`):
     - Bridges `PG` / `Postgres` <-> `PostgreSQL`, `K8s` <-> `Kubernetes`, plus custom aliases.
  4. Multi-Hop Graph Reasoning:
     - `find_path(scope, source, target, max_hops=4)` : BFS shortest relational/causal path
     - `trace_causes(scope, entity, max_depth=4)`     : Upstream/downstream causal lineage (`WHY`)
     - `entity_timeline(scope, entity)`               : Full chronological evolution (active + retired)
"""

from __future__ import annotations

from collections import deque
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any


_DEFAULT_ALIASES: dict[str, str] = {
    "pg": "PostgreSQL",
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "k8s": "Kubernetes",
    "kubernetes": "Kubernetes",
    "js": "JavaScript",
    "javascript": "JavaScript",
    "ts": "TypeScript",
    "typescript": "TypeScript",
    "mongo": "MongoDB",
    "mongodb": "MongoDB",
    "valkey": "Valkey",
    "redis": "Redis",
}

_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_ISO_DATE_RE = re.compile(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b")
_ZH_DATE_RE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日?")
_EN_DMY_RE = re.compile(
    r"\b(\d{1,2})\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?),?\s+(20\d{2})\b",
    re.I,
)
_EN_MDY_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(20\d{2})\b",
    re.I,
)
_RANGE_ISO_RE = re.compile(
    r"(?:from|between|自|从)\s*(20\d{2})[-/](\d{1,2})(?:[-/](\d{1,2}))?\s*(?:to|until|and|至|到|~|—)\s*(20\d{2})[-/](\d{1,2})(?:[-/](\d{1,2}))?",
    re.I,
)

# Heuristic relation patterns (English + Chinese) for zero-dependency extraction
_RELATION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Causal patterns (edge_type="causal")
    (
        re.compile(
            r"\b([A-Za-z][A-Za-z0-9_.\-]{1,30})\s+(caused by|due to|motivated by|triggered by|fixed by|resolved by)\s+([A-Za-z0-9_.\- ]{2,40})",
            re.I,
        ),
        "causal",
    ),
    (
        re.compile(
            r"([A-Za-z0-9_\u4e00-\u9fff]{2,20})(?:的)?(根因是|导致|因为|引发|修复方式是)([A-Za-z0-9_=\-\u4e00-\u9fff]{2,28})"
        ),
        "causal",
    ),
    # Structural relation patterns (edge_type="relation")
    (
        re.compile(
            r"\b([A-Za-z][A-Za-z0-9_.\-]{1,30})\s+(uses|depends on|replaced|connects to|calls|extends|implements|migrated to)\s+([A-Za-z][A-Za-z0-9_.\-]{1,30})\b",
            re.I,
        ),
        "relation",
    ),
    (
        re.compile(r"([A-Za-z0-9_\u4e00-\u9fff]{2,16})(采用|使用|依赖|替代|换成|迁移到|连接)([A-Za-z0-9_\u4e00-\u9fff]{2,20})"),
        "relation",
    ),
]


def _safe_utc_ts(year: int, month: int, day: int) -> float | None:
    try:
        return datetime(year, month, day, tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def extract_event_interval(text: str, default_ts: float | None = None) -> tuple[float, float | None]:
    """Extract `(event_time, event_end_time)` from ISO, Chinese, or English dates/ranges."""
    rm = _RANGE_ISO_RE.search(text)
    if rm:
        t1 = _safe_utc_ts(int(rm.group(1)), int(rm.group(2)), int(rm.group(3) or 1))
        t2 = _safe_utc_ts(int(rm.group(4)), int(rm.group(5)), int(rm.group(6) or 1))
        if t1 is not None and t2 is not None and t2 >= t1:
            return t1, t2

    for pat in (_ISO_DATE_RE, _ZH_DATE_RE):
        m = pat.search(text)
        if m:
            ts = _safe_utc_ts(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if ts is not None:
                return ts, None

    m_dmy = _EN_DMY_RE.search(text)
    if m_dmy:
        mon = _MONTH_MAP.get(m_dmy.group(2).lower()[:3])
        if mon:
            ts = _safe_utc_ts(int(m_dmy.group(3)), mon, int(m_dmy.group(1)))
            if ts is not None:
                return ts, None

    m_mdy = _EN_MDY_RE.search(text)
    if m_mdy:
        mon = _MONTH_MAP.get(m_mdy.group(1).lower()[:3])
        if mon:
            ts = _safe_utc_ts(int(m_mdy.group(3)), mon, int(m_mdy.group(2)))
            if ts is not None:
                return ts, None

    return (default_ts if default_ts is not None else time.time()), None


def extract_event_time(text: str, default_ts: float | None = None) -> float:
    """Extract start event timestamp from text, or default to now."""
    ev_start, _ = extract_event_interval(text, default_ts=default_ts)
    return ev_start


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
        "Extract concise knowledge graph triples (including causal links like caused_by / motivated_by) from the text.\n"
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
    return [(s, p, o) for s, p, o, _ in extract_typed_triples_rule(text)]


def extract_typed_triples_rule(text: str) -> list[tuple[str, str, str, str]]:
    """Extract (subject, predicate, object, edge_type) quads using lightweight rules."""
    quads: list[tuple[str, str, str, str]] = []
    for pat, etype in _RELATION_PATTERNS:
        for m in pat.finditer(text):
            subj = m.group(1).strip()
            pred = m.group(2).strip().lower()
            obj = m.group(3).strip().rstrip(".,;。，；")
            if subj and pred and obj and subj.lower() != obj.lower():
                quads.append((subj, pred, obj, etype))
    return list(dict.fromkeys(quads))[:10]


def _infer_edge_type(predicate: str) -> str:
    p = predicate.lower()
    if any(k in p for k in ("cause", "due", "motivat", "trigger", "fix", "resolv", "根因", "导致", "因为", "引发", "修复")):
        return "causal"
    return "relation"


def _fmt_iso(ts: float | None) -> str | None:
    if ts is None or ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TemporalGraph:
    """Thread-safe SQLite-backed 4-timestamp bi-temporal & causal entity-relation graph."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock | None = None):
        self._conn = conn
        self._lock = lock or threading.RLock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS graph_edges (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object TEXT NOT NULL,
                    edge_type TEXT NOT NULL DEFAULT 'relation',
                    memory_id TEXT DEFAULT NULL,
                    event_time REAL NOT NULL DEFAULT 0,
                    event_end_time REAL DEFAULT NULL,
                    valid_from REAL NOT NULL,
                    valid_to REAL DEFAULT NULL
                );
                """
            )
            cols = {r[1] for r in cur.execute("PRAGMA table_info(graph_edges)").fetchall()}
            if "edge_type" not in cols:
                cur.execute("ALTER TABLE graph_edges ADD COLUMN edge_type TEXT NOT NULL DEFAULT 'relation';")
            if "event_time" not in cols:
                cur.execute("ALTER TABLE graph_edges ADD COLUMN event_time REAL NOT NULL DEFAULT 0;")
                cur.execute("UPDATE graph_edges SET event_time = valid_from WHERE event_time = 0;")
            if "event_end_time" not in cols:
                cur.execute("ALTER TABLE graph_edges ADD COLUMN event_end_time REAL DEFAULT NULL;")

            cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_subj ON graph_edges(scope, subject);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_obj ON graph_edges(scope, object);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_mem ON graph_edges(memory_id);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_graph_etype ON graph_edges(scope, edge_type);")

            # Entity registry & alias canonicalization tables
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS graph_entities (
                    scope TEXT NOT NULL,
                    name TEXT NOT NULL,
                    entity_type TEXT NOT NULL DEFAULT 'concept',
                    mention_count INTEGER NOT NULL DEFAULT 1,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (scope, name)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS graph_aliases (
                    scope TEXT NOT NULL,
                    alias_lower TEXT NOT NULL,
                    canonical_name TEXT NOT NULL,
                    PRIMARY KEY (scope, alias_lower)
                );
                """
            )
            self._conn.commit()

    # ── Entity Canonicalization & Aliases ───────────────────────────────────

    def register_alias(self, scope: str, alias: str, canonical_name: str) -> dict[str, str]:
        """Map an alias (e.g. 'PG', 'AuthSvc') to a canonical entity name ('PostgreSQL', 'AuthService')."""
        al = alias.strip().lower()
        can = canonical_name.strip()
        if not al or not can:
            return {"alias": alias, "canonical": canonical_name}
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO graph_aliases (scope, alias_lower, canonical_name)
                    VALUES (?, ?, ?)
                    ON CONFLICT(scope, alias_lower) DO UPDATE SET canonical_name = excluded.canonical_name
                    """,
                    (scope, al, can),
                )
        return {"scope": scope, "alias": al, "canonical": can}

    def resolve_entity(self, scope: str, name: str) -> str:
        """Resolve an entity name through custom scope/global aliases and built-in tech aliases."""
        cleaned = name.strip()
        if not cleaned:
            return cleaned
        low = cleaned.lower()
        with self._lock:
            row = self._conn.execute(
                """
                SELECT canonical_name FROM graph_aliases
                WHERE alias_lower = ? AND scope IN (?, 'global')
                ORDER BY CASE WHEN scope = ? THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (low, scope, scope),
            ).fetchone()
            if row:
                return str(row["canonical_name"])
        return _DEFAULT_ALIASES.get(low, cleaned)

    def _touch_entity(self, scope: str, canonical_name: str, ts: float) -> None:
        if not canonical_name:
            return
        self._conn.execute(
            """
            INSERT INTO graph_entities (scope, name, entity_type, mention_count, first_seen, last_seen)
            VALUES (?, ?, 'entity', 1, ?, ?)
            ON CONFLICT(scope, name) DO UPDATE SET
                mention_count = mention_count + 1,
                last_seen = excluded.last_seen
            """,
            (scope, canonical_name, ts, ts),
        )

    # ── Edge Ingestion ──────────────────────────────────────────────────────

    def add_triple(
        self,
        scope: str,
        subject: str,
        predicate: str,
        obj: str,
        *,
        memory_id: str | None = None,
        edge_type: str | None = None,
        event_time: float | None = None,
        event_end_time: float | None = None,
        edge_id: str | None = None,
        valid_from: float | None = None,
    ) -> dict[str, Any]:
        """Insert a 4-timestamp bi-temporal edge with automatic entity canonicalization."""
        now = valid_from if valid_from is not None else time.time()
        ev_ts = event_time if event_time is not None else now
        subj_n = self.resolve_entity(scope, subject)
        pred_n = predicate.strip().lower()
        obj_n = self.resolve_entity(scope, obj)
        etype = edge_type or _infer_edge_type(pred_n)

        with self._lock:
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

            with self._conn:
                if etype != "causal":
                    self._conn.execute(
                        """
                        UPDATE graph_edges
                        SET valid_to = ?,
                            event_end_time = COALESCE(event_end_time, ?)
                        WHERE scope = ? AND lower(subject) = lower(?) AND predicate = ?
                          AND valid_to IS NULL
                        """,
                        (now, ev_ts, scope, subj_n, pred_n),
                    )
                eid = edge_id or f"edge_{uuid.uuid4().hex[:10]}"
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO graph_edges (
                        id, scope, subject, predicate, object, edge_type,
                        memory_id, event_time, event_end_time, valid_from, valid_to
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (eid, scope, subj_n, pred_n, obj_n, etype, memory_id, ev_ts, event_end_time, now),
                )
                self._touch_entity(scope, subj_n, now)
                self._touch_entity(scope, obj_n, now)
            return {
                "id": eid,
                "status": "created",
                "subject": subj_n,
                "predicate": pred_n,
                "object": obj_n,
                "edge_type": etype,
                "event_time": ev_ts,
                "event_end_time": event_end_time,
            }

    def add_triples(
        self,
        scope: str,
        triples: list[tuple[str, str, str]],
        *,
        memory_id: str | None = None,
        event_time: float | None = None,
        event_end_time: float | None = None,
    ) -> int:
        deduped = list(dict.fromkeys(triples))
        for s, p, o in deduped:
            self.add_triple(
                scope, s, p, o, memory_id=memory_id, event_time=event_time, event_end_time=event_end_time
            )
        return len(deduped)

    def ingest_text(
        self,
        scope: str,
        text: str,
        memory_id: str | None = None,
        use_llm: bool = True,
        extra_triples: list[tuple[str, str, str]] | None = None,
        event_time: float | None = None,
    ) -> int:
        ev_start, ev_end = extract_event_interval(text, default_ts=event_time)
        quads = extract_typed_triples_rule(text)
        triples: list[tuple[str, str, str, str]] = list(quads)

        if extra_triples:
            for s, p, o in extra_triples:
                triples.append((s, p, o, _infer_edge_type(p)))
        elif use_llm:
            for s, p, o in extract_triples_llm(text):
                triples.append((s, p, o, _infer_edge_type(p)))

        seen: set[tuple[str, str, str]] = set()
        count = 0
        for s, p, o, etype in triples:
            cs = self.resolve_entity(scope, s)
            co = self.resolve_entity(scope, o)
            if cs.lower() == co.lower():
                continue
            key = (cs.lower(), p.lower(), co.lower())
            if key in seen:
                continue
            seen.add(key)
            self.add_triple(
                scope,
                cs,
                p,
                co,
                memory_id=memory_id,
                edge_type=etype,
                event_time=ev_start,
                event_end_time=ev_end,
            )
            count += 1
        return count

    def delete_by_memory_id(self, memory_id: str) -> int:
        with self._lock:
            with self._conn:
                cur = self._conn.execute("DELETE FROM graph_edges WHERE memory_id = ?", (memory_id,))
                return cur.rowcount

    # ── Bi-Temporal & Graph Reasoning Queries ───────────────────────────────

    def query_as_of(
        self,
        *,
        scope: str,
        entity: str | None = None,
        as_of: float | None = None,
        event_as_of: float | None = None,
        edge_type: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """4-timestamp bi-temporal query over transaction time (`as_of`) and valid event interval (`event_as_of`)."""
        ts = as_of if as_of is not None else time.time()
        clauses = ["scope = ?", "valid_from <= ?", "(valid_to IS NULL OR valid_to > ?)"]
        params: list[Any] = [scope, ts, ts]

        if event_as_of is not None:
            clauses.append("event_time <= ? AND (event_end_time IS NULL OR event_end_time > ?)")
            params.extend([event_as_of, event_as_of])
        if edge_type:
            clauses.append("edge_type = ?")
            params.append(edge_type)
        if entity:
            resolved = self.resolve_entity(scope, entity)
            pat = f"%{resolved}%"
            clauses.append("(lower(subject) LIKE lower(?) OR lower(object) LIKE lower(?))")
            params.extend([pat, pat])

        sql = f"""
            SELECT id, scope, subject, predicate, object, edge_type, memory_id,
                   event_time, event_end_time, valid_from, valid_to
            FROM graph_edges
            WHERE {' AND '.join(clauses)}
            ORDER BY event_time DESC, valid_from DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def find_path(
        self,
        scope: str,
        source: str,
        target: str,
        *,
        max_hops: int = 4,
        include_global: bool = True,
    ) -> list[dict[str, Any]]:
        """BFS shortest path connecting `source` and `target` across active graph edges."""
        src = self.resolve_entity(scope, source).lower()
        dst = self.resolve_entity(scope, target).lower()
        if not src or not dst or src == dst:
            return []

        scope_clause = "scope IN (?, 'global')" if (include_global and scope != "global") else "scope = ?"
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT id, subject, predicate, object, edge_type, memory_id, event_time
                FROM graph_edges
                WHERE {scope_clause} AND valid_to IS NULL
                """,
                (scope,),
            ).fetchall()

        adj: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for r in rows:
            edge = dict(r)
            s_low = edge["subject"].lower()
            o_low = edge["object"].lower()
            adj.setdefault(s_low, []).append((o_low, {**edge, "direction": "forward"}))
            adj.setdefault(o_low, []).append((s_low, {**edge, "direction": "reverse"}))

        # Allow substring/canonical node matching for start & goal
        start_nodes = [n for n in adj if src == n or src in n]
        goal_nodes = {n for n in adj if dst == n or dst in n}
        if not start_nodes or not goal_nodes:
            return []

        queue: deque[tuple[str, list[dict[str, Any]]]] = deque((sn, []) for sn in start_nodes)
        visited = set(start_nodes)

        while queue:
            curr, path = queue.popleft()
            if curr in goal_nodes and path:
                return path
            if len(path) >= max_hops:
                continue
            for nxt, edge_info in adj.get(curr, []):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, [*path, edge_info]))
        return []

    def trace_causes(
        self,
        scope: str,
        entity: str,
        *,
        max_depth: int = 4,
        include_global: bool = True,
    ) -> dict[str, Any]:
        """Multi-hop causal lineage (`WHY`): traces root causes and downstream fixes/effects."""
        canonical = self.resolve_entity(scope, entity)
        target_low = canonical.lower()
        scope_clause = "scope IN (?, 'global')" if (include_global and scope != "global") else "scope = ?"

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT id, subject, predicate, object, edge_type, memory_id, event_time
                FROM graph_edges
                WHERE {scope_clause} AND valid_to IS NULL AND edge_type = 'causal'
                ORDER BY event_time DESC
                """,
                (scope,),
            ).fetchall()

        edges = [dict(r) for r in rows]
        chain: list[dict[str, Any]] = []
        frontier = {target_low}
        seen_edge_ids: set[str] = set()

        for depth in range(1, max(1, max_depth) + 1):
            next_frontier: set[str] = set()
            for e in edges:
                if e["id"] in seen_edge_ids:
                    continue
                s_low = e["subject"].lower()
                o_low = e["object"].lower()
                if any(f in s_low or s_low in f for f in frontier):
                    seen_edge_ids.add(e["id"])
                    chain.append({**e, "depth": depth, "role": "root_cause_or_fix"})
                    next_frontier.add(o_low)
                elif any(f in o_low or o_low in f for f in frontier):
                    seen_edge_ids.add(e["id"])
                    chain.append({**e, "depth": depth, "role": "consequence"})
                    next_frontier.add(s_low)
            if not next_frontier:
                break
            frontier = next_frontier

        return {
            "entity": canonical,
            "causal_steps": len(chain),
            "lineage": chain,
        }

    def entity_timeline(self, scope: str, entity: str, *, limit: int = 50) -> list[dict[str, Any]]:
        """Chronological bi-temporal timeline of an entity's relationships (both active and superseded)."""
        canonical = self.resolve_entity(scope, entity)
        pat = f"%{canonical}%"
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, scope, subject, predicate, object, edge_type, memory_id,
                       event_time, event_end_time, valid_from, valid_to
                FROM graph_edges
                WHERE scope = ? AND (lower(subject) LIKE lower(?) OR lower(object) LIKE lower(?))
                ORDER BY event_time ASC, valid_from ASC
                LIMIT ?
                """,
                (scope, pat, pat, limit),
            ).fetchall()

        timeline: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["status"] = "active" if d["valid_to"] is None else "superseded"
            d["event_time_iso"] = _fmt_iso(d["event_time"])
            d["event_end_iso"] = _fmt_iso(d["event_end_time"])
            d["recorded_at_iso"] = _fmt_iso(d["valid_from"])
            d["retired_at_iso"] = _fmt_iso(d["valid_to"])
            timeline.append(d)
        return timeline

    def query_related_memory_ids(
        self,
        entities: list[str],
        *,
        scope: str,
        include_global: bool = True,
        hops: int = 2,
        limit: int = 20,
    ) -> list[tuple[str, float]]:
        """Traverse 1-hop and 2-hop active edges (with alias canonicalization) to find related memory IDs."""
        if not entities:
            return []

        scope_clause = "scope IN (?, 'global')" if (include_global and scope != "global") else "scope = ?"
        frontier = {self.resolve_entity(scope, e).lower() for e in entities if len(e.strip()) >= 2}
        visited = set(frontier)
        mem_scores: dict[str, float] = {}

        with self._lock:
            for hop in range(1, max(1, hops) + 1):
                if not frontier:
                    break
                next_frontier: set[str] = set()
                weight = 1.0 / hop
                for ent in list(frontier)[:12]:
                    pat = f"%{ent}%"
                    rows = self._conn.execute(
                        f"""
                        SELECT subject, object, memory_id, edge_type FROM graph_edges
                        WHERE {scope_clause} AND valid_to IS NULL
                          AND (lower(subject) LIKE ? OR lower(object) LIKE ?)
                        LIMIT 30
                        """,
                        (scope, pat, pat),
                    ).fetchall()
                    for r in rows:
                        if r["memory_id"]:
                            boost = 1.15 if r["edge_type"] == "causal" else 1.0
                            mem_scores[r["memory_id"]] = max(mem_scores.get(r["memory_id"], 0.0), weight * boost)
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
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM graph_edges {where} ORDER BY event_time DESC, valid_from DESC LIMIT ?",
                [*params, limit],
            ).fetchall()
            return [dict(r) for r in rows]
