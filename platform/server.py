#!/usr/bin/env python3
"""ultra-memory v5.3 Universal HTTP REST & MCP Platform Server.

Exposes all 11 v5.3 cognitive memory tools over:
  - `GET  /health`            : Service & SQLite engine health check
  - `GET  /tools`             : List all 11 v5.3 tools (plus OpenAI/Anthropic formats)
  - `POST /tools/{tool_name}` : Invoke any v5.3 tool (or legacy v4 compatibility shim)
  - `POST /mcp`               : Standard MCP Streamable HTTP JSON-RPC 2.0 endpoint

Runs in-process on `MemoryEngine` + `ThreadingHTTPServer` (sub-millisecond latency,
zero child subprocess overhead, optional Bearer Token authentication).
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

# Ensure repo root is importable when executed as `python3 platform/server.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from ultra_memory import __version__
from ultra_memory.engine import MemoryEngine
from ultra_memory.integrations import UltraMemoryToolkit
from ultra_memory.mcp_server import MCPHandler, TOOLS


def create_platform_server(
    host: str = "127.0.0.1",
    port: int = 3200,
    *,
    engine: MemoryEngine | None = None,
    bearer_token: str | None = None,
) -> ThreadingHTTPServer:
    """Create a thread-safe REST + MCP HTTP server backed by v5.3 MemoryEngine."""
    eng = engine or MemoryEngine(default_agent="platform-rest")
    mcp = MCPHandler(eng)
    expected_token = (
        bearer_token if bearer_token is not None else os.environ.get("ULTRA_MEMORY_TOKEN", "").strip()
    )

    def _invoke_tool(tool_name: str, body: dict[str, Any]) -> tuple[bool, Any]:
        # Native v5.3 tools
        v5_names = {t["name"] for t in TOOLS}
        if tool_name in v5_names:
            res = mcp._call_tool(tool_name, body)
            is_err = bool(res.get("isError", False))
            text = res.get("content", [{}])[0].get("text", "")
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = text
            return (not is_err), parsed

        # Backward-compatible legacy v4 REST tool shims -> routed cleanly to v5.3 SQLite
        scope = body.get("scope") or (f"project:{body['session_id']}" if body.get("session_id") else None)
        if tool_name == "memory_init":
            proj = body.get("project", "default")
            eff_scope = scope or f"project:{proj}"
            brief = eng.build_context_brief(scope=eff_scope)
            return True, {"session_id": f"sess_{proj}", "scope": eff_scope, "context": brief}

        if tool_name in ("memory_status", "memory_restore"):
            return True, eng.store.stats(scope=scope)

        if tool_name == "memory_log":
            summary = str(body.get("summary", "")).strip()
            if not summary:
                return False, "Missing summary"
            op_map = {
                "decision": "decision",
                "error": "lesson",
                "user_instruction": "preference",
                "milestone": "episode",
            }
            kind = op_map.get(str(body.get("op_type", "")), "fact")
            return True, eng.remember(summary, kind=kind, tags=body.get("tags"), scope=scope)

        if tool_name == "memory_summarize":
            text = str(body.get("text") or body.get("summary") or "")
            if text:
                return True, eng.consolidate(text, scope=scope)
            return True, {"brief": eng.build_context_brief(scope=scope)}

        if tool_name == "memory_entities":
            edges = eng.graph.query_as_of(
                scope=eng.resolve_scope(scope=scope),
                entity=body.get("query") or None,
                limit=int(body.get("top_k", 20)),
            )
            return True, edges

        return False, f"Unknown tool: {tool_name}"

    class _PlatformHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _check_auth(self) -> bool:
            if not expected_token:
                return True
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                return False
            provided = auth[len("Bearer ") :].strip()
            return hmac.compare_digest(provided, expected_token)

        def _send_json(self, payload: Any, status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/health":
                st = eng.store.stats()
                self._send_json(
                    {
                        "status": "ok",
                        "version": __version__,
                        "active_memories": st["active"],
                        "scopes": len(st["scopes"]),
                        "sqlite_vec_enabled": st["sqlite_vec_enabled"],
                    }
                )
                return

            if not self._check_auth():
                self._send_json({"success": False, "error": "Unauthorized"}, status=401)
                return

            if parsed.path == "/tools":
                fmt = qs.get("format", ["mcp"])[0]
                if fmt == "openai":
                    self._send_json({"tools": UltraMemoryToolkit.as_openai_tools()})
                elif fmt == "anthropic":
                    self._send_json({"tools": UltraMemoryToolkit.as_anthropic_tools()})
                else:
                    self._send_json({"tools": TOOLS})
                return

            if parsed.path == "/session/current":
                scope = eng.resolve_scope()
                self._send_json({"scope": scope, "stats": eng.store.stats(scope=scope)})
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_auth():
                self._send_json({"success": False, "error": "Unauthorized"}, status=401)
                return

            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore") if length > 0 else "{}"

            try:
                body = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError as exc:
                self._send_json({"success": False, "error": f"Invalid JSON: {exc}"}, status=400)
                return

            if parsed.path == "/mcp":
                resp = mcp.handle_request(body)
                if resp is None:
                    self.send_response(202)
                    self.end_headers()
                    return
                self._send_json(resp, status=200)
                return

            if parsed.path.startswith("/tools/"):
                tool_name = parsed.path[len("/tools/") :].strip("/")
                ok, result = _invoke_tool(tool_name, body if isinstance(body, dict) else {})
                if ok:
                    self._send_json({"success": True, "tool": tool_name, "output": result}, status=200)
                else:
                    status = 404 if str(result).startswith("Unknown tool:") else 400
                    self._send_json({"success": False, "tool": tool_name, "error": result}, status=status)
                return

            self._send_json({"error": "Not found"}, status=404)

    return ThreadingHTTPServer((host, port), _PlatformHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="ultra-memory v5.3 HTTP REST & MCP Platform Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3200)
    parser.add_argument("--db", help="Optional custom SQLite DB path")
    parser.add_argument("--token", help="Optional Bearer token (or ULTRA_MEMORY_TOKEN)")
    args = parser.parse_args()

    engine = MemoryEngine(db_path=args.db, default_agent="platform-rest")
    server = create_platform_server(host=args.host, port=args.port, engine=engine, bearer_token=args.token)
    print(f"[ultra-memory] Platform REST + MCP Server v{__version__} listening on http://{args.host}:{args.port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.close()


if __name__ == "__main__":
    main()
