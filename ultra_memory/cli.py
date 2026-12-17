"""Command-line interface for ultra-memory v5."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .engine import MemoryEngine
from .hooks import handle_hook, should_run_async
from .mcp_server import run_http, run_stdio
from .store import MEMORY_KINDS
from .web_ui import run_ui


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ultra-memory",
        description="Cross-Agent Local Cognitive Memory System (v5 — SQLite FTS5 + MCP)",
    )
    parser.add_argument("--version", action="version", version=f"ultra-memory {__version__}")
    parser.add_argument("--db", help="Optional custom SQLite DB path")

    sub = parser.add_subparsers(dest="command")

    # mcp (default stdio or --http)
    p_mcp = sub.add_parser("mcp", help="Run MCP server (stdio by default, or --http)")
    p_mcp.add_argument("--http", action="store_true", help="Run Streamable HTTP MCP server")
    p_mcp.add_argument("--host", default="127.0.0.1")
    p_mcp.add_argument("--port", type=int, default=3200)

    # remember
    p_rem = sub.add_parser("remember", help="Store a memory")
    p_rem.add_argument("content", help="Memory content")
    p_rem.add_argument("--title", help="Optional short title")
    p_rem.add_argument("--kind", choices=MEMORY_KINDS, default="fact")
    p_rem.add_argument("--tags", default="", help="Comma-separated tags")
    p_rem.add_argument("--scope", help="Optional scope (auto-detected from Git if omitted)")

    # recall
    p_rec = sub.add_parser("recall", help="Search memories")
    p_rec.add_argument("query", help="Search query")
    p_rec.add_argument("--top-k", type=int, default=8)
    p_rec.add_argument("--kind", choices=MEMORY_KINDS)
    p_rec.add_argument("--scope", help="Optional scope")

    # context
    p_ctx = sub.add_parser("context", help="Print high-signal project memory brief")
    p_ctx.add_argument("--scope", help="Optional scope")
    p_ctx.add_argument("--max-items", type=int, default=12)

    # export-md & sync-md
    p_md = sub.add_parser("export-md", help="Export auditable Markdown snapshot for current scope")
    p_md.add_argument("--output", default=".ultra-memory.md", help="Output Markdown path")
    p_md.add_argument("--scope", help="Optional scope")

    p_imp = sub.add_parser("import-md", help="Import human-edited Markdown back into SQLite")
    p_imp.add_argument("--input", default=".ultra-memory.md", help="Input Markdown path")
    p_imp.add_argument("--scope", help="Optional scope")

    # ui
    p_ui = sub.add_parser("ui", help="Launch local Web Dashboard")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=3210)

    # hook
    p_hook = sub.add_parser("hook", help="Handle Agent lifecycle hook event")
    p_hook.add_argument("event", choices=["session-start", "pre-compact", "stop", "post-tool"])
    p_hook.add_argument("--sync", action="store_true", help="Force synchronous execution")

    # migrate
    p_mig = sub.add_parser("migrate", help="Migrate legacy v4 JSONL memories into SQLite")
    p_mig.add_argument("--legacy-home", help="Path to legacy ~/.ultra-memory directory")

    # stats
    p_st = sub.add_parser("stats", help="Show memory statistics")
    p_st.add_argument("--scope", help="Optional scope filter")

    # gc
    p_gc = sub.add_parser("gc", help="Garbage-collect old peripheral memories")
    p_gc.add_argument("--days", type=int, default=90)
    p_gc.add_argument("--apply", action="store_true", help="Actually delete (default is dry-run)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Default to MCP stdio server when invoked with no subcommand
    if not args.command:
        run_stdio(MemoryEngine(db_path=args.db, default_agent="mcp"))
        return 0

    engine = MemoryEngine(db_path=args.db, default_agent="cli")
    try:
        if args.command == "mcp":
            if args.http:
                run_http(host=args.host, port=args.port, engine=engine)
            else:
                run_stdio(engine=engine)
            return 0

        if args.command == "remember":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()]
            res = engine.remember(
                args.content,
                title=args.title,
                kind=args.kind,
                tags=tags,
                scope=args.scope,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.command == "recall":
            hits = engine.recall(args.query, top_k=args.top_k, kind=args.kind, scope=args.scope)
            print(json.dumps([h.to_dict() for h in hits], ensure_ascii=False, indent=2))
            return 0

        if args.command == "context":
            print(engine.build_context_brief(scope=args.scope, max_items=args.max_items))
            return 0

        if args.command == "export-md":
            out = engine.export_markdown(args.output, scope=args.scope)
            print(f"[ultra-memory] Exported Markdown snapshot to {out}")
            return 0

        if args.command == "import-md":
            res = engine.import_markdown(args.input, scope=args.scope)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.command == "ui":
            run_ui(host=args.host, port=args.port, engine=engine)
            return 0

        if args.command == "hook":
            use_async = should_run_async(args.event, force_sync=getattr(args, "sync", False))
            out = handle_hook(args.event, engine=None if use_async else engine, async_mode=use_async, db_path=args.db)
            if out:
                print(out)
            return 0

        if args.command == "migrate":
            legacy_dir = Path(args.legacy_home) if args.legacy_home else None
            counts = engine.store.migrate_from_legacy(legacy_dir)
            print(json.dumps(counts, ensure_ascii=False, indent=2))
            return 0

        if args.command == "stats":
            print(json.dumps(engine.store.stats(scope=args.scope), ensure_ascii=False, indent=2))
            return 0

        if args.command == "gc":
            res = engine.store.gc(days=args.days, dry_run=not args.apply)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    finally:
        engine.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
