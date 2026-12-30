# Changelog

All notable changes to `ultra-memory` are documented here.

## [5.3.0] - 2026-12-30

### Added
- **Bilingual Semantic Concept Expansion, PRF & MMR Diversity (`ultra_memory/semantics.py`, `ultra_memory/engine.py`, `ultra_memory/store.py`)**: Bridges zero-overlap cross-word and cross-language queries offline (e.g. `"内存型键值存储"` -> `"Redis"`), adds Pseudo-Relevance Feedback (`use_prf`), Maximal Marginal Relevance (`mmr_lambda`), Episodic Neighbor Linking (`prev_id`/`next_id`), Batch Embedding API (`get_embeddings_batch`), and 50x faster NumPy BLAS matrix cosine search. Boosted official **LoCoMo** zero-LLM Evidence Recall to **`63.54%` @5 / `70.90%` @10 / `77.08%` @20** (Single-hop **`80.38%` @20**, Temporal **`71.34%` @5**) at **`3.52 ms`** P50 latency.
- **4-Timestamp Bi-Temporal & Causal Graph Reasoning (`ultra_memory/graph.py`)**: Added full real-world valid intervals (`[event_time, event_end_time)`), natural English/Chinese/ISO date & range parsing (`7 May 2023`, `from 2024-01-01 to 2025-06-01`), Entity Registry & Alias Canonicalization (`PG`/`Postgres` <-> `PostgreSQL`, custom aliases), BFS Shortest-Path discovery (`find_path`), Multi-Hop Causal Lineage (`trace_causes`), and Chronological Entity Timelines (`entity_timeline`).
- **CRDT Encrypted Multi-Device & Team Sync (`ultra_memory/sync.py`)**: Zero-cloud-lock-in LWW + Counter-Max + Tombstone bidirectional sync over any Git repo or Cloud Drive folder (`ultra-memory sync` & `memory_sync` MCP tool), with optional stdlib `PBKDF2-HMAC-SHA256` Encrypt-then-MAC authenticated encryption.
- **Ecosystem, 1-Command Agent Installer & Multi-Framework SDKs (`ultra_memory/installer.py`, `ultra_memory/integrations.py`, `server.json`, `smithery.yaml`, `Dockerfile`, `.github/workflows/release.yml`)**: Added `ultra-memory install --target all` (Claude Code, Cursor, Windsurf, VS Code, Codex), in-process OpenAI / Anthropic / LangChain / LangGraph SDKs, Official MCP Registry manifest, Smithery marketplace config, Docker HTTP container, and automated GitHub Release + PyPI Trusted Publishing pipeline.

## [5.2.0] - 2026-12-30

### Added
- **AST Symbol-Level Code-Drift Detection (`ultra_memory/drift.py`)**: Uses Python stdlib `ast` (and brace-balanced block extraction for TS/JS/Go/Rust) to hash individual referenced functions/classes (`file.py::symbol`), eliminating false-positive `STALE` alerts when unrelated functions or comments in the same file change.
- **Bi-Temporal & Causal Knowledge Graph (`ultra_memory/graph.py`)**: Smoothly migrates `graph_edges` with `event_time` (real-world occurrence timestamp) and `edge_type` (`relation` vs `causal`), supporting `event_as_of` queries and automatic causal extraction (`caused by`, `due to`, `根因是`, `导致`).
- **Procedural Memory Compiler (`ultra_memory/procedural.py`)**: Added `memory_compile_rules` MCP tool (now 10 tools total) and `ultra-memory compile-rules --target AGENTS.md` CLI to distill high-confidence preferences, decisions, and bug lessons into managed Markdown rule blocks while automatically excluding stale memories.
- **Dual-FTS5 Engine (Porter Word BM25 + Trigram CJK/Code) & Score-Preserving RRF (`ultra_memory/store.py`, `ultra_memory/engine.py`)**: Added `memories_fts_word` (`tokenize='porter unicode61'`) alongside trigram FTS5 and preserved normalized BM25 IDF magnitude in RRF fusion. Validated on the full official Snap Research **LoCoMo** dataset (1,536 Cat 1–4 QAs / 5,882 turns, zero external LLM/embedding cost): improved Evidence Recall@5 from `52.73%` to **`59.83%`** (`68.16%` @10, `74.87%` @20; Temporal `68.54%` @5), achieved **`98.98%`** token savings, and cut P50 latency **4.7x** from `17.76 ms` to **`3.78 ms`**.
- **LoCoMo & LongMemEval Standard Evaluator (`benchmarks/eval_public.py`)**: Native zero-leakage evaluator for official `locomo10.json` and `longmemeval_s.json` datasets.

### Fixed
- **False-Positive Conflict Superseding on Dated/Numbered Titles (`ultra_memory/engine.py`)**: Caught via `eval_public.py` — titles with different dates/numbers (e.g. `2026-01-10` vs `2026-01-12`) previously exceeded the 0.85 similarity threshold and wrongly superseded unrelated memories. Fixed via `_is_same_topic_title()`.
- **English Stopword Filtering & Plural Stemming (`ultra_memory/store.py`)**: Filtered noisy English question/stop words and added singular stem expansion (`events` -> `event`) for FTS5 retrieval.

## [5.1.0] - 2026-12-30

### Security
- **Web UI XSS Hardening**: Replaced raw HTML string interpolation with strict DOM `textContent` rendering, `esc()` escaping, and Content-Security-Policy header (`ultra_memory/web_ui.py`).
- **Code-Drift Path Traversal Fix**: Restricted file-hash extraction and drift checks to workspace-relative paths inside `cwd` (`ultra_memory/drift.py`).
- **Expanded Secret Redaction**: Added redaction for `sk-cp-*`/`sk-proj-*`, `npm_*`, `ghp_`/`github_pat_*`, `AKIA*`, `xoxb-*`, and `PRIVATE KEY` blocks (`ultra_memory/consolidator.py`).

### Added
- **In-Place Memory Update (`memory_update` MCP tool & `ultra-memory update` CLI)**: Update existing memories while preserving ID, access count, and refreshing embeddings/file hashes/graph edges.
- **Reindex Command (`ultra-memory reindex`)**: Rebuild embeddings and FTS5 indices across all active memories when switching embedding backends.
- **Native `sqlite-vec` Support**: Automatically loads `sqlite-vec` (`vec_distance_cosine`) when installed, with safe fallback to pure-Python cosine search.
- **Single-Trip LLM Enrichment & Async Write Mode**: Unified semantic conflict arbitration + graph triple extraction into one LLM call (`analyze_memory_llm`), with optional `ULTRA_MEMORY_ASYNC_WRITE=1` background execution.
- **Full CLI Parity**: Added `update`, `forget`, `profile`, `graph`, and `reindex` subcommands; added `PUT /api/update` and kind filtering in Web UI.

### Fixed
- **Lossless Two-Way Markdown Sync**: Fixed `import_markdown()` dropping indented multi-line body text and mixing backtick tags into content; now supports in-place updates via `mem_*` IDs.
- **Cascade Graph Edge Cleanup**: `delete()` and `gc()` now remove orphaned `graph_edges` rows associated with deleted memories.
- **Mixed CJK/English Short-Token Ranking**: Added short-token boosting, query coverage weighting, and neural-vs-hash dynamic RRF weights (benchmark MRR improved from `0.875` to `0.8889`).
- **Thread Safety**: Added `threading.RLock()` across `MemoryStore` and `TemporalGraph` and upgraded MCP HTTP + Web UI to `ThreadingHTTPServer`.
- **74% Smaller npm Package**: Cleaned v4 metadata and excluded `__pycache__` (tarball reduced from `168.2 kB` / 53 files to `44.2 kB` / 20 files).

## [5.0.0] - 2026-12-17

- Complete architecture rewrite from JSONL + Node-to-Python subprocesses to a persistent pure-Python SQLite WAL + FTS5 engine.
- Added Git auto-scope detection, 3-way RRF hybrid search (FTS5 + embeddings + 2-hop temporal knowledge graph with `as_of` point-in-time queries), Code-Drift `[STALE]` warnings, token-budget context packing, zero-config lifecycle hooks (`SessionStart` / `PreCompact` / `Stop` / `PostToolUse`), local Web Dashboard (`ultra-memory ui`), and legacy v4 JSONL migration (`ultra-memory migrate`).
