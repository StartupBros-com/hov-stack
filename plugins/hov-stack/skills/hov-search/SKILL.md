---
name: hov-search
description: >-
  Search past coding-agent sessions with hov-search across Claude, Codex, Antigravity, Cursor,
  Pi, OMP, Factory, Grok, and OpenCode. Use when recalling prior fixes, decisions, prompts, or
  work by keywords or meaning, finding what the person themselves said, asked for or approved,
  inspecting transcript lines around a hit, browsing recent sessions or timelines, or checking
  session-index health.
---

# hov-search — session archive search & recall

Single-binary hybrid search engine over the local compressed session archive (`~/.local/share/session-archive`) and Tantivy + int8 card-vector index (`~/.local/share/session-search-tantivy`). Run `hov-search --help` or `hov-search <subcommand> --help` for the full flag list; this skill covers the defaults and workflow.

## Workflow

1. **Search first** (returns one ranked hit per distinct session with title and excerpt):

```bash
hov-search search "supabase RLS policy errors" --limit 5
hov-search search --agent claude --workspace my-repo --days 14 "webhook signature" --json
```

2. **Inspect around a hit** using the `ref` (`<file>:<line>`) returned by `search`:

```bash
hov-search show <file>:<line> -C 4
hov-search export <session-id> --format markdown --max-lines 400
```

3. **Find what the person said** when the question is about their own words (a decision, an approval, a preference). `search` ranks instructions to helpers and compaction summaries, which quote people second-hand; `said` reads only what was typed into Claude Code, messages sent mid-turn included, newest first:

```bash
hov-search said "frozen data"                 # every word, or the closest messages
hov-search said --days 2 --workspace my-repo  # everything typed lately
```

Prompts another program typed into a terminal session are in there too, so check that a message reads like the person before you lean on it. A message repeated in a session is shown once, at its latest time. Pasted text shows only as `[Pasted text #1]`; `search` finds the words inside it.

Prefer `hov-search show` over reading compressed archive files directly — `show` uses `frame_offsets` for O(1) seeks and applies secret redaction automatically.

## Retrieval modes & defaults

- **Auto-hybrid (default):** When `cards.vec` covers at least 80% of indexed cards and an embedding endpoint (`HOV_EMBED_ENDPOINT` or `~/.config/hov-search/endpoint`) or, for vectors made by Google, its key is configured, `search` fuses Tantivy proximity + file-card BM25F with dense int8 card vectors (`RRF k=30, sem_weight=0.35`) and falls back to lexical if the model does not answer in 4 s, which the `note` line (`mode_note` in JSON) says.
- **`--lexical`:** Forces pure local Tantivy + file-card search (zero network calls; best for exact error strings, symbol names, or offline runs).
- **`--semantic`:** Pure dense card-vector search when you remember what a session was about but none of the exact words.
- **Built-in noise suppression (on by default):**
  - Prior search-command echoes (`hov-search`, `session-search`, `cass`) are suppressed globally across all sessions; pass `--include-echoes` only when auditing search history.
  - Cross-agent router mirror sessions (e.g. mirrored `claude` / `antigravity` transcripts sharing workspace, title, and overlapping lifetimes) collapse to the top-ranked hit in `session` mode; pass `--include-mirrors` to see both.
  - Secrets are redacted by default.
- **Dates:** `--days`, `--since` and `--until` go by when each message was written, and a message hit shows that time. In JSON it is `time`. A line with no date takes the time of the dated line before it; `time` is absent when there is none, or when the hit is a whole transcript. `last_active` is the whole session's last message. A hit found only by meaning names no message, so under a date filter its whole transcript has to be inside the window.
- **Compact agent output:** Pass `--json --fields minimal` or `--json --fields summary` when scanning many hits to keep output small.

## Browse, diagnose, and resident mode

```bash
hov-search sessions --workspace my-repo --limit 15   # list recent sessions with clean titles
hov-search timeline --days 14                        # day-by-day activity across agents
hov-search stats                                     # corpus counts by agent & workspace
hov-search doctor --json                             # read-only health across archive, DB, Tantivy, vectors
hov-search serve --stdio --mcp                       # resident MCP server (sub-10 ms warm queries)
```

## Interpreting misses

Claude Code, Codex, Antigravity and OMP sessions keep arriving. Cursor, Grok and OpenCode sessions come only from older imported history (`hov-search sessions --agent grok` shows the newest), so a recent one will not be found.

Check the response's `mode` and `retried_as` fields before concluding a session does not exist. If a strict multi-term phrase misses, retry with `--lexical` on a single distinctive identifier (filename, error code, PR number) or `--semantic` with a plain-language description, and check `hov-search status` if recent sessions appear absent.
