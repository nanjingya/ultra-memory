"""Comprehensive unit & integration tests for ultra-memory v5."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ultra_memory.consolidator import sanitize_text
from ultra_memory.engine import MemoryEngine
from ultra_memory.hooks import handle_hook
from ultra_memory.mcp_server import MCPHandler
from ultra_memory.scope import detect_scope, normalize_scope
from ultra_memory.store import MemoryStore


class TestUltraMemoryV5(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_memory.db"
        self.engine = MemoryEngine(db_path=self.db_path, default_agent="test-agent")

    def tearDown(self) -> None:
        self.engine.close()
        self._tmp.cleanup()

    def test_scope_normalization_and_detection(self) -> None:
        self.assertEqual(normalize_scope(None), "global")
        self.assertEqual(normalize_scope("alice"), "user:alice")
        self.assertEqual(normalize_scope("project:My-App"), "project:My-App")
        detected = detect_scope(cwd=Path.cwd())
        self.assertTrue(detected.startswith("project:"))

    def test_sanitization_redacts_secrets(self) -> None:
        raw = (
            "api_key=sk-1234567890abcdefghij123456 "
            "minimax=sk-cp-0000000000000000000000000000dummykey "
            "npm=npm_0000000000000000000000000000dummytok "
            "aws=AKIAIOSFODNN7EXAMPLE "
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n"
            "[ultra-memory] noise\nBearer abcdef123456"
        )
        cleaned = sanitize_text(raw)
        self.assertNotIn("sk-1234567890", cleaned)
        self.assertNotIn("0000dummykey", cleaned)
        self.assertNotIn("0000dummytok", cleaned)
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", cleaned)
        self.assertNotIn("MIIEowIBAAKCAQEA", cleaned)
        self.assertNotIn("abcdef123456", cleaned)
        self.assertNotIn("[ultra-memory]", cleaned)

    def test_remember_dedup_and_conflict(self) -> None:
        r1 = self.engine.remember(
            "Use SQLite FTS5 for zero-dependency full-text search",
            title="Storage Engine Decision",
            kind="decision",
            scope="project:demo",
            tags=["sqlite", "fts5"],
        )
        self.assertEqual(r1["status"], "created")
        id1 = r1["record"]["id"]

        # Exact/near duplicate -> reinforced
        r2 = self.engine.remember(
            "Use SQLite FTS5 for zero-dependency full-text search",
            title="Storage Engine Decision",
            kind="decision",
            scope="project:demo",
        )
        self.assertEqual(r2["status"], "reinforced")
        self.assertEqual(r2["record"]["id"], id1)
        self.assertEqual(r2["record"]["reinforced_count"], 2)

        # Same title, different content -> conflict supersedes old record
        r3 = self.engine.remember(
            "Switch to PostgreSQL pgvector for distributed multi-node deployment",
            title="Storage Engine Decision",
            kind="decision",
            scope="project:demo",
        )
        self.assertEqual(r3["status"], "created")
        self.assertIn(id1, r3["superseded_ids"])
        old = self.engine.store.get(id1)
        self.assertIsNotNone(old)
        self.assertEqual(old.superseded_by, r3["record"]["id"])

    def test_recall_cjk_and_english(self) -> None:
        self.engine.remember(
            "数据清洗函数 clean_df 对空值字符串列填充空串，数值列填充 0",
            title="数据清洗规则",
            kind="fact",
            scope="project:demo",
            tags=["data", "clean_df"],
        )
        # 3+ char CJK FTS5 trigram query
        hits_zh = self.engine.recall("数据清洗", scope="project:demo")
        self.assertGreaterEqual(len(hits_zh), 1)
        self.assertIn("clean_df", hits_zh[0].content)

        # Short 2-char CJK fallback query
        hits_short = self.engine.recall("空值", scope="project:demo")
        self.assertGreaterEqual(len(hits_short), 1)

        # English identifier query
        hits_en = self.engine.recall("clean_df", scope="project:demo")
        self.assertGreaterEqual(len(hits_en), 1)

        # Spaceless long Chinese sentence query (previously failed on trigram)
        self.engine.remember(
            "数据库连接池超时根因是最大连接数设置过小，调整 pool_size=20 后解决",
            title="数据库连接超时根因",
            kind="lesson",
            scope="project:demo",
        )
        hits_long = self.engine.recall("之前怎么解决数据库连接超时的问题", scope="project:demo")
        self.assertGreaterEqual(len(hits_long), 1)
        self.assertIn("pool_size=20", hits_long[0].content)

    def test_should_run_async_hook(self) -> None:
        import os
        from ultra_memory.hooks import should_run_async

        old = os.environ.pop("ULTRA_MEMORY_LLM_URL", None)
        try:
            self.assertFalse(should_run_async("pre-compact"))
            os.environ["ULTRA_MEMORY_LLM_URL"] = "http://localhost:11434/v1"
            self.assertTrue(should_run_async("pre-compact"))
            self.assertTrue(should_run_async("stop"))
            self.assertFalse(should_run_async("session-start"))
            self.assertFalse(should_run_async("pre-compact", force_sync=True))
        finally:
            if old is not None:
                os.environ["ULTRA_MEMORY_LLM_URL"] = old
            else:
                os.environ.pop("ULTRA_MEMORY_LLM_URL", None)

    def test_profile_and_context_brief(self) -> None:
        p1 = self.engine.set_profile("language", "Chinese")
        self.assertFalse(p1["conflict"])
        p2 = self.engine.set_profile("language", "English")
        self.assertTrue(p2["conflict"])
        self.assertEqual(p2["history_count"], 1)

        self.engine.remember(
            "Always run pytest before committing",
            title="Testing Policy",
            kind="preference",
            scope="project:demo",
        )
        brief = self.engine.build_context_brief(scope="project:demo")
        self.assertIn("Testing Policy", brief)
        self.assertIn("English", brief)

    def test_markdown_export(self) -> None:
        self.engine.remember("Use FastMCP for server", title="MCP Choice", kind="decision", scope="project:demo")
        out_path = Path(self._tmp.name) / "export.md"
        self.engine.export_markdown(out_path, scope="project:demo")
        text = out_path.read_text(encoding="utf-8")
        self.assertIn("MCP Choice", text)
        self.assertIn("project:demo", text)

        # Two-way sync: append a human-authored decision and import back
        out_path.write_text(
            text + "\n## Decision\n- **Human Decision**: Always use strict type hints\n",
            encoding="utf-8",
        )
        sync_res = self.engine.import_markdown(out_path, scope="project:demo")
        self.assertGreaterEqual(sync_res["imported"], 1)
        hits = self.engine.recall("strict type hints", scope="project:demo")
        self.assertGreaterEqual(len(hits), 1)

    def test_temporal_graph_multihop_recall(self) -> None:
        import time

        self.engine.remember("BillingService calls LedgerAPI for invoicing", title="Billing", kind="fact", scope="project:g")
        self.engine.remember("LedgerAPI uses ClickHouse for analytics", title="Ledger", kind="fact", scope="project:g")
        hits = self.engine.recall("BillingService", scope="project:g", top_k=5)
        self.assertTrue(any("ClickHouse" in h.content for h in hits))

        # Point-in-time temporal query: update relation and query past vs present
        t_before_switch = time.time()
        time.sleep(0.02)
        self.engine.graph.add_triple("project:g", "LedgerAPI", "uses", "DuckDB")

        past_edges = self.engine.graph.query_as_of(scope="project:g", entity="LedgerAPI", as_of=t_before_switch)
        now_edges = self.engine.graph.query_as_of(scope="project:g", entity="LedgerAPI")
        self.assertTrue(any(e["object"] == "ClickHouse" for e in past_edges))
        self.assertFalse(any(e["object"] == "DuckDB" for e in past_edges))
        self.assertTrue(any(e["object"] == "DuckDB" for e in now_edges))
        self.assertFalse(any(e["object"] == "ClickHouse" for e in now_edges))

    def test_code_drift_detection_and_token_budget(self) -> None:
        ws = Path(self._tmp.name)
        src_file = ws / "auth.py"
        src_file.write_text("def verify(): return 'HS256'\n", encoding="utf-8")

        self.engine.remember(
            "auth.py uses HS256 for JWT verification",
            title="JWT Auth",
            kind="decision",
            scope="project:drift",
            cwd=ws,
        )
        # Before modification: no drift
        hits1 = self.engine.recall("JWT", scope="project:drift", cwd=ws)
        self.assertNotIn("code_drift", hits1[0].metadata)

        # Modify auth.py -> recall & context brief must flag STALE
        src_file.write_text("def verify(): return 'RS256'\n", encoding="utf-8")
        hits2 = self.engine.recall("JWT", scope="project:drift", cwd=ws)
        self.assertIn("code_drift", hits2[0].metadata)
        self.assertEqual(hits2[0].metadata["code_drift"][0]["status"], "modified")

        brief = self.engine.build_context_brief(scope="project:drift", cwd=ws, token_budget=500)
        self.assertIn("STALE: auth.py(modified)", brief)

        # Tight token budget truncates gracefully
        tiny_brief = self.engine.build_context_brief(scope="project:drift", cwd=ws, token_budget=10)
        self.assertNotIn("JWT Auth", tiny_brief)

    def test_code_drift_blocks_path_traversal(self) -> None:
        ws = Path(self._tmp.name) / "subdir"
        ws.mkdir()
        outside = Path(self._tmp.name) / "secret.json"
        outside.write_text('{"secret": 1}', encoding="utf-8")

        res = self.engine.remember(
            "Do not read ../secret.json from outside workspace",
            title="Path traversal check",
            kind="fact",
            scope="project:sec",
            cwd=ws,
        )
        self.assertNotIn("file_hashes", res["record"]["metadata"])

    def test_markdown_lossless_roundtrip_and_in_place_update(self) -> None:
        r = self.engine.remember(
            "Use SQLite WAL mode with busy_timeout=5000 for safe concurrent writes.",
            title="SQLite Concurrency Policy",
            kind="decision",
            scope="project:mdsync",
            tags=["sqlite", "wal"],
        )
        rid = r["record"]["id"]
        md_path = Path(self._tmp.name) / "snapshot.md"
        self.engine.export_markdown(md_path, scope="project:mdsync")

        # Round-trip unchanged -> reinforced (no duplicate, content intact, tags intact)
        s1 = self.engine.import_markdown(md_path, scope="project:mdsync")
        self.assertEqual(s1["reinforced"], 1)
        self.assertEqual(s1["imported"], 0)
        rec = self.engine.store.get(rid)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.content, "Use SQLite WAL mode with busy_timeout=5000 for safe concurrent writes.")
        self.assertEqual(set(rec.tags), {"sqlite", "wal"})

        # Human edits the indented body line -> updates in place preserving ID
        edited = md_path.read_text(encoding="utf-8").replace("busy_timeout=5000", "busy_timeout=10000")
        md_path.write_text(edited, encoding="utf-8")
        s2 = self.engine.import_markdown(md_path, scope="project:mdsync")
        self.assertEqual(s2["updated"], 1)
        rec2 = self.engine.store.get(rid)
        self.assertIn("busy_timeout=10000", rec2.content)
        self.assertNotIn("`sqlite`", rec2.content)

    def test_delete_cascades_graph_edges(self) -> None:
        r = self.engine.remember("AlphaSvc calls BetaDB", title="Alpha", kind="fact", scope="project:cas")
        rid = r["record"]["id"]
        self.assertGreaterEqual(len(self.engine.graph.list_edges(scope="project:cas")), 1)
        self.assertTrue(self.engine.store.delete(rid))
        self.assertEqual(len(self.engine.graph.list_edges(scope="project:cas")), 0)

    def test_update_memory_and_reindex(self) -> None:
        r = self.engine.remember("Old Redis setup", title="Cache", kind="decision", scope="project:upd", tags=["redis"])
        rid = r["record"]["id"]
        # Trigger one access
        self.engine.recall("Redis", scope="project:upd")
        before = self.engine.store.get(rid)
        self.assertEqual(before.access_count, 1)

        upd = self.engine.update_memory(rid, content="New Valkey Cluster setup", tags=["valkey"])
        self.assertEqual(upd["status"], "updated")
        after = self.engine.store.get(rid)
        self.assertEqual(after.access_count, 1)
        self.assertEqual(after.content, "New Valkey Cluster setup")

        hits = self.engine.recall("Valkey", scope="project:upd")
        self.assertTrue(any(h.id == rid for h in hits))

        reidx = self.engine.reindex(scope="project:upd")
        self.assertEqual(reidx["reindexed"], 1)

    def test_mixed_cjk_short_token_boost(self) -> None:
        self.engine.remember("PostgreSQL 基础安装步骤", title="PG Install", kind="fact", scope="project:mix")
        self.engine.remember("PostgreSQL 调优指南：shared_buffers 设为内存 25%", title="PG Tuning", kind="fact", scope="project:mix")
        hits = self.engine.recall("PostgreSQL 调优", scope="project:mix", top_k=5)
        self.assertGreaterEqual(len(hits), 2)
        self.assertIn("调优指南", hits[0].content)

    def test_concurrent_thread_safety(self) -> None:
        import concurrent.futures

        topics = [
            "AlphaAuth", "BetaBilling", "GammaGateway", "DeltaDispatch",
            "EpsilonEngine", "ZetaZone", "EtaExport", "ThetaThrottle",
            "IotaIngest", "KappaKafka", "LambdaLoader", "MuMetrics",
            "NuNotify", "XiIndexer", "OmicronOps", "PiPipeline",
            "RhoRouter", "SigmaSearch", "TauTracing", "UpsilonUpload",
            "PhiFilter", "ChiCache", "PsiParser", "OmegaWorker",
        ]

        def worker(i: int) -> None:
            name = topics[i]
            self.engine.remember(
                f"{name}: dedicated subsystem {i} configured for port {9000 + i}",
                title=name,
                scope="project:thr",
                dedup_threshold=0.98,
            )
            self.engine.recall(name, scope="project:thr", top_k=3)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(worker, i) for i in range(len(topics))]
            for f in futs:
                f.result()
        st = self.engine.store.stats(scope="project:thr")
        self.assertEqual(st["active"], len(topics))

    def test_web_ui_xss_hardening(self) -> None:
        from ultra_memory.web_ui import _HTML_PAGE

        self.assertIn("textContent", _HTML_PAGE)
        self.assertIn("function esc(", _HTML_PAGE)
        self.assertNotIn("onclick=\"delMem('${", _HTML_PAGE)

    def test_mcp_http_server_e2e(self) -> None:
        import threading
        import urllib.request
        from ultra_memory.mcp_server import create_http_server

        try:
            server = create_http_server("127.0.0.1", 0, engine=self.engine)
        except PermissionError:
            self.skipTest("Loopback socket binding disallowed in current sandbox")

        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            req_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=req_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                names = [t["name"] for t in data["result"]["tools"]]
                self.assertEqual(len(names), 11)
                self.assertIn("memory_update", names)
                self.assertIn("memory_graph_query", names)
                self.assertIn("memory_compile_rules", names)
                self.assertIn("memory_sync", names)
        except OSError as exc:
            if isinstance(exc, PermissionError) or isinstance(getattr(exc, "reason", None), PermissionError):
                self.skipTest("Loopback connect disallowed in current sandbox")
            raise
        finally:
            server.shutdown()
            server.server_close()

    def test_web_ui_rest_api_e2e(self) -> None:
        import threading
        import urllib.error
        import urllib.request
        from ultra_memory.web_ui import create_ui_server

        try:
            server = create_ui_server("127.0.0.1", 0, engine=self.engine)
        except PermissionError:
            self.skipTest("Loopback socket binding disallowed in current sandbox")

        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. POST /api/remember
            post_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/remember",
                data=json.dumps({"title": "UI Test", "content": "Deploy with Docker", "kind": "decision"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(post_req, timeout=3) as resp:
                created = json.loads(resp.read().decode("utf-8"))
                rid = created["record"]["id"]

            # 2. PUT /api/update
            put_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/update",
                data=json.dumps({"id": rid, "content": "Deploy with Podman"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="PUT",
            )
            with urllib.request.urlopen(put_req, timeout=3) as resp:
                updated = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(updated["status"], "updated")
                self.assertIn("Podman", updated["record"]["content"])

            # 3. Invalid JSON -> 400
            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/remember",
                data=b"{not-valid-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

            # 4. DELETE /api/forget
            del_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/forget?id={rid}",
                method="DELETE",
            )
            with urllib.request.urlopen(del_req, timeout=3) as resp:
                deleted = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(deleted["deleted"])
        except OSError as exc:
            if isinstance(exc, PermissionError) or isinstance(getattr(exc, "reason", None), PermissionError):
                self.skipTest("Loopback connect disallowed in current sandbox")
            raise
        finally:
            server.shutdown()
            server.server_close()

    def test_ast_symbol_level_code_drift_zero_false_positives(self) -> None:
        ws = Path(self._tmp.name)
        src = ws / "auth_service.py"
        src.write_text(
            "def verify_token(tok):\n"
            "    return tok.startswith('HS256')\n\n"
            "def helper_format(x):\n"
            "    return str(x)\n",
            encoding="utf-8",
        )

        res = self.engine.remember(
            "In auth_service.py, verify_token() validates HS256 tokens",
            title="Token verification",
            kind="decision",
            scope="project:ast",
            cwd=ws,
        )
        # Should track symbol-level key auth_service.py::verify_token
        self.assertIn("auth_service.py::verify_token", res["record"]["metadata"]["file_hashes"])

        # Edit an UNRELATED function + add comments -> MUST NOT trigger STALE!
        src.write_text(
            "# Added comment about auth\n"
            "def verify_token(tok):\n"
            "    # inline comment\n"
            "    return tok.startswith('HS256')\n\n"
            "def helper_format(x):\n"
            "    return f'formatted:{x}'\n",
            encoding="utf-8",
        )
        hits_clean = self.engine.recall("verify_token", scope="project:ast", cwd=ws)
        self.assertNotIn("code_drift", hits_clean[0].metadata)

        # Now actually modify verify_token() logic -> MUST trigger STALE!
        src.write_text(
            "def verify_token(tok):\n"
            "    return tok.startswith('RS256')\n\n"
            "def helper_format(x):\n"
            "    return f'formatted:{x}'\n",
            encoding="utf-8",
        )
        hits_stale = self.engine.recall("verify_token", scope="project:ast", cwd=ws)
        self.assertIn("code_drift", hits_stale[0].metadata)
        self.assertEqual(hits_stale[0].metadata["code_drift"][0]["file"], "auth_service.py::verify_token")
        self.assertEqual(hits_stale[0].metadata["code_drift"][0]["status"], "modified")

    def test_bitemporal_and_causal_graph(self) -> None:
        from datetime import datetime, timezone

        self.engine.remember(
            "2026-02-01: OrderAPI outage caused by NginxTimeout",
            title="Feb Outage",
            kind="lesson",
            scope="project:bt",
        )
        self.engine.remember(
            "2026-06-01: OrderAPI outage caused by RedisOOM",
            title="Jun Outage",
            kind="lesson",
            scope="project:bt",
        )
        causal_all = self.engine.graph.query_as_of(scope="project:bt", edge_type="causal")
        self.assertEqual(len(causal_all), 2)

        march_ts = datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp()
        causal_before_march = self.engine.graph.query_as_of(
            scope="project:bt", edge_type="causal", event_as_of=march_ts
        )
        self.assertEqual(len(causal_before_march), 1)
        self.assertEqual(causal_before_march[0]["object"], "NginxTimeout")

    def test_procedural_memory_compile_rules_idempotent(self) -> None:
        ws = Path(self._tmp.name)
        stale_file = ws / "legacy.py"
        stale_file.write_text("def old_fn(): return 1\n", encoding="utf-8")

        self.engine.set_profile("pkg_manager", "pnpm", scope="project:proc")
        self.engine.remember("Always run ruff before commit", title="Lint Rule", kind="preference", scope="project:proc")
        self.engine.remember("legacy.py old_fn() returns 1", title="Legacy Rule", kind="decision", scope="project:proc", cwd=ws)

        # Mutate legacy.py old_fn() so that rule becomes STALE and gets excluded
        stale_file.write_text("def old_fn(): return 2\n", encoding="utf-8")

        agents_md = ws / "AGENTS.md"
        agents_md.write_text("# My Handcrafted Header\nKeep this manual text.\n", encoding="utf-8")

        r1 = self.engine.compile_rules(scope="project:proc", cwd=ws, target_file=agents_md)
        self.assertEqual(r1["skipped_stale"], 1)
        self.assertGreaterEqual(r1["rules_count"], 2)

        txt1 = agents_md.read_text(encoding="utf-8")
        self.assertIn("Keep this manual text.", txt1)
        self.assertIn("Lint Rule", txt1)
        self.assertNotIn("Legacy Rule", txt1)

        # Running a second time updates idempotently without duplicating markers
        self.engine.compile_rules(scope="project:proc", cwd=ws, target_file=agents_md)
        txt2 = agents_md.read_text(encoding="utf-8")
        self.assertEqual(txt2.count("<!-- ultra-memory:rules:start -->"), 1)
        self.assertIn("Keep this manual text.", txt2)

    def test_dated_and_numbered_titles_do_not_false_supersede(self) -> None:
        r1 = self.engine.remember("BillingService uses NATS", title="2026-01-10", kind="fact", scope="project:date")
        r2 = self.engine.remember("Frontend uses Tailwind", title="2026-01-12", kind="fact", scope="project:date")
        self.assertEqual(r2["superseded_ids"], [])
        self.assertIsNone(self.engine.store.get(r1["record"]["id"]).superseded_by)

    def test_cross_word_semantic_paraphrase_recall_and_mmr(self) -> None:
        # Adversarial zero-overlap paraphrase: "内存型键值存储" -> "Redis"
        self.engine.remember("使用 Redis 作为分布式缓存层", title="缓存选型", kind="decision", scope="project:sem")
        hits = self.engine.recall("内存型键值存储", scope="project:sem", top_k=5)
        self.assertGreaterEqual(len(hits), 1)
        self.assertIn("Redis", hits[0].content)

        # MMR diversity reranking
        self.engine.remember("Redis cluster shard 1 config", title="Redis 1", scope="project:sem", dedup_threshold=0.99)
        self.engine.remember("Redis cluster shard 2 config", title="Redis 2", scope="project:sem", dedup_threshold=0.99)
        mmr_hits = self.engine.recall("Redis", scope="project:sem", top_k=2, mmr_lambda=0.6, use_prf=True)
        self.assertEqual(len(mmr_hits), 2)

    def test_bitemporal_4ts_aliases_path_and_causal_lineage(self) -> None:
        from datetime import datetime, timezone

        scope = "project:g53"
        self.engine.graph.register_alias(scope, "PayGW", "PaymentGateway")

        # Built-in alias PG -> PostgreSQL + range valid interval
        self.engine.remember(
            "From 2024-01-01 to 2025-06-01 OrderService uses MySQL8",
            title="Legacy DB",
            scope=scope,
        )
        self.engine.remember("On 7 May 2026, OrderService calls PayGW", title="Checkout hop 1", scope=scope)
        self.engine.remember("PaymentGateway uses PG", title="Checkout hop 2", scope=scope)

        # Querying canonical "PostgreSQL" finds "PG" edge; shortest path bridges OrderService -> PaymentGateway -> PostgreSQL
        pg_edges = self.engine.graph.query_as_of(scope=scope, entity="PostgreSQL")
        self.assertGreaterEqual(len(pg_edges), 1)

        path = self.engine.graph.find_path(scope, "OrderService", "PostgreSQL", max_hops=4)
        self.assertEqual(len(path), 2)

        # 2-step causal lineage: Outage -> NginxTimeout -> Timeout180s
        self.engine.remember("ApiOutage caused by NginxTimeout", title="Cause 1", kind="lesson", scope=scope)
        self.engine.remember("NginxTimeout fixed by Timeout180s", title="Fix 1", kind="lesson", scope=scope)
        lineage = self.engine.graph.trace_causes(scope, "ApiOutage")
        self.assertEqual(lineage["causal_steps"], 2)

        # Interval valid time check: valid in 2024, expired by late 2025
        ts_2024 = datetime(2024, 6, 1, tzinfo=timezone.utc).timestamp()
        ts_2026 = datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()
        self.assertTrue(
            any(e["object"] == "MySQL8" for e in self.engine.graph.query_as_of(scope=scope, event_as_of=ts_2024))
        )
        self.assertFalse(
            any(e["object"] == "MySQL8" for e in self.engine.graph.query_as_of(scope=scope, event_as_of=ts_2026))
        )

        tl = self.engine.graph.entity_timeline(scope, "OrderService")
        self.assertGreaterEqual(len(tl), 2)

    def test_crdt_encrypted_multidevice_sync_with_tombstones(self) -> None:
        from ultra_memory.sync import sync_bidirectional_dir, sync_import_file

        sync_dir = Path(self._tmp.name) / "cloud_sync"
        db_b = Path(self._tmp.name) / "laptop_b.db"
        engine_b = MemoryEngine(db_path=db_b, default_agent="laptop-b")
        try:
            # Laptop A writes two memories, pushes encrypted bundle
            keep = self.engine.remember("Shared architecture ADR", title="ADR-1", kind="decision", scope="project:sync")
            gone = self.engine.remember("Obsolete draft note", title="Draft", kind="fact", scope="project:sync")
            sync_bidirectional_dir(self.engine, sync_dir, passphrase="correct-horse-battery")

            # Laptop B pulls encrypted bundle, adds its own memory + profile, and pushes
            res_b1 = sync_bidirectional_dir(engine_b, sync_dir, passphrase="correct-horse-battery")
            self.assertEqual(res_b1["merged"]["inserted"], 2)
            engine_b.remember("Laptop B discovery: use uvx", title="Tooling", kind="preference", scope="project:sync")
            engine_b.set_profile("theme", "dark", scope="project:sync")
            sync_bidirectional_dir(engine_b, sync_dir, passphrase="correct-horse-battery")

            # Laptop A deletes `gone` locally, then syncs -> gets Laptop B's memory & propagates tombstone
            self.engine.store.delete(gone["record"]["id"])
            res_a2 = sync_bidirectional_dir(self.engine, sync_dir, passphrase="correct-horse-battery")
            self.assertEqual(res_a2["merged"]["inserted"], 1)
            self.assertEqual(self.engine.get_profile(scope="project:sync").get("theme"), "dark")

            # Laptop B syncs again -> `gone` is deleted via tombstone and does NOT resurrect!
            res_b2 = sync_bidirectional_dir(engine_b, sync_dir, passphrase="correct-horse-battery")
            self.assertEqual(res_b2["merged"]["deleted"], 1)
            self.assertIsNone(engine_b.store.get(gone["record"]["id"]))
            self.assertIsNotNone(engine_b.store.get(keep["record"]["id"]))

            # Wrong passphrase MUST fail HMAC verification
            with self.assertRaises(ValueError):
                sync_import_file(engine_b, sync_dir / "ultra-memory.sync.enc", passphrase="wrong-password")
        finally:
            engine_b.close()

    def test_one_command_agent_installer_and_framework_sdks(self) -> None:
        from ultra_memory.installer import install_agent_configs
        from ultra_memory.integrations import (
            UltraMemoryLangChain,
            UltraMemoryLangGraphStore,
            UltraMemoryToolkit,
        )

        ws = Path(self._tmp.name) / "ws_inst"
        home = Path(self._tmp.name) / "home_inst"
        res = install_agent_configs("all", workspace_dir=ws, home_dir=home)
        self.assertEqual(len(res), 5)
        self.assertTrue((ws / ".mcp.json").exists())
        self.assertTrue((ws / ".claude" / "settings.json").exists())
        self.assertTrue((home / ".cursor" / "mcp.json").exists())
        self.assertTrue((ws / ".vscode" / "mcp.json").exists())

        # OpenAI & Anthropic SDK Toolkit
        tk = UltraMemoryToolkit(engine=self.engine)
        self.assertEqual(len(tk.as_openai_tools()), 11)
        self.assertEqual(len(tk.as_anthropic_tools()), 11)
        out = tk.dispatch_tool_call("memory_remember", {"content": "SDK test memory", "scope": "project:sdk"})
        self.assertIn("created", out)

        # LangChain adapter
        lc = UltraMemoryLangChain(scope="project:sdk", engine=self.engine)
        lc.save_context({"input": "架构决定"}, {"output": "决定：采用 SQLite WAL 单文件引擎"})
        vars_loaded = lc.load_memory_variables({"query": "SQLite"})
        self.assertIn("SQLite", vars_loaded["ultra_memory_context"])

        # LangGraph checkpointer
        lg = UltraMemoryLangGraphStore(engine=self.engine)
        lg.put("thread_1", 1, {"step": "plan"})
        lg.put("thread_1", 2, {"step": "execute"})
        self.assertEqual(lg.get_latest("thread_1"), {"step": "execute"})
        self.assertIn("thread_1", lg.list_threads())

    def test_platform_rest_server_v53_and_legacy_shims(self) -> None:
        import importlib.util
        import threading
        import urllib.error
        import urllib.request

        srv_path = Path(__file__).resolve().parent.parent / "platform" / "server.py"
        spec = importlib.util.spec_from_file_location("umem_platform_srv", srv_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        try:
            srv = mod.create_platform_server("127.0.0.1", 0, engine=self.engine, bearer_token="sec_tok")
        except PermissionError:
            self.skipTest("Loopback bind disallowed in current sandbox")

        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Unauthorized without Bearer token -> 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/tools", timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # 2. Authorized OpenAI tools schema + v5.3 tool invocation + legacy v4 shim
            headers = {"Authorization": "Bearer sec_tok", "Content-Type": "application/json"}
            req_tools = urllib.request.Request(f"http://127.0.0.1:{port}/tools?format=openai", headers=headers)
            with urllib.request.urlopen(req_tools, timeout=3) as r:
                tools_data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(len(tools_data["tools"]), 11)

            req_legacy = urllib.request.Request(
                f"http://127.0.0.1:{port}/tools/memory_init",
                data=json.dumps({"project": "plat_demo"}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req_legacy, timeout=3) as r2:
                init_out = json.loads(r2.read().decode("utf-8"))
                self.assertTrue(init_out["success"])
                self.assertEqual(init_out["output"]["scope"], "project:plat_demo")
        except OSError as exc:
            if isinstance(exc, PermissionError) or isinstance(getattr(exc, "reason", None), PermissionError):
                self.skipTest("Loopback connect disallowed in current sandbox")
            raise
        finally:
            srv.shutdown()
            srv.server_close()

    def test_mcp_handler_tools_and_resources(self) -> None:
        handler = MCPHandler(self.engine)

        init_resp = handler.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "ultra-memory")

        tools_resp = handler.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertIn("memory_remember", tool_names)
        self.assertIn("memory_recall", tool_names)

        call_resp = handler.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "memory_remember",
                    "arguments": {
                        "content": "Adopt SQLite WAL mode for multi-agent concurrency",
                        "kind": "decision",
                        "scope": "project:mcp-test",
                    },
                },
            }
        )
        self.assertFalse(call_resp["result"].get("isError", False))

        res_list = handler.handle_request({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
        uris = [r["uri"] for r in res_list["result"]["resources"]]
        self.assertIn("memory://context/current", uris)

        res_read = handler.handle_request(
            {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "memory://context/current"}}
        )
        self.assertIn("Ultra-Memory Context", res_read["result"]["contents"][0]["text"])

    def test_lifecycle_hooks(self) -> None:
        out = handle_hook(
            "pre-compact",
            payload={"summary": "决定：采用 SQLite FTS5 替代 JSONL 全量扫描\n根因：子进程冷启动导致延迟过高"},
            engine=self.engine,
        )
        self.assertIn("Consolidated 2 durable memories", out)

        brief = handle_hook("session-start", payload={}, engine=self.engine)
        self.assertIn("SQLite FTS5", brief)

    def test_legacy_v4_migration(self) -> None:
        legacy_dir = Path(self._tmp.name) / "legacy"
        (legacy_dir / "semantic").mkdir(parents=True)
        (legacy_dir / "semantic" / "knowledge_base.jsonl").write_text(
            json.dumps({"title": "Old Fact", "content": "Legacy v4 knowledge entry", "tags": ["v4"]}) + "\n",
            encoding="utf-8",
        )
        (legacy_dir / "semantic" / "user_profile.json").write_text(
            json.dumps({"editor": "neovim"}), encoding="utf-8"
        )
        counts = self.engine.store.migrate_from_legacy(legacy_dir)
        self.assertEqual(counts["knowledge"], 1)
        self.assertEqual(counts["profile"], 1)
        hits = self.engine.recall("Legacy v4", scope="global")
        self.assertEqual(len(hits), 1)


if __name__ == "__main__":
    unittest.main()
