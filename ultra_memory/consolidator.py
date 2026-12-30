"""Memory consolidation, sanitization, optional LLM extraction, and embeddings.

Uses Python stdlib urllib for optional Ollama / OpenAI-compatible endpoints,
with graceful rule-based fallback when no LLM is configured.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from typing import Any


# ── Sanitization & Feedback-Loop Protection ─────────────────────────────────

_SENSITIVE_PATTERNS = [
    # Private key blocks
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Key=Value credentials
    (re.compile(r"(?i)(password|passwd|pwd)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    # Well-known token prefixes: OpenAI/MiniMax/Anthropic (sk-*), GitHub (ghp_/gho_/github_pat_),
    # npm (npm_), Google (AIza), AWS (AKIA), Slack (xoxb-/xoxp-)
    (
        re.compile(
            r"\b("
            r"sk-[A-Za-z0-9_\-]{20,}"
            r"|npm_[A-Za-z0-9]{20,}"
            r"|gh[pou]_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{20,}"
            r"|AIza[A-Za-z0-9_\-]{30,}"
            r"|AKIA[0-9A-Z]{16}"
            r"|xox[baprs]-[A-Za-z0-9\-]{10,}"
            r")\b"
        ),
        "[REDACTED_TOKEN]",
    ),
]

_INJECTION_PATTERNS = [
    re.compile(r"\[ultra-memory\][^\n]*"),
    re.compile(r"\[RECALL\][^\n]*"),
    re.compile(r"MEMORY_READY[^\n]*"),
]


def sanitize_text(text: str) -> str:
    """Redact credentials and strip self-referential memory markers."""
    if not text:
        return ""
    cleaned = text
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("", cleaned)
    for pat, repl in _SENSITIVE_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


# ── Importance & Tier Scoring (Rule Baseline) ───────────────────────────────

_KIND_BASE_IMPORTANCE = {
    "decision": 0.90,
    "lesson": 0.85,
    "preference": 0.85,
    "fact": 0.70,
    "episode": 0.65,
    "entity": 0.55,
    "op": 0.30,
}

_IMPORTANCE_BOOST_WORDS = [
    ("critical", 0.15), ("重要", 0.15), ("必须", 0.15), ("严禁", 0.15),
    ("never", 0.12), ("always", 0.12), ("architecture", 0.12), ("架构", 0.12),
    ("root cause", 0.12), ("根因", 0.12), ("bug", 0.08), ("fix", 0.08),
]


def score_importance(kind: str, title: str, content: str) -> float:
    base = _KIND_BASE_IMPORTANCE.get(kind, 0.5)
    combined = f"{title} {content}".lower()
    boost = 0.0
    for kw, delta in _IMPORTANCE_BOOST_WORDS:
        if kw in combined:
            boost = max(boost, delta)
    return min(1.0, base + boost)


def infer_tier(kind: str, importance: float) -> str:
    if kind in ("decision", "preference", "lesson") or importance >= 0.8:
        return "core"
    if kind in ("fact", "episode", "entity") or importance >= 0.45:
        return "working"
    return "peripheral"


# ── Optional OpenAI-Compatible / Ollama HTTP Helpers ────────────────────────

def _hash_ngram_embedding(text: str, dim: int = 128) -> list[float]:
    """Zero-dependency local dense vector via signed character 2/3-gram hashing (L2-normalized).

    Provides fast, deterministic CJK+English approximate semantic similarity even when
    no external embedding API or ONNX model is configured.
    """
    vec = [0.0] * dim
    norm_text = re.sub(r"\s+", " ", text.lower().strip())
    if not norm_text:
        return vec

    grams: list[str] = []
    grams.extend(re.findall(r"[a-z0-9_.\-]{2,}", norm_text))
    compact = re.sub(r"\s+", "", norm_text)
    for n in (2, 3):
        for i in range(max(0, len(compact) - n + 1)):
            grams.append(compact[i : i + n])

    for g in grams:
        digest = hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [v / norm for v in vec]
    return vec


_FASTEMBED_MODEL: Any = None
_FASTEMBED_TRIED: bool = False


def _get_fastembed_embedding(text: str) -> list[float] | None:
    """Optional local ONNX neural embedding via fastembed (no PyTorch required)."""
    global _FASTEMBED_MODEL, _FASTEMBED_TRIED
    if not _FASTEMBED_TRIED:
        _FASTEMBED_TRIED = True
        try:
            from fastembed import TextEmbedding  # type: ignore

            model_name = os.environ.get(
                "ULTRA_MEMORY_LOCAL_EMBED_MODEL",
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            )
            _FASTEMBED_MODEL = TextEmbedding(model_name=model_name)
        except Exception:
            _FASTEMBED_MODEL = None

    if _FASTEMBED_MODEL is None:
        return None
    try:
        vec = next(_FASTEMBED_MODEL.embed([text[:2000]]))
        return [float(x) for x in vec]
    except Exception:
        return None


def get_embedding_backend_name() -> str:
    """Identify the active embedding backend for diagnostics/reindex."""
    if os.environ.get("ULTRA_MEMORY_EMBED_URL", "").strip() and os.environ.get("ULTRA_MEMORY_EMBED_MODEL", "").strip():
        return f"http:{os.environ['ULTRA_MEMORY_EMBED_MODEL'].strip()}"
    if _get_fastembed_embedding("probe") is not None:
        return "fastembed-onnx"
    return "hash-ngram-128"


def get_embeddings_batch(texts: list[str]) -> list[list[float] | None]:
    """Batch embedding computation: HTTP API (chunks of 64) -> fastembed batch -> hash vector."""
    if not texts:
        return []

    embed_url = os.environ.get("ULTRA_MEMORY_EMBED_URL", "").strip()
    embed_model = os.environ.get("ULTRA_MEMORY_EMBED_MODEL", "").strip()
    if embed_url and embed_model:
        api_key = os.environ.get("ULTRA_MEMORY_API_KEY", os.environ.get("OPENAI_API_KEY", ""))
        url = embed_url.rstrip("/")
        if not url.endswith("/embeddings"):
            url = f"{url}/embeddings"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        out: list[list[float] | None] = []
        ok = True
        for start in range(0, len(texts), 64):
            chunk = [t[:4000] or " " for t in texts[start : start + 64]]
            payload = json.dumps({"model": embed_model, "input": chunk}).encode("utf-8")
            try:
                req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                    if len(items) == len(chunk):
                        out.extend([float(x) for x in it["embedding"]] for it in items)
                    else:
                        ok = False
                        break
            except Exception:
                ok = False
                break
        if ok and len(out) == len(texts):
            return out

    # Probe / batch via local fastembed ONNX if available
    if _get_fastembed_embedding("probe") is not None and _FASTEMBED_MODEL is not None:
        try:
            vecs = list(_FASTEMBED_MODEL.embed([t[:2000] or " " for t in texts]))
            if len(vecs) == len(texts):
                return [[float(x) for x in v] for v in vecs]
        except Exception:
            pass

    return [_hash_ngram_embedding(t) for t in texts]


def get_embedding(text: str) -> list[float] | None:
    """Compute embedding: HTTP API -> local ONNX (fastembed) -> zero-dep hash vector."""
    embed_url = os.environ.get("ULTRA_MEMORY_EMBED_URL", "").strip()
    embed_model = os.environ.get("ULTRA_MEMORY_EMBED_MODEL", "").strip()
    if embed_url and embed_model:
        api_key = os.environ.get("ULTRA_MEMORY_API_KEY", os.environ.get("OPENAI_API_KEY", ""))
        url = embed_url.rstrip("/")
        if not url.endswith("/embeddings"):
            url = f"{url}/embeddings"

        payload = json.dumps({"model": embed_model, "input": text[:4000]}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                items = data.get("data", [])
                if items and isinstance(items[0].get("embedding"), list):
                    return [float(x) for x in items[0]["embedding"]]
        except Exception:
            pass

    local_vec = _get_fastembed_embedding(text)
    if local_vec is not None:
        return local_vec

    return _hash_ngram_embedding(text)


def _llm_chat_json(prompt: str, *, temperature: float = 0.0, timeout: int = 15) -> str | None:
    """Shared OpenAI-compatible chat completion helper."""
    llm_url = os.environ.get("ULTRA_MEMORY_LLM_URL", "").strip()
    llm_model = os.environ.get("ULTRA_MEMORY_LLM_MODEL", "").strip()
    if not llm_url or not llm_model:
        return None

    api_key = os.environ.get("ULTRA_MEMORY_API_KEY", os.environ.get("OPENAI_API_KEY", ""))
    url = llm_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    payload = json.dumps(
        {
            "model": llm_model,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return str(data["choices"][0]["message"]["content"])
    except Exception:
        return None


def analyze_memory_llm(
    new_text: str,
    candidates: list[tuple[str, str]],
) -> tuple[list[str], list[tuple[str, str, str]]]:
    """Single combined LLM call to both arbitrate conflicts AND extract graph triples.

    Cuts write-path LLM round-trips in half (from 2 sequential calls to 1).
    Returns (conflicting_ids, triples).
    """
    if not os.environ.get("ULTRA_MEMORY_LLM_URL", "").strip() or not os.environ.get("ULTRA_MEMORY_LLM_MODEL", "").strip():
        return [], []

    cand_block = "\n".join(f"- {cid}: {ctext[:200]}" for cid, ctext in candidates[:5]) or "(none)"
    prompt = (
        "Analyze the NEW engineering memory below and return ONLY a JSON object with two keys:\n"
        '1. "conflicts": array of EXISTING memory IDs directly contradicted or replaced by NEW ([] if none).\n'
        '2. "triples": array of [subject, predicate, object] knowledge graph triples from NEW (at most 5, [] if none).\n\n'
        f"NEW:\n{new_text[:800]}\n\nEXISTING:\n{cand_block}\n\nJSON object:"
    )
    msg = _llm_chat_json(prompt, temperature=0.0, timeout=15)
    if not msg:
        return [], []

    try:
        match = re.search(r"\{.*\}", msg, re.DOTALL)
        if not match:
            return [], []
        parsed = json.loads(match.group(0))
        valid_ids = {cid for cid, _ in candidates}
        raw_conflicts = parsed.get("conflicts") or []
        conflicts = [i for i in raw_conflicts if isinstance(i, str) and i in valid_ids]

        triples: list[tuple[str, str, str]] = []
        for item in parsed.get("triples") or []:
            if isinstance(item, list) and len(item) == 3:
                s, p, o = str(item[0]).strip(), str(item[1]).strip().lower(), str(item[2]).strip()
                if s and p and o and s.lower() != o.lower():
                    triples.append((s, p, o))
        return conflicts, triples[:5]
    except Exception:
        return [], []


def detect_semantic_conflict_llm(new_text: str, candidates: list[tuple[str, str]]) -> list[str]:
    """Detect implicit semantic conflicts via LLM (kept for backward compatibility)."""
    if not candidates:
        return []
    conflicts, _ = analyze_memory_llm(new_text, candidates)
    return conflicts


def extract_memories_from_text(raw_text: str) -> list[dict[str, Any]]:
    """Extract structured high-signal memories from raw transcript/summary.

    Uses configured LLM (ULTRA_MEMORY_LLM_URL + ULTRA_MEMORY_LLM_MODEL) when available,
    otherwise falls back to heuristic extraction.
    """
    cleaned = sanitize_text(raw_text)
    if len(cleaned) < 20:
        return []

    prompt = (
        "Extract only durable, high-signal engineering memories from the text below.\n"
        "Return a JSON array of objects with fields: kind (one of: decision, lesson, preference, fact, episode), "
        "title (<=80 chars), content (concise), tags (array of short strings).\n"
        "Skip trivial file reads or ephemeral chatter. Return [] if nothing durable.\n\n"
        f"TEXT:\n{cleaned[:6000]}"
    )
    msg = _llm_chat_json(prompt, temperature=0.1, timeout=15)
    if msg:
        try:
            match = re.search(r"\[.*\]", msg, re.DOTALL)
            if match:
                items = json.loads(match.group(0))
                if isinstance(items, list):
                    valid = [i for i in items if isinstance(i, dict) and i.get("content")]
                    if valid:
                        return valid
        except Exception:
            pass

    return _extract_via_rules(cleaned)


def _extract_via_rules(text: str) -> list[dict[str, Any]]:
    """Heuristic fallback: pick lines indicating decisions, lessons, or preferences."""
    results: list[dict[str, Any]] = []
    patterns = [
        ("decision", re.compile(r"(?i)(决定|采用|选用|架构|decided to|chose|architecture|ADR)[:：]?\s*(.+)")),
        ("lesson", re.compile(r"(?i)(根因|踩坑|教训|修复了|root cause|lesson|pitfall|fixed by)[:：]?\s*(.+)")),
        ("preference", re.compile(r"(?i)(偏好|习惯|以后都|不要用|prefer|always use|never use)[:：]?\s*(.+)")),
    ]
    for line in text.splitlines():
        s = line.strip(" -*•\t")
        if len(s) < 10:
            continue
        for kind, pat in patterns:
            if pat.search(s):
                results.append(
                    {
                        "kind": kind,
                        "title": s[:80],
                        "content": s[:500],
                        "tags": [kind, "auto-extracted"],
                    }
                )
                break
        if len(results) >= 5:
            break
    return results
