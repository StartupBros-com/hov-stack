# `hov-search`

Single-binary Rust search, recall, and inspection engine for coding-agent session archives (Claude Code, Codex, Antigravity, Cursor, Pi, Factory, Grok, OpenCode).

Built directly on top of the existing compressed zstd archive (`~/.local/share/session-archive`) and Tantivy lexical index (`~/.local/share/session-search-tantivy`), eliminating Python startup overhead and subprocess hops while preserving 100% drop-in compatibility with `session-index-tantivy`.

## Architecture

1. **Zero-copy Tantivy lexical + proximity engine (`src/index.rs`)**
   - Native `WithFreqsAndPositions` postings with exact `fmt3` word-order proximity reranking (`compute_evidence`) and batched early-stop.
   - Fast-field `GroupTopCollector` and `GroupCountCollector` without touching stored documents during scoring.
   - Retained `IndexHandle` with `meta.json` mtime-based live reload for sub-20 ms resident queries.
2. **File-card BM25F fusion (`src/cards.rs`)**
   - Batched SQLite scoring over `file_cards` (1–2 queries instead of 120 sequential queries), weighted rank fusion (`fuse_indices`), and boilerplate-stripped titles/endings (including HoV Router `agy-adapter` handoff banners).
3. **Global search-echo suppression, mirror dedup & clean agent attribution (`src/db.rs`, `src/engine.rs`)**
   - Suppresses prior `hov-search` / `session-search` / `cass` command echoes across *all* sessions by default (`--include-echoes` to inspect them).
   - Collapses cross-agent HoV Router mirror sessions (`claude` <-> `antigravity` with matching workspace, clean title, and overlapping lifetimes) in `session` mode by default (`--include-mirrors` to show both).
   - Separates legacy imported origin agents (`cursor`, `grok`, `opencode`, `antigravity`) from `--agent claude`.
4. **In-process parallel `libzstd` + `memchr` evidence & linear-time redaction (`src/evidence.rs`, `src/redact.rs`)**
   - Uses `frame_offsets` seek checkpoints for O(1) archive seeks and parallel multi-threaded zstd line extraction in-process.
   - Linear-time Rust `regex` secret redaction (no catastrophic backtracking).
5. **Zero-copy `mmap` + AVX-VNNI/AVX2/NEON compact int8 card vectors (`src/vectors.rs`)**
   - Memory-maps `cards.vec` (`HOVVEC02`, quantized `i8`, storing provider, model, dim, and query instruction prefix) via `memmap2` with exact multi-threaded SIMD `dot_i8` + bounded min-heap top-K cosine scan + weighted Reciprocal Rank Fusion (default `k=30`, `sem_weight=0.35`), supporting both OpenAI-compatible `/v1/embeddings` (with persistent HTTP/TLS keep-alive pooling) and native Google Gemini (`RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY` + Matryoshka `--dim`).
   - Auto-enables hybrid retrieval once `cards.vec` covers >= 80% of `file_cards` and an embedding endpoint (`HOV_EMBED_ENDPOINT` or `~/.config/hov-search/endpoint`) is configured, with overlapped query embedding, `--lexical` opt-out, crash-safe zero-clone checkpointing, PID lockfile, and automatic 4s fail-open lexical fallback.
6. **Resident stdio & MCP server (`src/mcp.rs`)**
   - `hov-search serve --stdio` (JSON-lines RPC) and `hov-search serve --stdio --mcp` (standard MCP JSON-RPC 2.0 exposing `hov_search`, `hov_show`, `hov_sessions`, `hov_timeline`, `hov_stats`, `hov_status`).

## Usage

```bash
# Search past sessions (default: grouped by session, global echoes suppressed, redacted)
hov-search search "deadlock audit sqlite" --limit 5
hov-search search --agent claude --workspace hov-stack --days 7 "tantivy proximity" --json

# Hybrid lexical + card-vector RRF search (auto-enabled once cards.vec >= 80%; --lexical forces lexical-only)
hov-search search --hybrid "why did we switch away from cass"
hov-search search --lexical "HOVVEC02"

# Inspect context around a hit (O(1) seek via frame_offsets)
hov-search show <file>:<line> -C 3

# Add the completed reply to a main-thread Claude prompt or interim response.
# Sidechains (subagent transcripts) are not supported.
# No attributed reply (JSON: reply: []) on missing links, unsupported formats or an
# incomplete scan (up to 4096 lines and 16 MiB from the seek checkpoint). Later turns
# can still supersede this answer. The context window and search ranking do not change.
hov-search show <file>:<line> --reply -C 0

# Browse sessions, timeline, corpus stats, exports, health
hov-search sessions --limit 15
hov-search said "frozen data"          # only what the person typed into Claude Code
hov-search timeline --days 14
hov-search stats
hov-search export <session-id> --format markdown
hov-search status
hov-search doctor --json

# Resident MCP server (for Claude Code, Antigravity, Cursor, Codex)
hov-search serve --stdio --mcp

# Optional: build/update compact int8 card vectors (OpenAI-compatible local server OR Google Gemini API)
hov-search embed --endpoint http://127.0.0.1:8080/v1/embeddings --model local-embed
GEMINI_API_KEY=... hov-search embed --provider gemini --model gemini-embedding-2 --dim 1024
```

`embed` rewrites `cards.vec` only when cards changed. A new file stores at most 1,024 numbers a card, and later runs keep the length the file has. `--dim` with a smaller number cuts the stored vectors in place without calling the model; a larger one embeds every card again. An OpenAI-compatible server's key comes from `HOV_EMBED_API_KEY` or `~/.config/hov-search/key`.

## Build & Install

```bash
cd tools/hov-search
cargo clippy --all-targets -- -D warnings
cargo test
cargo build --release
install -m 755 target/release/hov-search ~/.local/bin/hov-search
```
