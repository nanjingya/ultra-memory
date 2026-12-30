"""Command-line interface for ultra-memory v5.1."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .engine import MemoryEngine
from .hooks import handle_hook, should_run_async
from .installer import SUPPORTED_TARGETS, install_agent_configs
from .mcp_server import run_http, run_stdio
from .store import MEMORY_KINDS
from .sync import sync_bidirectional_dir, sync_export_file, sync_import_file
from .web_ui import run_ui


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ultra-memory",
        description="Cross-Agent Local Cognitive Memory System (v5.1 — SQLite FTS5 + Temporal Graph + MCP)",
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

    # update
    p_upd = sub.add_parser("update", help="Update an existing memory by ID")
    p_upd.add_argument("id", help="Memory record ID")
    p_upd.add_argument("--title", help="Updated title")
    p_upd.add_argument("--content", help="Updated content")
    p_upd.add_argument("--kind", choices=MEMORY_KINDS)
    p_upd.add_argument("--tags", help="Comma-separated tags")

    # forget
    p_fgt = sub.add_parser("forget", help="Delete a memory by ID (cascades to graph edges)")
    p_fgt.add_argument("id", help="Memory record ID")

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
    p_ctx.add_argument("--token-budget", type=int, default=1200)

    # profile
    p_prof = sub.add_parser("profile", help="Get or set user/project preferences")
    p_prof.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"), help="Set a preference key/value")
    p_prof.add_argument("--scope", help="Optional scope (global by default for --set)")

    # graph
    p_graph = sub.add_parser("graph", help="Query & reason over bi-temporal & causal knowledge graph")
    p_graph.add_argument("--mode", choices=["edges", "path", "causes", "timeline", "alias"], default="edges")
    p_graph.add_argument("--entity", help="Entity name (or alias when --mode=alias)")
    p_graph.add_argument("--target", help="Target entity (for --mode=path) or canonical name (for --mode=alias)")
    p_graph.add_argument("--as-of", type=float, help="Point-in-time system Unix timestamp")
    p_graph.add_argument("--event-as-of", type=float, help="Point-in-time real-world event Unix timestamp")
    p_graph.add_argument("--edge-type", choices=["relation", "causal"], help="Filter by edge type")
    p_graph.add_argument("--scope", help="Optional scope")
    p_graph.add_argument("--limit", type=int, default=30)

    # sync (CRDT / LWW multi-device sync)
    p_sync = sub.add_parser("sync", help="Conflict-free multi-device & team sync (Git / Cloud folder / encrypted bundle)")
    p_sync.add_argument("--dir", help="Shared directory for bidirectional pull-merge-push sync")
    p_sync.add_argument("--export-file", help="Export sync bundle to file path")
    p_sync.add_argument("--import-file", help="Import and CRDT-merge sync bundle from file path")
    p_sync.add_argument("--passphrase", help="Optional encryption passphrase (defaults to ULTRA_MEMORY_SYNC_KEY)")
    p_sync.add_argument("--scope", help="Optional scope filter")

    # install (1-command onboarding for Claude Code / Cursor / Windsurf / VS Code / Codex)
    p_inst = sub.add_parser("install", help="Auto-configure ultra-memory MCP & hooks for AI coding agents")
    p_inst.add_argument("--target", choices=SUPPORTED_TARGETS, default="all")
    p_inst.add_argument("--dry-run", action="store_true", help="Preview config changes without writing files")

    # compile-rules
    p_rules = sub.add_parser("compile-rules", help="Compile procedural rules and optionally inject into AGENTS.md/CLAUDE.md")
    p_rules.add_argument("--target", help="Target Markdown file to inject/update managed block (e.g. AGENTS.md)")
    p_rules.add_argument("--scope", help="Optional scope")
    p_rules.add_argument("--max-rules", type=int, default=20)

    # reindex
    p_reidx = sub.add_parser("reindex", help="Rebuild embeddings and FTS5 index for all active memories")
    p_reidx.add_argument("--scope", help="Optional scope filter")

    # export-md & import-md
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

    # scorecard (1-command live platform benchmark & 10-dimension competitor comparison)
    p_sc = sub.add_parser("scorecard", help="Run live platform benchmarks & 10-dimension competitor scorecard")
    p_sc.add_argument("--locomo", help="Optional path to official locomo10.json")
    p_sc.add_argument("--json", action="store_true", help="Output raw JSON")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # Fast path for install, scorecard & async hooks: avoid opening default SQLite unnecessarily
    if args.command == "install":
        res = install_agent_configs(target=args.target, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "scorecard":
        from benchmarks.scorecard import main as scorecard_main

        sc_argv: list[str] = []
        if args.locomo:
            sc_argv.extend(["--locomo", args.locomo])
        if args.json:
            sc_argv.append("--json")
        return scorecard_main(sc_argv)

    if args.command == "hook":
        use_async = should_run_async(args.event, force_sync=getattr(args, "sync", False))
        if use_async:
            out = handle_hook(args.event, engine=None, async_mode=True, db_path=args.db)
            if out:
                print(out)
            return 0

    default_agent = "mcp" if (not args.command or args.command == "mcp") else "cli"
    engine = MemoryEngine(db_path=args.db, default_agent=default_agent)
    try:
        if not args.command:
            run_stdio(engine=engine)
            return 0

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

        if args.command == "update":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags is not None else None
            res = engine.update_memory(
                args.id,
                title=args.title,
                content=args.content,
                kind=args.kind,
                tags=tags,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.command == "forget":
            deleted = engine.store.delete(args.id)
            print(json.dumps({"id": args.id, "deleted": deleted}, ensure_ascii=False, indent=2))
            return 0

        if args.command == "recall":
            hits = engine.recall(args.query, top_k=args.top_k, kind=args.kind, scope=args.scope)
            print(json.dumps([h.to_dict() for h in hits], ensure_ascii=False, indent=2))
            return 0

        if args.command == "context":
            print(
                engine.build_context_brief(
                    scope=args.scope,
                    max_items=args.max_items,
                    token_budget=args.token_budget,
                )
            )
            return 0

        if args.command == "profile":
            if args.set:
                res = engine.set_profile(args.set[0], args.set[1], scope=args.scope)
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(json.dumps(engine.get_profile(scope=args.scope), ensure_ascii=False, indent=2))
            return 0

        if args.command == "graph":
            resolved = engine.resolve_scope(scope=args.scope)
            if args.mode == "path":
                out_g: object = engine.graph.find_path(resolved, args.entity or "", args.target or "")
            elif args.mode == "causes":
                out_g = engine.graph.trace_causes(resolved, args.entity or "")
            elif args.mode == "timeline":
                out_g = engine.graph.entity_timeline(resolved, args.entity or "", limit=args.limit)
            elif args.mode == "alias":
                out_g = engine.graph.register_alias(resolved, args.entity or "", args.target or "")
            else:
                out_g = engine.graph.query_as_of(
                    scope=resolved,
                    entity=args.entity,
                    as_of=args.as_of,
                    event_as_of=args.event_as_of,
                    edge_type=args.edge_type,
                    limit=args.limit,
                )
            print(json.dumps(out_g, ensure_ascii=False, indent=2))
            return 0

        if args.command == "sync":
            pw = args.passphrase or os.environ.get("ULTRA_MEMORY_SYNC_KEY", "").strip() or None
            if args.export_file:
                res_s = sync_export_file(engine, args.export_file, scope=args.scope, passphrase=pw)
            elif args.import_file:
                res_s = sync_import_file(engine, args.import_file, passphrase=pw)
            else:
                sync_dir = args.dir or str(Path.home() / ".ultra-memory" / "sync")
                res_s = sync_bidirectional_dir(engine, sync_dir, scope=args.scope, passphrase=pw)
            print(json.dumps(res_s, ensure_ascii=False, indent=2))
            return 0

        if args.command == "compile-rules":
            res = engine.compile_rules(
                scope=args.scope,
                target_file=args.target,
                max_rules=args.max_rules,
            )
            if args.target:
                print(json.dumps({k: v for k, v in res.items() if k != "markdown"}, ensure_ascii=False, indent=2))
            else:
                print(res["markdown"])
            return 0

        if args.command == "reindex":
            print(json.dumps(engine.reindex(scope=args.scope), ensure_ascii=False, indent=2))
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
            out = handle_hook(args.event, engine=engine, async_mode=False, db_path=args.db)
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
