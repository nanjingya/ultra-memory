#!/usr/bin/env python3
"""LoCoMo-style benchmark suite for ultra-memory v5.

Measures:
  1. Recall@5 & MRR under 500-memory distractor load
  2. Temporal Conflict Resolution accuracy (latest fact wins)
  3. 2-Hop Temporal Knowledge Graph recall
  4. Spaceless Chinese long-sentence recall
  5. Write & Recall P50 / P95 latency (ms)
"""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path

from ultra_memory.engine import MemoryEngine


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(len(s) * pct / 100.0))
    return s[idx]


def run_benchmark(num_distractors: int = 500) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "bench.db"
        engine = MemoryEngine(db_path=db_path, default_agent="bench")
        scope = "project:bench"

        write_latencies_ms: list[float] = []

        # 1. Seed distractors
        for i in range(num_distractors):
            t0 = time.perf_counter()
            engine.remember(
                f"Background module_{i} handles routine telemetry batch {i} with retry={i % 5}",
                title=f"Telemetry Module {i}",
                kind="fact",
                scope=scope,
                tags=[f"mod_{i}", "telemetry"],
            )
            write_latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        # 2. Seed gold evaluation cases
        gold_cases = [
            # Single-hop factual / technical
            ("RedisCluster", "Production cache uses RedisCluster with 3 shards and TLS enabled", "decision", "Production cache RedisCluster TLS"),
            ("OAuthPKCE", "Mobile login flow must use OAuthPKCE instead of implicit grant", "decision", "Mobile login OAuthPKCE"),
            ("RateLimit", "API gateway rate limit is 1200 req/min per tenant key", "fact", "API gateway rate limit per tenant"),
            ("AsyncPool", "数据库连接池超时根因是最大连接数过小，调整 pool_size=20 后解决", "lesson", "之前怎么解决数据库连接超时的问题"),
            ("CleanDF", "数据清洗函数 clean_df 对空值字符串列填充空串，数值列填充 0", "fact", "数据清洗空值怎么处理的"),
            ("DeployRule", "严禁在周五下午 4 点后发布生产环境核心支付服务", "preference", "周五下午能不能发布支付服务"),
        ]
        for tag, content, kind, _ in gold_cases:
            engine.remember(content, title=f"Gold {tag}", kind=kind, scope=scope, tags=[tag])

        # 3. Temporal conflict update cases (old -> new)
        engine.remember("Primary database is MySQL 8.0", title="Primary Database Choice", kind="decision", scope=scope)
        engine.remember("Primary database migrated to PostgreSQL 17 with pgvector", title="Primary Database Choice", kind="decision", scope=scope)

        # 4. 2-Hop Knowledge Graph chain: OrderService -> PaymentGateway -> StripeV3
        engine.remember("OrderService calls PaymentGateway for checkout", title="OrderService Architecture", kind="fact", scope=scope)
        engine.remember("PaymentGateway uses StripeV3 for card settlement", title="PaymentGateway Integration", kind="fact", scope=scope)

        # ── Evaluate Recall@5 & MRR ─────────────────────────────────────────
        recall_latencies_ms: list[float] = []
        hits_at_5 = 0
        rr_sum = 0.0

        for tag, _content, _kind, query in gold_cases:
            t0 = time.perf_counter()
            res = engine.recall(query, scope=scope, top_k=5)
            recall_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            rank = next((idx + 1 for idx, r in enumerate(res) if tag in r.tags or tag in r.title), None)
            if rank is not None:
                hits_at_5 += 1
                rr_sum += 1.0 / rank

        # Conflict check: must return PostgreSQL 17, NOT superseded MySQL 8.0
        t0 = time.perf_counter()
        conflict_res = engine.recall("Primary Database Choice", scope=scope, top_k=3)
        recall_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        conflict_ok = bool(conflict_res) and ("PostgreSQL 17" in conflict_res[0].content) and all(
            "MySQL 8.0" not in r.content for r in conflict_res
        )

        # 2-Hop Graph check: querying "OrderService" should pull in StripeV3 via PaymentGateway
        t0 = time.perf_counter()
        hop_res = engine.recall("OrderService", scope=scope, top_k=5)
        recall_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        multihop_ok = any("StripeV3" in r.content for r in hop_res)

        engine.close()

        return {
            "distractors": num_distractors,
            "recall_at_5": round(hits_at_5 / len(gold_cases), 4),
            "mrr": round(rr_sum / len(gold_cases), 4),
            "conflict_resolution_pass": conflict_ok,
            "multihop_2hop_graph_pass": multihop_ok,
            "write_p50_ms": round(statistics.median(write_latencies_ms), 2),
            "write_p95_ms": round(percentile(write_latencies_ms, 95), 2),
            "recall_p50_ms": round(statistics.median(recall_latencies_ms), 2),
            "recall_p95_ms": round(percentile(recall_latencies_ms, 95), 2),
        }


if __name__ == "__main__":
    report = run_benchmark(500)
    print(json.dumps(report, indent=2, ensure_ascii=False))
