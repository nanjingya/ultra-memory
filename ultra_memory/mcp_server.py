"""Unified pure-Python MCP Server (stdio + Streamable HTTP) for ultra-memory v5.

Zero external dependencies: runs as a persistent process directly on top of
MemoryEngine + SQLite FTS5 (sub-10ms latency, no Node->Python subprocess spawning).
Supports MCP Tools and MCP Resources.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from . import __version__
from .engine import MemoryEngine
from .store import MEMORY_KINDS


PROTOCOL_VERSION = "2025-03-26"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "memory_remember",
        "description": (
            "Store a durable, high-signal memory (architecture decision, bug lesson, user preference, or project fact). "
            "Automatically detects project scope from Git/cwd, deduplicates, and resolves conflicts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Memory content to store"},
                "title": {"type": "string", "description": "Short title (<=80 chars, optional)"},
                "kind": {
                    "type": "string",
                    "enum": list(MEMORY_KINDS),
                    "default": "fact",
                    "description": "Memory category: decision, lesson, preference, fact, entity, episode",
                },
                "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional tags"},
                "scope": {"type": "string", "description": "Optional scope (auto-detected from Git repo if omitted)"},
                "source_agent": {"type": "string", "description": "Originating agent name (e.g. claude-code, cursor, codex)"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_recall",
        "description": (
            "Search memories using hybrid RRF (SQLite FTS5 + optional vector + Weibull decay + importance). "
            "Searches both current project scope and global scope by default."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query (Chinese or English)"},
                "top_k": {"type": "integer", "default": 8, "description": "Max results to return"},
                "kind": {"type": "string", "enum": list(MEMORY_KINDS), "description": "Optional filter by kind"},
                "scope": {"type": "string", "description": "Optional scope override"},
                "include_global": {"type": "boolean", "default": True, "description": "Include global memories"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_consolidate",
        "description": "Extract and store durable decisions, lessons, and preferences from a raw summary or transcript.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Raw conversation summary or notes"},
                "scope": {"type": "string", "description": "Optional scope override"},
                "source_agent": {"type": "string", "description": "Originating agent name"},
            },
            "required": ["text"],
        },
    },
    {
        "name": "memory_profile",
        "description": "Read or update user/project preferences (with automatic conflict tracking).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["get", "set"], "default": "get"},
                "key": {"type": "string", "description": "Preference key (required for action=set)"},
                "value": {"type": "string", "description": "Preference value (required for action=set)"},
                "scope": {"type": "string", "description": "Scope ('global' by default for set)"},
            },
        },
    },
    {
        "name": "memory_context",
        "description": "Get a concise, token-budget-aware Markdown brief of current project decisions, lessons, and preferences (with stale code-drift warnings).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "Optional scope override"},
                "max_items": {"type": "integer", "default": 12},
                "token_budget": {"type": "integer", "default": 1200, "description": "Maximum token budget for packed context"},
            },
        },
    },
    {
        "name": "memory_forget",
        "description": "Delete an outdated or incorrect memory by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Memory record ID (e.g. mem_xxxxxxxxxxxx)"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "memory_stats",
        "description": "Show memory statistics, active scopes, and storage path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string", "description": "Optional scope filter"},
            },
        },
    },
    {
        "name": "memory_graph_query",
        "description": (
            "Query the Temporal Knowledge Graph for entity relations, including optional "
            "point-in-time (`as_of` unix timestamp) historical state lookup."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string", "description": "Optional entity name filter"},
                "as_of": {"type": "number", "description": "Optional Unix timestamp for point-in-time query"},
                "scope": {"type": "string", "description": "Optional scope override"},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
]

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "memory://context/current",
        "name": "Current Project Memory Context",
        "description": "High-signal brief of core decisions, lessons, and preferences for the current workspace",
        "mimeType": "text/markdown",
    },
    {
        "uri": "memory://profile/current",
        "name": "Current User & Project Profile",
        "description": "Active key-value preferences for the current workspace",
        "mimeType": "application/json",
    },
]


class MCPHandler:
    """JSON-RPC 2.0 dispatcher for MCP Tools and Resources."""

    def __init__(self, engine: MemoryEngine | None = None):
        self.engine = engine or MemoryEngine(default_agent="mcp")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id and expect no response
        if req_id is None and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                return self._ok(
                    req_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": "ultra-memory", "version": __version__},
                    },
                )
            if method == "ping":
                return self._ok(req_id, {})
            if method == "tools/list":
                return self._ok(req_id, {"tools": TOOLS})
            if method == "tools/call":
                return self._ok(req_id, self._call_tool(params.get("name", ""), params.get("arguments") or {}))
            if method == "resources/list":
                return self._ok(req_id, {"resources": RESOURCES})
            if method == "resources/read":
                return self._ok(req_id, self._read_resource(params.get("uri", "")))

            return self._err(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return self._err(req_id, -32603, str(exc))

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "memory_remember":
            res = self.engine.remember(
                content=args["content"],
                title=args.get("title"),
                kind=args.get("kind", "fact"),
                tags=args.get("tags"),
                scope=args.get("scope"),
                source_agent=args.get("source_agent", "mcp"),
            )
            return self._text_result(json.dumps(res, ensure_ascii=False, indent=2))

        if name == "memory_recall":
            hits = self.engine.recall(
                query=args["query"],
                top_k=int(args.get("top_k", 8)),
                kind=args.get("kind"),
                scope=args.get("scope"),
                include_global=bool(args.get("include_global", True)),
            )
            payload = [h.to_dict() for h in hits]
            return self._text_result(json.dumps(payload, ensure_ascii=False, indent=2))

        if name == "memory_consolidate":
            res = self.engine.consolidate(
                raw_text=args["text"],
                scope=args.get("scope"),
                source_agent=args.get("source_agent", "mcp"),
            )
            return self._text_result(json.dumps({"extracted_count": len(res), "items": res}, ensure_ascii=False, indent=2))

        if name == "memory_profile":
            action = args.get("action", "get")
            if action == "set":
                res = self.engine.set_profile(args["key"], args["value"], scope=args.get("scope"))
                return self._text_result(json.dumps(res, ensure_ascii=False, indent=2))
            prof = self.engine.get_profile(scope=args.get("scope"))
            return self._text_result(json.dumps(prof, ensure_ascii=False, indent=2))

        if name == "memory_context":
            brief = self.engine.build_context_brief(
                scope=args.get("scope"),
                max_items=int(args.get("max_items", 12)),
                token_budget=int(args.get("token_budget", 1200)),
            )
            return self._text_result(brief)

        if name == "memory_forget":
            deleted = self.engine.store.delete(args["id"])
            return self._text_result(json.dumps({"id": args["id"], "deleted": deleted}))

        if name == "memory_stats":
            st = self.engine.store.stats(scope=args.get("scope"))
            return self._text_result(json.dumps(st, ensure_ascii=False, indent=2))

        if name == "memory_graph_query":
            resolved_scope = self.engine.resolve_scope(scope=args.get("scope"))
            edges = self.engine.graph.query_as_of(
                scope=resolved_scope,
                entity=args.get("entity"),
                as_of=args.get("as_of"),
                limit=int(args.get("limit", 30)),
            )
            return self._text_result(json.dumps(edges, ensure_ascii=False, indent=2))

        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "memory://context/current":
            text = self.engine.build_context_brief()
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]}
        if uri == "memory://profile/current":
            prof = self.engine.get_profile()
            return {
                "contents": [
                    {"uri": uri, "mimeType": "application/json", "text": json.dumps(prof, ensure_ascii=False, indent=2)}
                ]
            }
        raise ValueError(f"Unknown resource URI: {uri}")

    @staticmethod
    def _text_result(text: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}]}

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def run_stdio(engine: MemoryEngine | None = None) -> None:
    """Run MCP server over stdin/stdout (newline-delimited JSON-RPC)."""
    handler = MCPHandler(engine)
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            resp = handler._err(None, -32700, "Parse error")
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handler.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def run_http(host: str = "127.0.0.1", port: int = 3200, engine: MemoryEngine | None = None) -> None:
    """Run MCP Streamable HTTP server (POST /mcp, GET /health)."""
    handler = MCPHandler(engine)

    class _HTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                body = json.dumps({"status": "ok", "version": __version__}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path not in ("/mcp", "/"):
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="ignore")
            try:
                req = json.loads(raw)
                resp = handler.handle_request(req)
            except Exception as exc:
                resp = handler._err(None, -32700, str(exc))

            if resp is None:
                self.send_response(202)
                self.end_headers()
                return

            body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer((host, port), _HTTPHandler)
    print(f"[ultra-memory] MCP HTTP server listening on http://{host}:{port}/mcp", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
