"""Backward-compatible LangChain Memory adapter delegating to ultra_memory.integrations."""

from __future__ import annotations

from ultra_memory.integrations import UltraMemoryLangChain


class UltraMemoryMemory(UltraMemoryLangChain):
    def __init__(self, session_id: str = "default", project: str = "langchain", top_k: int = 5):
        super().__init__(scope=f"project:{project}_{session_id}", top_k=top_k)
        self.session_id = session_id
        self.project = project
