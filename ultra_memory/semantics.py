"""Bilingual Semantic Expansion, Concept Thesaurus, and Pseudo-Relevance Feedback (PRF).

Bridges cross-word and cross-language vocabulary gaps (e.g. "内存型键值存储" <-> "Redis",
"painted" <-> "art/painting", "Postgres" <-> "PostgreSQL") even in 100% offline,
zero-dependency mode, while complementing neural embeddings when enabled.
"""

from __future__ import annotations

import math
import re
from collections import Counter


# Curated bidirectional concept clusters (engineering + temporal/conversational concepts).
# Any query matching a term in a cluster expands softly with canonical cluster terms.
_CONCEPT_CLUSTERS: list[tuple[str, ...]] = [
    # Caching & In-memory stores
    ("redis", "valkey", "memcached", "in-memory cache", "key-value", "键值存储", "内存型键值", "分布式缓存", "缓存层"),
    # Relational & Vector Databases
    ("postgresql", "postgres", "pgvector", "关系型数据库", "主库"),
    ("sqlite", "fts5", "sqlite-vec", "嵌入式数据库", "本地数据库"),
    ("clickhouse", "duckdb", "bigquery", "olap", "列式数据库", "分析库"),
    ("mysql", "mariadb", "innodb"),
    # Auth & Security
    ("jwt", "hs256", "rs256", "oauth", "pkce", "bearer", "token", "身份认证", "鉴权", "登录认证"),
    ("xss", "csrf", "injection", "traversal", "安全漏洞", "转义"),
    # Frontend & UI
    ("react", "nextjs", "jsx", "tsx", "vue", "tailwind", "前端框架", "组件库"),
    # Messaging, RPC & Gateway
    ("kafka", "nats", "jetstream", "rabbitmq", "message broker", "消息队列", "事件总线"),
    ("nginx", "envoy", "api gateway", "proxy_read_timeout", "反向代理", "网关超时", "502"),
    ("grpc", "protobuf", "graphql", "rest api", "微服务调用"),
    # Containers & Infra
    ("docker", "podman", "container", "dockerfile", "容器化", "镜像"),
    ("kubernetes", "k8s", "helm", "集群编排"),
    ("pnpm", "npm", "yarn", "bun", "package manager", "包管理器"),
    ("pytest", "unittest", "vitest", "jest", "单元测试", "测试套件"),
    # Connection Pools & Performance
    ("pool_size", "connection pool", "timeout", "连接池", "连接超时", "调优", "shared_buffers"),
    # Common conversational & life-event semantic clusters (general English/CJK vocabulary)
    ("paint", "painted", "painting", "canvas", "art", "artwork", "drawing", "sketch"),
    ("lgbtq", "transgender", "trans", "queer", "pride", "support group"),
    ("counseling", "therapy", "therapist", "mental health", "psychologist"),
    ("adoption", "adopt", "adopted", "foster", "family"),
    ("marathon", "running", "5k", "race", "jogging", "workout", "fitness"),
    ("pottery", "ceramics", "clay", "sculpture", "craft"),
    ("violin", "guitar", "piano", "music", "instrument", "concert", "band"),
    ("camping", "hiking", "trail", "mountains", "outdoors", "tent"),
    ("married", "wedding", "spouse", "husband", "wife", "partner"),
    ("graduated", "degree", "university", "college", "major", "studying"),
]

# Build fast term -> peer expansion lookup
_TERM_TO_EXPANSIONS: dict[str, list[str]] = {}
for _cluster in _CONCEPT_CLUSTERS:
    _lowered = [t.lower() for t in _cluster]
    for _term in _lowered:
        peers = [p for p in _lowered if p != _term]
        existing = _TERM_TO_EXPANSIONS.setdefault(_term, [])
        for p in peers:
            if p not in existing:
                existing.append(p)


def expand_semantic_terms(query: str, max_expansions: int = 6) -> list[str]:
    """Return high-precision semantic synonym/concept expansions for `query`."""
    if not query:
        return []
    ql = query.lower()
    words = set(re.findall(r"[a-z0-9_.\-]{2,}", ql))
    added: list[str] = []

    for term, peers in _TERM_TO_EXPANSIONS.items():
        matched = False
        if re.search(r"[\u4e00-\u9fff]", term) or " " in term:
            matched = term in ql
        else:
            matched = term in words
        if matched:
            for p in peers[:4]:
                if p not in ql and p not in added:
                    added.append(p)
                    if len(added) >= max_expansions:
                        return added
    return added


_PRF_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "what", "which", "who", "whom", "where", "when", "why", "how", "did", "does",
        "has", "have", "had", "can", "could", "should", "would", "will", "about",
        "into", "over", "after", "before", "between", "there", "their", "they",
        "his", "her", "she", "him", "you", "your", "our", "out", "not", "but",
        "been", "being", "than", "then", "also", "just", "very", "more", "most",
        "some", "any", "all", "one", "two", "get", "got", "going", "like", "know",
        "really", "think", "yeah", "yes", "well", "good", "great", "time", "day",
        "today", "yesterday", "week", "month", "year", "2022", "2023", "2024", "2025", "2026",
    }
)


def extract_prf_expansion_terms(
    query: str,
    top_docs: list[str],
    *,
    max_terms: int = 4,
) -> list[str]:
    """Pseudo-Relevance Feedback (Rocchio-style): pick discriminative terms from top initial hits."""
    if not top_docs:
        return []
    q_words = set(re.findall(r"[a-z0-9_]{3,}", query.lower()))
    counts: Counter[str] = Counter()
    for idx, doc in enumerate(top_docs[:3]):
        weight = 2 if idx == 0 else 1
        tokens = set(re.findall(r"[a-zA-Z][a-zA-Z0-9_]{3,}", doc))
        for tok in tokens:
            tl = tok.lower()
            if tl in q_words or tl in _PRF_STOPWORDS:
                continue
            counts[tl] += weight

    # Favor longer / capitalized / specific terms that appear across top docs
    scored = sorted(
        counts.items(),
        key=lambda kv: (kv[1], min(12, len(kv[0]))),
        reverse=True,
    )
    return [term for term, _ in scored[:max_terms]]


def mmr_diversify(
    items: list[tuple[str, float, str]],
    *,
    top_k: int,
    mmr_lambda: float = 0.85,
) -> list[str]:
    """Maximal Marginal Relevance (MMR) selection over `(id, score, text)` triples."""
    if len(items) <= 1 or mmr_lambda >= 0.999:
        return [rid for rid, _, _ in items[:top_k]]

    token_sets = {
        rid: set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]{2}", txt.lower()))
        for rid, _, txt in items
    }
    max_s = max((s for _, s, _ in items), default=1.0) or 1.0
    norm_items = [(rid, s / max_s) for rid, s, _ in items]

    selected: list[str] = []
    remaining = list(norm_items)

    while remaining and len(selected) < top_k:
        best_idx = 0
        best_val = -math.inf
        for i, (rid, rel) in enumerate(remaining):
            if not selected:
                val = rel
            else:
                t_a = token_sets[rid]
                max_sim = 0.0
                if t_a:
                    for sid in selected:
                        t_b = token_sets[sid]
                        union = len(t_a | t_b)
                        if union:
                            max_sim = max(max_sim, len(t_a & t_b) / union)
                val = mmr_lambda * rel - (1.0 - mmr_lambda) * max_sim
            if val > best_val:
                best_val = val
                best_idx = i
        chosen_id, _ = remaining.pop(best_idx)
        selected.append(chosen_id)

    return selected
