"""Zero-config lifecycle hooks for Claude Code / Cursor / OpenClaw.

Supports:
  - session-start : Inject concise project memory brief at session start
  - pre-compact   : Rescue durable decisions/lessons before context compaction
  - stop          : Consolidate high-signal memories at end of turn/task
  - post-tool     : Capture only high-signal errors (no noisy file-read logs)

Consolidation hooks (`pre-compact`, `stop`) support non-blocking background
execution (`async_mode=True`) so slow LLM calls never stall the host Agent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

from .engine import MemoryEngine


def _read_stdin_payload() -> dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read().strip()
        if raw:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _spawn_async_consolidation(event: str, payload: dict[str, Any], db_path: str | None = None) -> None:
    """Spawn a detached background process to run consolidation without blocking the hook."""
    cmd = [sys.executable, "-m", "ultra_memory"]
    if db_path:
        cmd.extend(["--db", db_path])
    cmd.extend(["hook", event, "--sync"])

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    if proc.stdin:
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            proc.stdin.close()
        except Exception:
            pass


def handle_hook(
    event: str,
    payload: dict[str, Any] | None = None,
    engine: MemoryEngine | None = None,
    *,
    async_mode: bool = False,
    db_path: str | None = None,
) -> str:
    """Dispatch a lifecycle hook event and return optional stdout text for the host agent."""
    data = payload if payload is not None else _read_stdin_payload()
    cwd = data.get("cwd") or None

    if event in ("pre-compact", "stop") and async_mode:
        _spawn_async_consolidation(event, data, db_path=db_path)
        return ""

    eng = engine or MemoryEngine(db_path=db_path, default_agent="hook")

    if event == "session-start":
        return eng.build_context_brief(cwd=cwd, max_items=10)

    if event in ("pre-compact", "stop"):
        candidates = [
            data.get("summary"),
            data.get("transcript"),
            data.get("last_assistant_message"),
            data.get("message"),
        ]
        raw_text = "\n".join(str(c) for c in candidates if c)
        if raw_text.strip():
            saved = eng.consolidate(raw_text, cwd=cwd, source_agent=f"hook:{event}")
            if saved:
                return f"[ultra-memory] Consolidated {len(saved)} durable memories ({event})."
        return ""

    if event == "post-tool":
        tool_name = str(data.get("tool_name") or data.get("tool") or "")
        tool_resp = data.get("tool_response") or data.get("output") or ""
        resp_str = json.dumps(tool_resp, ensure_ascii=False) if isinstance(tool_resp, (dict, list)) else str(tool_resp)

        if any(tok in resp_str.lower() for tok in ("traceback", "error:", "exception", "failed")):
            tool_input = data.get("tool_input") or {}
            cmd = tool_input.get("command") or tool_input.get("file_path") or tool_name
            eng.remember(
                content=f"Tool {tool_name} ({cmd}) failed: {resp_str[:300]}",
                title=f"Error in {tool_name}: {str(cmd)[:60]}",
                kind="lesson",
                cwd=cwd,
                tags=["auto-error", tool_name.lower()],
                source_agent="hook:post-tool",
            )
        return ""

    return ""


def should_run_async(event: str, force_sync: bool = False) -> bool:
    """Run consolidation hooks asynchronously by default when an LLM endpoint is configured."""
    if force_sync or event not in ("pre-compact", "stop"):
        return False
    return bool(os.environ.get("ULTRA_MEMORY_LLM_URL", "").strip())
