"""One-Command Auto-Installer for Mainstream AI Coding Agents.

Configures ultra-memory MCP server (& lifecycle hooks for Claude Code) across:
  - claude-code (`.mcp.json` + `.claude/settings.json` hooks)
  - cursor      (`~/.cursor/mcp.json`)
  - windsurf    (`~/.codeium/windsurf/mcp_config.json`)
  - vscode      (`.vscode/mcp.json`)
  - codex       (`~/.codex/mcp.json`)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


SUPPORTED_TARGETS = ("claude-code", "cursor", "windsurf", "vscode", "codex", "all")


def _mcp_entry(python_bin: str | None = None) -> dict[str, Any]:
    py = python_bin or sys.executable or "python3"
    return {
        "command": py,
        "args": ["-m", "ultra_memory", "mcp"],
    }


def _claude_hooks(python_bin: str | None = None) -> dict[str, Any]:
    py = python_bin or sys.executable or "python3"
    return {
        "SessionStart": [{"hooks": [{"type": "command", "command": f"{py} -m ultra_memory hook session-start"}]}],
        "PreCompact": [{"hooks": [{"type": "command", "command": f"{py} -m ultra_memory hook pre-compact"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": f"{py} -m ultra_memory hook stop"}]}],
        "PostToolUse": [
            {
                "matcher": "Bash|Write|Edit",
                "hooks": [{"type": "command", "command": f"{py} -m ultra_memory hook post-tool"}],
            }
        ],
    }


def _merge_json_file(path: Path, updater: Any, *, dry_run: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    updater(data)
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"path": str(path), "dry_run": dry_run, "config": data}


def install_agent_configs(
    target: str = "all",
    *,
    workspace_dir: str | Path | None = None,
    home_dir: str | Path | None = None,
    python_bin: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """Install ultra-memory MCP & hook configurations for one or all supported agents."""
    ws = Path(workspace_dir) if workspace_dir else Path.cwd()
    home = Path(home_dir) if home_dir else Path.home()
    targets = ["claude-code", "cursor", "windsurf", "vscode", "codex"] if target == "all" else [target]
    entry = _mcp_entry(python_bin=python_bin)
    results: list[dict[str, Any]] = []

    for tgt in targets:
        if tgt == "claude-code":
            res_mcp = _merge_json_file(
                ws / ".mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("ultra-memory", entry),
                dry_run=dry_run,
            )
            res_hooks = _merge_json_file(
                ws / ".claude" / "settings.json",
                lambda d: d.setdefault("hooks", {}).update(_claude_hooks(python_bin=python_bin)),
                dry_run=dry_run,
            )
            results.append({"target": "claude-code", "files": [res_mcp["path"], res_hooks["path"]], "dry_run": dry_run})

        elif tgt == "cursor":
            r = _merge_json_file(
                home / ".cursor" / "mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("ultra-memory", entry),
                dry_run=dry_run,
            )
            results.append({"target": "cursor", "files": [r["path"]], "dry_run": dry_run})

        elif tgt == "windsurf":
            r = _merge_json_file(
                home / ".codeium" / "windsurf" / "mcp_config.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("ultra-memory", entry),
                dry_run=dry_run,
            )
            results.append({"target": "windsurf", "files": [r["path"]], "dry_run": dry_run})

        elif tgt == "vscode":
            r = _merge_json_file(
                ws / ".vscode" / "mcp.json",
                lambda d: d.setdefault("servers", {}).__setitem__("ultra-memory", {"type": "stdio", **entry}),
                dry_run=dry_run,
            )
            results.append({"target": "vscode", "files": [r["path"]], "dry_run": dry_run})

        elif tgt == "codex":
            r = _merge_json_file(
                home / ".codex" / "mcp.json",
                lambda d: d.setdefault("mcpServers", {}).__setitem__("ultra-memory", entry),
                dry_run=dry_run,
            )
            results.append({"target": "codex", "files": [r["path"]], "dry_run": dry_run})

    return results
