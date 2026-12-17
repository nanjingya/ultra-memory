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
        raw = "api_key=sk-1234567890abcdefghij123456 [ultra-memory] noise\nBearer abcdef123456"
        cleaned = sanitize_text(raw)
        self.assertNotIn("sk-1234567890", cleaned)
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
