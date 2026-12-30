#!/usr/bin/env python3
"""Standard LoCoMo & LongMemEval Retrieval Benchmark Evaluator for ultra-memory.

Supports:
  1. Official LoCoMo dataset (`--format locomo --dataset /tmp/locomo10.json`)
     - Indexes each of the 10 multi-session conversations once (fast!)
     - Evaluates fair, zero-leakage Evidence Recall@5 / @10 / @20 & MRR against
       official `dia_id` ground-truth evidence across all 1,540 Category 1-4 QAs
  2. Official LongMemEval dataset (`--format longmemeval --dataset longmemeval_s.json`)
  3. Built-in representative multi-session evaluation fixture (default when --dataset omitted)

Reports standardized leaderboard metrics:
  - Recall@5, Recall@10, MRR
  - Token Savings % vs. stuffing full conversation history
  - P50 / P95 Recall Latency (ms)
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from ultra_memory.drift import estimate_tokens
from ultra_memory.engine import MemoryEngine


_LOCOMO_CATEGORY_NAMES = {
    1: "multi-hop",
    2: "temporal",
    3: "open-domain",
    4: "single-hop",
    5: "adversarial",
}


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(len(s) * pct / 100.0))
    return s[idx]


def _builtin_fixture() -> list[dict[str, Any]]:
    """Multi-session fixture matching LongMemEval / LoCoMo categories."""
    return [
        {
            "question_id": "builtin_1",
            "question_type": "single-hop",
            "question": "Which message broker handles billing events?",
            "answer": "NATS JetStream",
            "sessions": [
                ["2026-01-10: BillingService uses NATS JetStream for durable invoice event delivery."],
                ["2026-01-12: Frontend dashboard uses Tailwind CSS v4 with dark mode enabled."],
            ],
        },
        {
            "question_id": "builtin_2",
            "question_type": "knowledge-update",
            "question": "What is the current primary database for analytics?",
            "answer": "ClickHouse",
            "sessions": [
                ["Analytics Database: Primary analytics store is BigQuery for quarterly reports."],
                ["Analytics Database: Migrated primary analytics store to ClickHouse for sub-second queries."],
            ],
        },
        {
            "question_id": "builtin_3",
            "question_type": "multi-hop",
            "question": "Which cloud provider backs CheckoutService via PaymentProxy?",
            "answer": "StripeV3",
            "sessions": [
                ["CheckoutService calls PaymentProxy for all international transactions."],
                ["PaymentProxy uses StripeV3 for card settlement and webhook reconciliation."],
            ],
        },
        {
            "question_id": "builtin_4",
            "question_type": "causal-why",
            "question": "Why did the order API return 502 errors in March?",
            "answer": "proxy_read_timeout",
            "sessions": [
                ["2026-03-15: OrderAPI 502 outage caused by Nginx proxy_read_timeout 60s limit; raised to 180s."],
                ["2026-03-18: Added Prometheus alerts for p99 latency above 500ms."],
            ],
        },
        {
            "question_id": "builtin_5",
            "question_type": "preference",
            "question": "Which Node package manager does the team mandate?",
            "answer": "pnpm",
            "sessions": [
                ["Team preference: always use pnpm for workspace dependency installation, never npm."],
                ["CI pipeline runs on GitHub Actions ubuntu-latest runners."],
            ],
        },
        {
            "question_id": "builtin_6",
            "question_type": "cjk-long-query",
            "question": "之前怎么解决数据库连接池超时的问题",
            "answer": "pool_size=20",
            "sessions": [
                ["数据库连接池超时根因是最大连接数过小，调整 pool_size=20 后彻底恢复。"],
                ["静态资源全部托管在 Cloudflare R2 对象存储。"],
            ],
        },
    ]


def evaluate_locomo(
    path: Path,
    *,
    limit: int | None = None,
    include_adversarial: bool = False,
    top_k: int = 20,
) -> dict[str, Any]:
    """Run fair Evidence Recall@5/@10/@20 & MRR evaluation on official Snap Research LoCoMo."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    total_qa = 0
    hits_at_5 = 0
    hits_at_10 = 0
    hits_at_20 = 0
    rr_sum = 0.0
    latencies_ms: list[float] = []
    total_conv_tokens = 0
    total_retrieved_tokens_5 = 0
    total_retrieved_tokens_10 = 0
    by_cat: dict[str, dict[str, int]] = {}
    total_indexed_turns = 0
    index_start = time.perf_counter()

    with tempfile.TemporaryDirectory() as tmp:
        for s_idx, sample in enumerate(raw):
            db_path = Path(tmp) / f"locomo_{s_idx}.db"
            engine = MemoryEngine(db_path=db_path, default_agent="locomo-eval")
            scope = f"project:locomo_{s_idx}"

            conv = sample.get("conversation", {})
            conv_tokens = 0

            # Sort session_1, session_2, ... numerically
            sess_keys = sorted(
                (k for k in conv if k.startswith("session_") and not k.endswith("_date_time") and isinstance(conv[k], list)),
                key=lambda x: int(x.split("_")[1]),
            )
            for sk in sess_keys:
                dt_str = str(conv.get(f"{sk}_date_time", "")).strip()
                prev_rid: str | None = None
                for t_idx, turn in enumerate(conv[sk]):
                    if not isinstance(turn, dict):
                        continue
                    text = str(turn.get("text", "")).strip()
                    speaker = str(turn.get("speaker", "User")).strip()
                    dia_id = str(turn.get("dia_id", "")).strip()
                    if not text:
                        continue
                    full_turn = f"[{dt_str}] {speaker}: {text}" if dt_str else f"{speaker}: {text}"
                    conv_tokens += estimate_tokens(full_turn)
                    cur_rid = f"mem_{s_idx}_{sk}_{t_idx}"
                    next_rid = f"mem_{s_idx}_{sk}_{t_idx + 1}" if (t_idx + 1) < len(conv[sk]) else None
                    # Store dia_id only in metadata (never in searchable text) for zero-leakage evaluation
                    engine.store.insert(
                        record_id=cur_rid,
                        scope=scope,
                        kind="episode",
                        tier="working",
                        title=f"{speaker} ({dt_str})" if dt_str else speaker,
                        content=full_turn,
                        tags=[speaker],
                        metadata={
                            "dia_id": dia_id,
                            "session": sk,
                            "prev_id": prev_rid,
                            "next_id": next_rid,
                        },
                        importance=0.7,
                        source_agent="locomo-eval",
                        embedding=None,
                    )
                    prev_rid = cur_rid
                    total_indexed_turns += 1

            # Build embeddings in batch for vector + FTS5 hybrid recall
            engine.reindex(scope=scope)

            for qa in sample.get("qa", []):
                cat = int(qa.get("category", 0))
                if cat == 5 and not include_adversarial:
                    continue
                question = str(qa.get("question", "")).strip()
                raw_ev = qa.get("evidence") or []
                ev_ids: set[str] = set()
                for item in raw_ev:
                    for part in str(item).split(";"):
                        p = part.strip()
                        if p:
                            ev_ids.add(p)
                if not question or not ev_ids:
                    continue

                t0 = time.perf_counter()
                results = engine.recall(question, scope=scope, top_k=top_k)
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                total_conv_tokens += max(1, conv_tokens)
                total_retrieved_tokens_5 += estimate_tokens("\n".join(r.content for r in results[:5]))
                total_retrieved_tokens_10 += estimate_tokens("\n".join(r.content for r in results[:10]))

                rank = next(
                    (i + 1 for i, r in enumerate(results) if r.metadata.get("dia_id") in ev_ids),
                    None,
                )

                cat_name = _LOCOMO_CATEGORY_NAMES.get(cat, f"cat_{cat}")
                bucket = by_cat.setdefault(cat_name, {"total": 0, "hit5": 0, "hit10": 0, "hit20": 0})
                bucket["total"] += 1
                total_qa += 1

                if rank is not None:
                    if rank <= 5:
                        hits_at_5 += 1
                        bucket["hit5"] += 1
                    if rank <= 10:
                        hits_at_10 += 1
                        bucket["hit10"] += 1
                    if rank <= 20:
                        hits_at_20 += 1
                        bucket["hit20"] += 1
                    rr_sum += 1.0 / rank

                if limit and total_qa >= limit:
                    break

            engine.close()
            if limit and total_qa >= limit:
                break

    elapsed_s = time.perf_counter() - index_start
    n = max(1, total_qa)
    return {
        "dataset": "LoCoMo (official locomo10.json)",
        "conversations": len(raw),
        "indexed_turns": total_indexed_turns,
        "evaluated_qa": total_qa,
        "evidence_recall_at_5": round(hits_at_5 / n, 4),
        "evidence_recall_at_10": round(hits_at_10 / n, 4),
        "evidence_recall_at_20": round(hits_at_20 / n, 4),
        "mrr": round(rr_sum / n, 4),
        "token_savings_at_5_pct": round((1.0 - total_retrieved_tokens_5 / max(1, total_conv_tokens)) * 100.0, 2),
        "token_savings_at_10_pct": round((1.0 - total_retrieved_tokens_10 / max(1, total_conv_tokens)) * 100.0, 2),
        "recall_p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "recall_p95_ms": round(_percentile(latencies_ms, 95), 2) if latencies_ms else 0.0,
        "total_runtime_s": round(elapsed_s, 2),
        "by_category": {
            k: {
                "count": v["total"],
                "recall@5": round(v["hit5"] / max(1, v["total"]), 4),
                "recall@10": round(v["hit10"] / max(1, v["total"]), 4),
                "recall@20": round(v["hit20"] / max(1, v["total"]), 4),
            }
            for k, v in sorted(by_cat.items())
        },
    }


def _load_longmemeval(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """Parse official LongMemEval JSON format (`longmemeval_s.json`) into normalized cases."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases: list[dict[str, Any]] = []
    for item in raw:
        sessions: list[list[str]] = []
        for sess in item.get("haystack_sessions", []):
            turns = [
                f"{m.get('role', 'user')}: {m.get('content', '')}"
                for m in sess
                if isinstance(m, dict) and m.get("content")
            ]
            if turns:
                sessions.append(turns)
        cases.append(
            {
                "question_id": str(item.get("question_id", len(cases))),
                "question_type": str(item.get("question_type", "unknown")),
                "question": str(item.get("question", "")),
                "answer": str(item.get("answer", "")),
                "sessions": sessions,
            }
        )
        if limit and len(cases) >= limit:
            return cases
    return cases


def evaluate_cases(cases: list[dict[str, Any]], *, top_k: int = 10) -> dict[str, Any]:
    hits_at_5 = 0
    hits_at_10 = 0
    rr_sum = 0.0
    latencies_ms: list[float] = []
    total_raw_tokens = 0
    total_retrieved_tokens = 0
    by_type: dict[str, dict[str, int]] = {}

    with tempfile.TemporaryDirectory() as tmp:
        for idx, case in enumerate(cases):
            db_path = Path(tmp) / f"case_{idx}.db"
            engine = MemoryEngine(db_path=db_path, default_agent="eval")
            scope = f"project:eval_{idx}"

            raw_tokens = 0
            for sess in case["sessions"]:
                for turn in sess:
                    raw_tokens += estimate_tokens(turn)
                    if ":" in turn[:40]:
                        t_head, _, t_body = turn.partition(":")
                        engine.remember(t_body.strip() or turn, title=t_head.strip(), scope=scope, dedup_threshold=0.95)
                    else:
                        engine.remember(turn, scope=scope, dedup_threshold=0.95)

            t0 = time.perf_counter()
            results = engine.recall(case["question"], scope=scope, top_k=top_k)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            retrieved_text = "\n".join(f"{r.title} {r.content}" for r in results[:5])
            total_raw_tokens += max(1, raw_tokens)
            total_retrieved_tokens += estimate_tokens(retrieved_text)

            ans_lower = case["answer"].lower().strip()
            rank = next(
                (i + 1 for i, r in enumerate(results) if ans_lower in f"{r.title} {r.content}".lower()),
                None,
            )

            qtype = case.get("question_type", "general")
            bucket = by_type.setdefault(qtype, {"total": 0, "hit5": 0})
            bucket["total"] += 1

            if rank is not None:
                if rank <= 5:
                    hits_at_5 += 1
                    bucket["hit5"] += 1
                if rank <= 10:
                    hits_at_10 += 1
                rr_sum += 1.0 / rank

            engine.close()

    n = max(1, len(cases))
    token_savings = max(0.0, 1.0 - (total_retrieved_tokens / max(1, total_raw_tokens)))
    return {
        "cases": len(cases),
        "recall_at_5": round(hits_at_5 / n, 4),
        "recall_at_10": round(hits_at_10 / n, 4),
        "mrr": round(rr_sum / n, 4),
        "token_savings_pct": round(token_savings * 100.0, 1),
        "recall_p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "recall_p95_ms": round(_percentile(latencies_ms, 95), 2) if latencies_ms else 0.0,
        "by_type": {k: round(v["hit5"] / max(1, v["total"]), 4) for k, v in by_type.items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate ultra-memory on LoCoMo / LongMemEval format datasets")
    parser.add_argument("--format", choices=["builtin", "locomo", "longmemeval"], default="builtin")
    parser.add_argument("--dataset", help="Path to locomo10.json or longmemeval_s.json")
    parser.add_argument("--limit", type=int, help="Optional max number of QA cases to evaluate")
    args = parser.parse_args()

    if args.format == "locomo" and args.dataset:
        report = evaluate_locomo(Path(args.dataset), limit=args.limit)
    elif args.format == "longmemeval" and args.dataset:
        cases = _load_longmemeval(Path(args.dataset), limit=args.limit)
        report = evaluate_cases(cases)
    else:
        report = evaluate_cases(_builtin_fixture())

    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
