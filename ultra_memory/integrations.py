"""First-Class Multi-Framework Python SDK Integrations for ultra-memory v5.3.

Zero hard external dependencies — works out of the box with:
  1. OpenAI Function Calling / OpenAI Agents SDK (`as_openai_tools`, `dispatch_tool_call`)
  2. Anthropic Claude Tool Use (`as_anthropic_tools`, `dispatch_tool_call`)
  3. LangChain Memory (`UltraMemoryLangChain`)
  4. LangGraph Store / Checkpointer (`UltraMemoryLangGraphStore`)
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .engine import MemoryEngine
from .mcp_server import MCPHandler, TOOLS


class UltraMemoryToolkit:
    """Framework-agnostic tool adapter for OpenAI, Anthropic, CrewAI, and LlamaIndex."""

    def __init__(self, engine: MemoryEngine | None = None, db_path: str | Path | None = None):
        self.engine = engine or MemoryEngine(db_path=db_path, default_agent="sdk")
        self._mcp = MCPHandler(self.engine)

    @staticmethod
    def as_openai_tools() -> list[dict[str, Any]]:
        """Export all ultra-memory tools in OpenAI `tools` Chat Completions / Agents SDK schema."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
            for t in TOOLS
        ]

    @staticmethod
    def as_anthropic_tools() -> list[dict[str, Any]]:
        """Export all ultra-memory tools in Anthropic Messages API `tools` schema."""
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["inputSchema"],
            }
            for t in TOOLS
        ]

    def dispatch_tool_call(self, name: str, arguments: dict[str, Any] | str) -> str:
        """Execute an OpenAI / Anthropic tool call directly in-process (sub-millisecond)."""
        args = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
        resp = self._mcp._call_tool(name, args)
        blocks = resp.get("content", [])
        return blocks[0].get("text", "") if blocks else ""


class UltraMemoryLangChain:
    """In-process LangChain-compatible memory backed directly by SQLite MemoryEngine."""

    def __init__(
        self,
        scope: str | None = None,
        *,
        engine: MemoryEngine | None = None,
        db_path: str | Path | None = None,
        memory_key: str = "ultra_memory_context",
        top_k: int = 5,
    ):
        self.engine = engine or MemoryEngine(db_path=db_path, default_agent="langchain")
        self.scope = scope
        self.memory_key = memory_key
        self.top_k = top_k

    @property
    def memory_variables(self) -> list[str]:
        return [self.memory_key]

    def load_memory_variables(self, inputs: dict[str, Any]) -> dict[str, str]:
        query = str(inputs.get("input") or inputs.get("query") or inputs.get("question") or "").strip()
        if query:
            hits = self.engine.recall(query, scope=self.scope, top_k=self.top_k)
            if hits:
                formatted = "\n".join(f"- [{h.kind}] {h.title}: {h.content}" for h in hits)
                return {self.memory_key: formatted}
        return {self.memory_key: self.engine.build_context_brief(scope=self.scope, max_items=self.top_k)}

    def save_context(self, inputs: dict[str, Any], outputs: dict[str, Any]) -> None:
        user_msg = str(inputs.get("input") or inputs.get("query") or "").strip()
        ai_msg = str(outputs.get("output") or outputs.get("response") or "").strip()
        combined = f"User: {user_msg}\nAssistant: {ai_msg}".strip()
        if len(combined) >= 20:
            saved = self.engine.consolidate(combined, scope=self.scope, source_agent="langchain")
            if not saved and ai_msg:
                self.engine.remember(ai_msg[:500], title=(user_msg[:60] or "Conversation Turn"), kind="episode", scope=self.scope)

    def clear(self) -> None:
        return


class UltraMemoryLangGraphStore:
    """SQLite-backed state checkpointer & cross-thread semantic store for LangGraph."""

    def __init__(self, engine: MemoryEngine | None = None, db_path: str | Path | None = None):
        self.engine = engine or MemoryEngine(db_path=db_path, default_agent="langgraph")
        self._init_checkpoint_table()

    def _init_checkpoint_table(self) -> None:
        with self.engine.store._lock:
            self.engine.store._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS langgraph_checkpoints (
                    thread_id TEXT NOT NULL,
                    step INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (thread_id, step)
                );
                """
            )
            self.engine.store._conn.commit()

    def put(self, thread_id: str, step: int, state: dict[str, Any]) -> None:
        with self.engine.store._lock:
            with self.engine.store._conn:
                self.engine.store._conn.execute(
                    """
                    INSERT OR REPLACE INTO langgraph_checkpoints (thread_id, step, state_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (thread_id, int(step), json.dumps(state, ensure_ascii=False), time.time()),
                )

    def get(self, thread_id: str, step: int) -> dict[str, Any] | None:
        with self.engine.store._lock:
            row = self.engine.store._conn.execute(
                "SELECT state_json FROM langgraph_checkpoints WHERE thread_id = ? AND step = ?",
                (thread_id, int(step)),
            ).fetchone()
        return json.loads(row["state_json"]) if row else None

    def get_latest(self, thread_id: str) -> dict[str, Any] | None:
        with self.engine.store._lock:
            row = self.engine.store._conn.execute(
                "SELECT state_json FROM langgraph_checkpoints WHERE thread_id = ? ORDER BY step DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return json.loads(row["state_json"]) if row else None

    def list_threads(self) -> list[str]:
        with self.engine.store._lock:
            rows = self.engine.store._conn.execute(
                "SELECT DISTINCT thread_id FROM langgraph_checkpoints ORDER BY thread_id ASC"
            ).fetchall()
        return [str(r["thread_id"]) for r in rows]
