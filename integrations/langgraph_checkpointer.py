"""Backward-compatible LangGraph Checkpointer delegating to ultra_memory.integrations."""

from __future__ import annotations

from ultra_memory.integrations import UltraMemoryLangGraphStore


class UltraMemoryCheckpointer(UltraMemoryLangGraphStore):
    def __init__(self, session_id: str = "default"):
        super().__init__()
        self.session_id = session_id
