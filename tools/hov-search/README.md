# `hov-search`

Single-binary Rust search, recall, and inspection engine for coding-agent session archives (Claude Code, Codex, Antigravity, Cursor, Pi, Factory, Grok, OpenCode).

Built directly on top of the existing compressed zstd archive (`~/.local/share/session-archive`) and Tantivy lexical index (`~/.local/share/session-search-tantivy`), eliminating Python startup overhead and subprocess hops while preserving 100% drop-in compatibility with `session-index-tantivy`.

## Architecture

1. **Zero-copy Tantivy lexical + proximity engine (`src/index.rs`)**
   - Native `WithFreqsAndPositions` postings with exact `fmt3` word-order proximity reranking (`compute_evidence`) and batched early-stop.
   - Fast-field `GroupTopCollector` and `GroupCountCollector` without touching stored documents during scoring.
   - Retained `IndexHandle` with `meta.json` mtime-based live reload for sub-20 ms resident queries.
2. **File-card BM25F fusion (`src/cards.rs`)**
   - Batched SQLite scoring over `file_cards` (1–2 queries instead of 120 sequential queries), weighted rank fusion (`fuse_indices`), and boilerplate-stripped titles/endings.
3. **Global search-echo suppression & clean agent attribution (`src/db.rs`, `src/engine.rs`)**
   - Suppresses prior `session-search` / `cass` command echoes across *all* sessions by default (`--include-echoes` to inspect them).
   - Separates legacy imported origin agents (`cursor`, `grok`, `opencode`, `antigravity`) from `--agent claude`.
4. **In-process parallel `libzstd` + `memchr` evidence & linear-time redaction (`src/evidence.rs`, `src/redact.rs`)**
   - Uses `frame_offsets` seek checkpoints for O(1) archive seeks and parallel multi-threaded zstd line extraction in-process.
   - Linear-time Rust `regex` secret redaction (no catastrophic backtracking).
5. **Compact int8 card-level semantic vectors (`src/vectors.rs`)**
   - Optional `cards.vec` (`HOVVEC01`, ~1 KiB/card quantized `i8`) for exact multi-threaded cosine scan (<5 ms across 122k cards) + Reciprocal Rank Fusion (`--hybrid`), with automatic offline lexical fallback.
6. **Resident stdio & MCP server (`src/mcp.rs`)**
   - `hov-search serve --stdio` (JSON-lines RPC) and `hov-search serve --stdio --mcp` (standard MCP JSON-RPC 2.0 exposing `hov_search`, `hov_show`, `hov_sessions`, `hov_timeline`, `hov_stats`, `hov_status`).

## Usage

```bash
# Search past sessions (default: grouped by session, global echoes suppressed, redacted)
hov-search search "deadlock audit sqlite" --limit 5
hov-search search --agent claude --workspace hov-stack --days 7 "tantivy proximity" --json

# Hybrid lexical + card-vector RRF search (falls back cleanly to lexical+cards if offline)
hov-search search --hybrid "why did we switch away from cass"

# Inspect context around a hit (O(1) seek via frame_offsets)
hov-search show <file>:<line> -C 3

# Browse sessions, timeline, corpus stats, exports, health
hov-search sessions --limit 15
hov-search timeline --days 14
hov-search stats
hov-search export <session-id> --format markdown
hov-search status
hov-search doctor --json

# Resident MCP server (for Claude Code, Antigravity, Cursor, Codex)
hov-search serve --stdio --mcp

# Optional: build/update compact int8 card vectors against an OpenAI-compatible /v1/embeddings server
hov-search embed --endpoint http://127.0.0.1:8080/v1/embeddings --model Qwen/Qwen3-Embedding-4B
```

## Build & Install

```bash
cd tools/hov-search
cargo clippy --all-targets -- -D warnings
cargo test
cargo build --release
install -m 755 target/release/hov-search ~/.local/bin/hov-search
```
