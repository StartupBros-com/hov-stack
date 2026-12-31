# `hov-search`

Single-binary Rust search, recall, and inspection engine for coding-agent session archives (Claude Code, Codex, Antigravity, Cursor, Pi, Factory, Grok, OpenCode).

Built directly on top of the existing compressed zstd archive (`~/.local/share/session-archive`) and Tantivy lexical index (`~/.local/share/session-search-tantivy`). `scripts/session-search.py index` keeps the index up to date through this program.

## Architecture

1. **Zero-copy Tantivy lexical + proximity engine (`src/index.rs`)**
   - Native `WithFreqsAndPositions` postings with word-order proximity reranking (`compute_evidence`) and batched early-stop.
   - Fast-field `GroupTopCollector` without touching stored documents during scoring.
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
   - Auto-enables hybrid retrieval once `cards.vec` covers >= 80% of `file_cards` and an embedding endpoint (`HOV_EMBED_ENDPOINT` or `~/.config/hov-search/endpoint`) or, for vectors made by Google, its key is configured, with overlapped query embedding, `--lexical` opt-out, crash-safe zero-clone checkpointing, PID lockfile, and automatic 4s fail-open lexical fallback.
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

# Optional: match by meaning too (see below)
hov-search embed
```

## Matching by meaning (optional)

Word search needs none of this. With an embedding model, `search` also finds sessions that say the same thing in other words. `embed` turns a short card of each session (its folder, first request, a few follow-ups and how it ended, about 1,400 characters, with credentials masked) into numbers and stores them in `cards.vec`. Search uses them once 80% of the sessions have them. `session-search.timer` keeps them up to date.

**A model on this computer or your network** (any server with an OpenAI-compatible `/v1/embeddings`). With [Ollama](https://ollama.com/download):

```bash
ollama pull qwen3-embedding:0.6b
mkdir -p ~/.config/hov-search
echo http://127.0.0.1:11434/v1/embeddings > ~/.config/hov-search/endpoint
hov-search embed --model qwen3-embedding:0.6b
```

Without a graphics card or an Apple chip this is slow at first: a busy laptop (Intel i7-12700H) did about 10 sessions a minute. `embed` saves as it goes, so a run that stops is continued by the next one. Later runs keep the model the file was built with. If the server needs a key, it comes from `HOV_EMBED_API_KEY` or `~/.config/hov-search/key`.

**Google**, when this computer cannot run a model. Save a Gemini API key as the only line of `~/.config/hov-search/gemini-key` (`chmod 600`), then run `hov-search embed`. Google then receives the card of every session and the words of every search. It charges by the amount of text; a few thousand sessions should come to well under a dollar. Without the file, `GEMINI_API_KEY=... hov-search embed --provider gemini` builds them by hand, and later runs and searches use that variable only because the vectors are Google's: on its own it never makes `embed` use Google. While an `endpoint` file is there, `embed` uses that server and not Google, unless you ask with `--provider gemini`.

To change the model, run `embed` with the new one until it is done, however many runs that takes; for the scheduled updates, name it in `HOV_EMBED_MODEL`. The old file stays in use until then, and a search always asks the model its file was made with, so keep the old model on the server until the new one has taken over. If it was made by Google, the words you search for keep going there; if it was made by a local server whose `endpoint` file you removed, search matches words only.

Behind a LiteLLM gateway, name the gateway's own name for the model (`embed --model local-embed`). The gateway says which model answered, and that is kept with the vectors: `status` shows `local-embed (bge-m3)`. When the gateway starts serving another model under that name, there is nothing to change here. Search matches words only, and says so, until `embed` has made every card's numbers again; the scheduled updates start on that by themselves, and running `hov-search embed` by hand does it in one go. Moving from a server to a gateway that serves the same model costs nothing; to move back, ask the server for the model itself (`embed --model bge-m3`). A server that does not say which model answered is taken at its word only while the stored vectors do not name theirs, or when you ask for that model by its own name.

To go back to words only, delete `~/.config/hov-search/endpoint` or `gemini-key`, and `cards.vec` and `cards.vec.next` in the index folder.

`embed` rewrites `cards.vec` only when cards changed. A new file stores at most 1,024 numbers a card, and later runs keep the length the file has. `--dim` with a smaller number cuts the stored vectors in place without calling the model; a larger one embeds every card again.

## Build & Install

```bash
cd tools/hov-search
cargo clippy --all-targets -- -D warnings
cargo test
cargo build --release
install -m 755 target/release/hov-search ~/.local/bin/hov-search
```
