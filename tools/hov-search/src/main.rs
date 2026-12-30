mod cards;
mod db;
mod doctor;
mod engine;
mod evidence;
mod index;
mod mcp;
mod query_parser;
mod redact;
mod said;
mod vectors;

use std::env;
use std::path::{Path, PathBuf};
use std::process;
use std::time::{SystemTime, UNIX_EPOCH};

use clap::{Parser, Subcommand};

use crate::db::{default_archive_dir, default_index_dir, format_utc_ts, parse_time_arg};
use crate::engine::{
    resolve_embed_api_key, resolve_embed_endpoint, EmbedRequest, SearchEngine, SearchRequest,
    SessionsRequest, ShowResponse,
};
use crate::index::upper_ops_only;
use crate::query_parser::explain_query;
use crate::vectors::EmbedProvider;

#[derive(Parser)]
#[command(
    name = "hov-search",
    version,
    about = "Frontier single-binary Rust search & recall engine for coding-agent sessions"
)]
struct Cli {
    /// Override index directory (default: $HOV_SEARCH_DIR / $SESSION_SEARCH_DIR / ~/.local/share/session-search-tantivy)
    #[arg(long, global = true)]
    index_dir: Option<PathBuf>,

    /// Override session archive directory (default: $HOV_ARCHIVE_DIR / $SESSION_ARCHIVE_DIR / ~/.local/share/session-archive)
    #[arg(long, global = true)]
    archive_dir: Option<PathBuf>,

    #[command(subcommand)]
    command: Commands,
}

#[derive(clap::Args)]
struct SearchArgs {
    /// Search query (supports phrases "...", AND/OR/NOT, prefix wildcards auth*)
    #[arg(required = true, num_args = 1..)]
    query: Vec<String>,

    #[arg(short = 'n', long, default_value_t = 10)]
    limit: usize,

    #[arg(long, default_value_t = 0)]
    offset: usize,

    #[arg(long, default_value = "session", value_parser = ["session", "file", "doc"])]
    group_by: String,

    #[arg(long, default_value = "best-file", value_parser = ["best-file", "baseline"])]
    session_order: String,

    /// Filter by originating agent (repeatable: claude, codex, antigravity, cursor, pi, omp, factory, grok, opencode)
    #[arg(short = 'a', long = "agent")]
    agents: Vec<String>,

    /// Filter by workspace path substring (repeatable)
    #[arg(short = 'w', long = "workspace")]
    workspaces: Vec<String>,

    /// Lower time bound (YYYY-MM-DD, ISO-8601, 7d, 24h, today, yesterday)
    #[arg(long)]
    since: Option<String>,

    /// Upper time bound (YYYY-MM-DD, ISO-8601, now, today, yesterday)
    #[arg(long)]
    until: Option<String>,

    /// Restrict to last N days
    #[arg(long)]
    days: Option<i64>,

    #[arg(long)]
    today: bool,

    #[arg(long)]
    yesterday: bool,

    #[arg(long)]
    week: bool,

    /// Exclude a specific session id (repeatable)
    #[arg(long = "exclude-session")]
    exclude_sessions: Vec<String>,

    /// Keep own session search echoes (suppressed by default)
    #[arg(long)]
    keep_own_session: bool,

    /// Include cross-session search echoes (suppressed globally by default)
    #[arg(long)]
    include_echoes: bool,

    /// Include cross-agent router mirror sessions (collapsed by default in session mode)
    #[arg(long)]
    include_mirrors: bool,

    /// Field preset ('minimal', 'summary') or comma-separated list
    #[arg(long)]
    fields: Option<String>,

    /// Enable card-vector hybrid RRF search explicitly (auto-enabled when cards.vec covers >=80% and endpoint is configured)
    #[arg(long)]
    hybrid: bool,

    /// Force pure lexical+cards search (bypass auto-hybrid vector fusion)
    #[arg(long)]
    lexical: bool,

    /// Run semantic card-vector search only (requires cards.vec + embed endpoint)
    #[arg(long)]
    semantic: bool,

    /// Disable file_cards BM25F fusion
    #[arg(long)]
    no_cards: bool,

    /// Disable automatic OR-retry when an AND query returns 0 hits
    #[arg(long)]
    no_or_retry: bool,

    /// Disable secret redaction (NOT recommended for agent prompts)
    #[arg(long)]
    no_redact: bool,

    /// Override embedding endpoint URL
    #[arg(long)]
    embed_endpoint: Option<String>,

    /// Override embedding model name
    #[arg(long)]
    embed_model: Option<String>,

    /// Override embedding provider ('openai' or 'gemini'; auto-detected from cards.vec)
    #[arg(long, value_parser = ["openai", "gemini"])]
    embed_provider: Option<String>,

    /// Override RRF fusion k constant (default: 30.0 or $HOV_RRF_K)
    #[arg(long)]
    rrf_k: Option<f64>,

    /// Override semantic RRF weight relative to lexical 1.0 (default: 0.35 or $HOV_SEM_WEIGHT)
    #[arg(long)]
    sem_weight: Option<f64>,

    /// Emit structured JSON output
    #[arg(long)]
    json: bool,
}

#[derive(Subcommand)]
enum Commands {
    /// Search past coding-agent sessions (Tantivy proximity + file cards + optional hybrid vectors)
    Search(Box<SearchArgs>),

    /// Inspect transcript lines around a hit reference (<file>:<line>, <file>, or <session_id>)
    Show {
        /// Reference (<file>:<line>, archive file name, or session id)
        target: String,

        /// Context lines before and after target line
        #[arg(short = 'C', long, default_value_t = 2)]
        context: usize,

        /// Also find the completed Claude reply to this prompt or interim response
        #[arg(long)]
        reply: bool,

        #[arg(long)]
        no_redact: bool,

        #[arg(long)]
        json: bool,
    },

    /// List recent indexed sessions with clean titles and metadata
    Sessions {
        #[arg(short = 'a', long)]
        agent: Option<String>,

        #[arg(short = 'w', long)]
        workspace: Option<String>,

        #[arg(long)]
        since: Option<String>,

        #[arg(long)]
        until: Option<String>,

        #[arg(long)]
        days: Option<i64>,

        #[arg(short = 'n', long, default_value_t = 20)]
        limit: usize,

        #[arg(long, default_value_t = 0)]
        offset: usize,

        #[arg(long)]
        no_redact: bool,

        #[arg(long)]
        json: bool,
    },

    /// What the person at the keyboard typed into Claude Code, newest first (`search` covers
    /// everything else). Reads Claude Code's prompt history, so it also finds messages sent
    /// mid-turn, which transcripts do not index.
    Said {
        /// Words or "quoted phrases" to look for; none lists the newest messages
        query: Vec<String>,

        #[arg(short = 'w', long)]
        workspace: Option<String>,

        /// Only this session (the start of its id is enough)
        #[arg(long)]
        session: Option<String>,

        #[arg(long)]
        since: Option<String>,

        #[arg(long)]
        until: Option<String>,

        #[arg(long)]
        days: Option<i64>,

        #[arg(short = 'n', long, default_value_t = 20)]
        limit: usize,

        #[arg(long)]
        json: bool,
    },

    /// Day-by-day activity timeline across agents and workspaces
    Timeline {
        #[arg(long, default_value_t = 14)]
        days: usize,

        #[arg(short = 'a', long)]
        agent: Option<String>,

        #[arg(short = 'w', long)]
        workspace: Option<String>,

        #[arg(long)]
        json: bool,
    },

    /// Corpus-wide statistics by agent, workspace, and day
    Stats {
        #[arg(long, default_value_t = 15)]
        top_workspaces: usize,

        #[arg(long, default_value_t = 14)]
        recent_days: usize,

        #[arg(long)]
        json: bool,
    },

    /// Export a session or archived stream as redacted Markdown or JSON
    Export {
        target: String,

        #[arg(long, default_value = "markdown", value_parser = ["markdown", "json"])]
        format: String,

        #[arg(long)]
        no_redact: bool,

        #[arg(long, default_value_t = 2000)]
        max_lines: usize,
    },

    /// Operational index, archive, card, and vector status
    Status {
        #[arg(long)]
        json: bool,
    },

    /// Run read-only health diagnostics across archive, driver DB, Tantivy, and vectors
    Doctor {
        #[arg(long)]
        json: bool,
    },

    /// Start resident stdio server (JSON-lines or standard MCP JSON-RPC 2.0)
    Serve {
        /// Serve over stdio (default transport)
        #[arg(long, default_value_t = true)]
        stdio: bool,

        /// Speak MCP JSON-RPC 2.0 (`initialize`, `tools/list`, `tools/call`)
        #[arg(long)]
        mcp: bool,
    },

    /// Incrementally build or update compact int8 card vectors (`cards.vec`)
    Embed {
        /// Provider ('openai' or 'gemini'; auto-detected from endpoint/model)
        #[arg(long, value_parser = ["openai", "gemini"])]
        provider: Option<String>,

        /// Embedding endpoint URL (for OpenAI-compatible servers, or $HOV_EMBED_ENDPOINT; optional for Gemini)
        #[arg(long)]
        endpoint: Option<String>,

        /// Embedding model name (or $HOV_EMBED_MODEL; e.g. local-embed, gemini-embedding-2)
        #[arg(long)]
        model: Option<String>,

        /// Output vector dimension (Matryoshka truncation server-side for Gemini or client-side for local OpenAI-compatible models). Defaults to 1024 for Gemini, and otherwise to the length cards.vec already has or at most 1024 for a new file; a smaller number cuts the stored vectors in place
        #[arg(long, value_parser = parse_dim)]
        dim: Option<usize>,

        /// Custom query instruction prefix stored in cards.vec (OpenAI models default to coding-agent retrieval instruction)
        #[arg(long)]
        query_prefix: Option<String>,

        /// Store empty query prefix (disable automatic Instruct: prefix for OpenAI-compatible models)
        #[arg(long)]
        no_query_prefix: bool,

        #[arg(long, default_value_t = 64)]
        batch_size: usize,

        /// Delay in milliseconds between API batches to respect provider rate limits (default: 0 for OpenAI, 1100 for Gemini)
        #[arg(long)]
        pace_ms: Option<u64>,

        /// Optional cap on total cards to process (useful for smoke tests)
        #[arg(long)]
        max_cards: Option<usize>,

        /// Optional cap on newly embedded cards per run while preserving all reused cards (ideal for bounded incremental timers)
        #[arg(long)]
        max_new: Option<usize>,

        #[arg(long)]
        json: bool,
    },

    /// Parse and explain how a query will be evaluated
    Explain {
        #[arg(required = true, num_args = 1..)]
        query: Vec<String>,
    },
}

/// Drop-in compatibility dispatch for `session-index-tantivy` backend subcommands
/// (`build`, `update`, `remove`, `query`, `check`, `extract-lines`).
fn maybe_run_backend_compat(args: &[String]) -> Option<i32> {
    if args.len() < 2 {
        return None;
    }
    match args[1].as_str() {
        "build" | "update" => {
            if args.len() < 4 {
                eprintln!("usage: hov-search {} <docs.jsonl> <dir>", args[1]);
                return Some(2);
            }
            match index::cmd_ingest(Path::new(&args[2]), Path::new(&args[3])) {
                Ok(()) => Some(0),
                Err(e) => {
                    eprintln!("hov-search: {e}");
                    Some(1)
                }
            }
        }
        "remove" => {
            if args.len() < 4 {
                eprintln!("usage: hov-search remove <dir> <files.txt>");
                return Some(2);
            }
            match index::cmd_remove(Path::new(&args[2]), Path::new(&args[3])) {
                Ok(()) => Some(0),
                Err(e) => {
                    eprintln!("hov-search: {e}");
                    Some(1)
                }
            }
        }
        "query" => {
            if args.len() < 5 {
                eprintln!(
                    "usage: hov-search query <dir> <limit> <query> [--group-by session|file|doc|count]"
                );
                return Some(2);
            }
            let dir = Path::new(&args[2]);
            let limit: usize = match args[3].parse() {
                Ok(n) => n,
                Err(_) => {
                    eprintln!("invalid limit: {}", args[3]);
                    return Some(2);
                }
            };
            let q = &args[4];
            let mut group_by = "session";
            let mut i = 5;
            while i < args.len() {
                if args[i] == "--group-by" && i + 1 < args.len() {
                    group_by = &args[i + 1];
                    i += 2;
                } else if let Some(val) = args[i].strip_prefix("--group-by=") {
                    group_by = val;
                    i += 1;
                } else {
                    eprintln!("unknown query option: {}", args[i]);
                    return Some(2);
                }
            }
            match index::cmd_query(dir, limit, q, group_by) {
                Ok(()) => Some(0),
                Err(e) => {
                    eprintln!("hov-search: {e}");
                    Some(1)
                }
            }
        }
        "check" => {
            if args.len() < 3 {
                eprintln!("usage: hov-search check <dir>");
                return Some(2);
            }
            match index::check_format_or_exit(Path::new(&args[2])) {
                Ok(_) => Some(0),
                Err(e) => {
                    eprintln!("hov-search: {e}");
                    Some(1)
                }
            }
        }
        "extract-lines" => match evidence::cmd_extract_lines() {
            Ok(()) => Some(0),
            Err(e) => {
                eprintln!("hov-search extract-lines: {e}");
                Some(1)
            }
        },
        _ => None,
    }
}

fn now_unix() -> i64 {
    if let Ok(pinned) = env::var("SESSION_SEARCH_NOW") {
        if let Ok(n) = pinned.parse::<i64>() {
            return n;
        }
    }
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn resolve_bounds(
    since: Option<&str>,
    until: Option<&str>,
    days: Option<i64>,
    today: bool,
    yesterday: bool,
    week: bool,
) -> Result<(Option<i64>, Option<i64>), String> {
    let now = now_unix();
    let day0 = now - now.rem_euclid(86_400);
    let mut lows: Vec<i64> = Vec::new();
    let mut highs: Vec<i64> = Vec::new();
    if today {
        lows.push(day0);
    }
    if yesterday {
        lows.push(day0 - 86_400);
        highs.push(day0 - 1);
    }
    if week {
        lows.push(now - 7 * 86_400);
    }
    if let Some(d) = days {
        lows.push(now - d * 86_400);
    }
    if let Some(s) = since {
        let ts = parse_time_arg(s, now, false)
            .ok_or_else(|| format!("cannot parse --since {s:?} (use YYYY-MM-DD, ISO-8601, 7d, 24h, today, yesterday)"))?;
        lows.push(ts);
    }
    if let Some(u) = until {
        let ts = parse_time_arg(u, now, true)
            .ok_or_else(|| format!("cannot parse --until {u:?} (use YYYY-MM-DD, ISO-8601, now, today, yesterday)"))?;
        highs.push(ts);
    }
    Ok((lows.into_iter().max(), highs.into_iter().min()))
}

fn format_bytes(b: u64) -> String {
    const GIB: f64 = 1024.0 * 1024.0 * 1024.0;
    const MIB: f64 = 1024.0 * 1024.0;
    if b as f64 >= GIB {
        format!("{:.2} GiB", b as f64 / GIB)
    } else if b as f64 >= MIB {
        format!("{:.1} MiB", b as f64 / MIB)
    } else {
        format!("{} KiB", b / 1024)
    }
}

/// What the last index run left behind, so a missing recent session reads as lag or as a real miss.
fn last_run_line(run: Option<&serde_json::Value>, now: i64) -> String {
    let n = |key: &str| run.and_then(|r| r[key].as_i64()).unwrap_or(0);
    if n("at") <= 0 {
        return "no index run recorded".to_string();
    }
    let behind = n("deferred").max(n("left_for_next_run")).max(n("waiting") - n("indexed"));
    let mut line = format!(
        "{} min ago, {} of {} waiting transcripts indexed",
        (now - n("at")).max(0) / 60,
        n("indexed"),
        n("waiting")
    );
    if behind > 0 {
        line.push_str(&format!("; {behind} left for a later run"));
    }
    if n("busy") > 0 {
        line.push_str(" (this machine was busy)");
    }
    if n("low_disk") > 0 {
        line.push_str(" (the disk is nearly full)");
    }
    line
}

fn print_show_human(resp: &ShowResponse) {
    println!(
        "{}  agent={}  session={}  lines={}-{} of {}  last={}",
        resp.file,
        resp.agent,
        resp.session,
        resp.from_line,
        resp.to_line,
        resp.total_lines,
        resp.last_active
    );
    if let Some(ref ws) = resp.workspace {
        println!("workspace: {ws}");
    }
    println!();
    for blk in &resp.blocks {
        let marker = if blk.line == resp.target_line { ">" } else { " " };
        println!("{marker} [line {}:{} {}]", blk.line, blk.block, blk.kind);
        println!("{}", blk.text);
        println!();
    }
    if let Some(reply) = &resp.reply {
        if reply.is_empty() {
            println!("No completed same-turn reply could be attributed.");
        }
        for blk in reply {
            println!("  [same-turn reply, line {}:{}]", blk.line, blk.block);
            if !(resp.from_line..=resp.to_line).contains(&blk.line) {
                println!("{}", blk.text);
            }
        }
    }
}

fn print_export_markdown(resp: &ShowResponse) {
    println!("# Session {}", resp.session);
    println!();
    println!("- **File:** `{}`", resp.file);
    println!("- **Agent:** `{}` (`{}`)", resp.agent, resp.raw_agent);
    if let Some(ref ws) = resp.workspace {
        println!("- **Workspace:** `{ws}`");
    }
    println!("- **Last active:** {}", resp.last_active);
    println!(
        "- **Lines exported:** {}–{} of {}",
        resp.from_line, resp.to_line, resp.total_lines
    );
    println!();
    for blk in &resp.blocks {
        println!("## Line {}:{} ({})", blk.line, blk.block, blk.kind);
        println!();
        println!("{}", blk.text);
        println!();
    }
}

fn parse_dim(raw: &str) -> Result<usize, String> {
    match raw.parse() {
        Ok(0) | Err(_) => Err("must be a whole number above 0".to_string()),
        Ok(dim) => Ok(dim),
    }
}

fn main() {
    let raw_args: Vec<String> = env::args().collect();
    if let Some(code) = maybe_run_backend_compat(&raw_args) {
        process::exit(code);
    }

    // A reader that closes early (`| head`) ends this process quietly. Not by SIGPIPE: that
    // would also end it when an embedding server drops the connection.
    let report_panic = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let message = info.to_string();
        if message.contains("failed printing to stdout") && message.contains("Broken pipe") {
            process::exit(0);
        }
        report_panic(info);
    }));

    let cli = Cli::parse();
    let index_dir = cli.index_dir.unwrap_or_else(default_index_dir);
    let archive_dir = cli.archive_dir.unwrap_or_else(default_archive_dir);

    let exit_code = match run_cli(cli.command, index_dir, archive_dir) {
        Ok(code) => code,
        Err(e) => {
            eprintln!("hov-search: {e}");
            1
        }
    };
    process::exit(exit_code);
}

fn run_cli(cmd: Commands, index_dir: PathBuf, archive_dir: PathBuf) -> Result<i32, String> {
    match cmd {
        Commands::Explain { query } => {
            let q = query.join(" ");
            let out = explain_query(&q, upper_ops_only());
            println!(
                "{}",
                serde_json::to_string_pretty(&out).map_err(|e| e.to_string())?
            );
            Ok(0)
        }
        Commands::Doctor { json } => {
            let report = doctor::run_doctor(&index_dir, &archive_dir);
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?
                );
            } else {
                println!("hov-search doctor: {}", report.overall.to_uppercase());
                for c in &report.checks {
                    println!("  [{:<5}] {}: {}", c.status.to_uppercase(), c.name, c.detail);
                    if let Some(ref rem) = c.remediation {
                        println!("          -> {rem}");
                    }
                }
            }
            Ok(if report.overall == "error" { 1 } else { 0 })
        }
        Commands::Search(args) => {
            let SearchArgs {
                query,
                limit,
                offset,
                group_by,
                session_order,
                agents,
                workspaces,
                since,
                until,
                days,
                today,
                yesterday,
                week,
                exclude_sessions,
                keep_own_session,
                include_echoes,
                include_mirrors,
                fields,
                hybrid,
                lexical,
                semantic,
                no_cards,
                no_or_retry,
                no_redact,
                embed_endpoint,
                embed_model,
                embed_provider,
                rrf_k,
                sem_weight,
                json,
            } = *args;
            let (since_ts, until_ts) =
                resolve_bounds(since.as_deref(), until.as_deref(), days, today, yesterday, week)?;
            let mut engine = SearchEngine::open(index_dir, archive_dir)?;
            let req = SearchRequest {
                query: query.join(" "),
                limit,
                offset,
                group_by,
                session_order,
                agents,
                workspaces,
                since: since_ts,
                until: until_ts,
                exclude_sessions,
                keep_own_session,
                include_echoes,
                include_mirrors,
                fields,
                no_redact,
                no_cards,
                hybrid,
                lexical_only: lexical,
                semantic_only: semantic,
                or_retry: !no_or_retry,
                embed_endpoint,
                embed_model,
                embed_api_key: None,
                embed_provider,
                rrf_k,
                sem_weight,
            };
            let resp = engine.search(&req)?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string(&resp).map_err(|e| e.to_string())?
                );
            } else {
                let mut hdr = format!(
                    "{} hits ({}, {}, {:.1} ms",
                    resp.count, resp.mode, resp.ranking, resp.elapsed_ms
                );
                if resp.echoes_suppressed > 0 {
                    hdr.push_str(&format!(", {} echoes suppressed", resp.echoes_suppressed));
                }
                if resp.mirrors_collapsed > 0 {
                    hdr.push_str(&format!(", {} mirrors collapsed", resp.mirrors_collapsed));
                }
                if let Some(ref r) = resp.retried_as {
                    hdr.push_str(&format!(", retried as: {r}"));
                }
                hdr.push(')');
                println!("{hdr}");
                if let Some(ref note) = resp.mode_note {
                    println!("note: {note}");
                }
                for h in &resp.hits {
                    let ws = h.workspace.as_deref().unwrap_or("-");
                    println!();
                    // A hit on the whole transcript has no time of its own.
                    let when = h.time.clone().unwrap_or_else(|| format!("last {}", h.last_active));
                    println!("{}. [{}] {when}  {}  {}", h.rank, h.agent, ws, h.r#ref);
                    if let Some(ref title) = h.title {
                        println!("   title: {title}");
                    }
                    if let Some(ref snip) = h.snippet {
                        let k = h.kind.as_deref().unwrap_or("text");
                        println!("   [{k}] {snip}");
                    }
                    if let Some(ref end) = h.ending {
                        println!("   ending: {end}");
                    }
                }
            }
            Ok(0)
        }
        Commands::Show {
            target,
            context,
            reply,
            no_redact,
            json,
        } => {
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let resp = engine.show(&target, context, no_redact, reply)?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&resp).map_err(|e| e.to_string())?
                );
            } else {
                print_show_human(&resp);
            }
            Ok(0)
        }
        Commands::Sessions {
            agent,
            workspace,
            since,
            until,
            days,
            limit,
            offset,
            no_redact,
            json,
        } => {
            let (since_ts, until_ts) =
                resolve_bounds(since.as_deref(), until.as_deref(), days, false, false, false)?;
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let (total, list) = engine.sessions(&SessionsRequest {
                agent: agent.as_deref(),
                workspace: workspace.as_deref(),
                since: since_ts,
                until: until_ts,
                limit,
                offset,
                no_redact,
            })?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&serde_json::json!({
                        "total": total,
                        "count": list.len(),
                        "offset": offset,
                        "sessions": list
                    }))
                    .map_err(|e| e.to_string())?
                );
            } else {
                println!("{} sessions (showing {} from offset {})", total, list.len(), offset);
                for s in &list {
                    let ws = s.cwd.as_deref().unwrap_or("-");
                    let title = s.title.as_deref().unwrap_or("(untitled)");
                    println!(
                        "  {}  [{:<11}] {:>5} docs  {}  {}",
                        format_utc_ts(s.last_ts),
                        s.origin_agent,
                        s.docs,
                        ws,
                        s.file
                    );
                    println!("    {title}");
                }
            }
            Ok(0)
        }
        Commands::Said {
            query,
            workspace,
            session,
            since,
            until,
            days,
            limit,
            json,
        } => {
            let (since, until) =
                resolve_bounds(since.as_deref(), until.as_deref(), days, false, false, false)?;
            let report = said::said(
                &said::default_history(),
                &said::SaidRequest {
                    query: query.join(" "),
                    workspace,
                    session,
                    since,
                    until,
                    limit,
                },
            )?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?
                );
                return Ok(0);
            }
            println!("{} matching, {} shown", report.matched, report.messages.len());
            if let Some(first) = report.messages.first().filter(|m| m.words < report.asked_words) {
                println!(
                    "note: no message holds all {} words; these hold {}",
                    report.asked_words, first.words
                );
            }
            for m in &report.messages {
                println!("\n{}  {}  {}", m.time, m.workspace, m.session);
                for line in m.text.lines() {
                    println!("   {line}");
                }
            }
            Ok(0)
        }
        Commands::Timeline {
            days,
            agent,
            workspace,
            json,
        } => {
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let items = engine.timeline(days, agent.as_deref(), workspace.as_deref())?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&items).map_err(|e| e.to_string())?
                );
            } else {
                println!("Timeline (last {} days, {} active days)", days, items.len());
                for d in &items {
                    let agents_s: String = d
                        .agents
                        .iter()
                        .map(|(a, c)| format!("{a}:{c}"))
                        .collect::<Vec<_>>()
                        .join(" ");
                    println!(
                        "  {}  {:>4} sessions  {:>7} docs  [{}]",
                        d.day, d.sessions, d.docs, agents_s
                    );
                }
            }
            Ok(0)
        }
        Commands::Stats {
            top_workspaces,
            recent_days,
            json,
        } => {
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let st = engine.stats(top_workspaces, recent_days)?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&st).map_err(|e| e.to_string())?
                );
            } else {
                println!(
                    "Streams: {}  Docs: {}  Raw transcripts: {}",
                    st.streams,
                    st.docs,
                    format_bytes(st.content_bytes.max(0) as u64)
                );
                println!(
                    "File cards: {}  Seek checkpoints: {}  Suppressed echo blocks: {}",
                    st.file_cards, st.frame_offsets, st.echo_blocks
                );
                println!("\nBy originating agent:");
                for (agent, a) in &st.by_origin_agent {
                    println!(
                        "  {:<14} {:>7} streams  {:>9} docs  {:>9}",
                        agent,
                        a.streams,
                        a.docs,
                        format_bytes(a.raw_bytes.max(0) as u64)
                    );
                }
                println!("\nTop workspaces:");
                for w in &st.top_workspaces {
                    println!(
                        "  {:>6} sessions  {:>8} docs  {}  {}",
                        w.sessions,
                        w.docs,
                        format_utc_ts(w.last_ts),
                        w.workspace
                    );
                }
            }
            Ok(0)
        }
        Commands::Export {
            target,
            format,
            no_redact,
            max_lines,
        } => {
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let resp = engine.export(&target, no_redact, max_lines)?;
            if format == "json" {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&resp).map_err(|e| e.to_string())?
                );
            } else {
                print_export_markdown(&resp);
            }
            Ok(0)
        }
        Commands::Status { json } => {
            let engine = SearchEngine::open(index_dir, archive_dir)?;
            let rep = engine.status()?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&rep).map_err(|e| e.to_string())?
                );
            } else {
                println!("hov-search status");
                println!("  index:   {} ({})", rep.index_dir, format_bytes(rep.index_bytes));
                println!("  archive: {} ({})", rep.archive_dir, format_bytes(rep.archive_bytes));
                println!(
                    "  tantivy: {} ({} docs across {} segments)",
                    rep.backend_format, rep.tantivy_docs, rep.tantivy_segments
                );
                println!(
                    "  driver:  {} streams, {} docs, cards={} (usable={}), seeks={}, echoes={}",
                    rep.driver_streams,
                    rep.driver_docs,
                    rep.file_cards_count,
                    rep.file_cards_usable,
                    rep.frame_offsets,
                    rep.echo_blocks
                );
                if rep.vectors.present {
                    println!(
                        "  vectors: {} cards (provider={}, model={}, dim={}, instructed={}, {})",
                        rep.vectors.count,
                        rep.vectors.provider.as_deref().unwrap_or("?"),
                        rep.vectors.model.as_deref().unwrap_or("?"),
                        rep.vectors.dim,
                        rep.vectors.has_query_prefix,
                        format_bytes(rep.vectors.bytes_on_disk)
                    );
                } else {
                    println!("  vectors: not built (optional; run `hov-search embed`)");
                }
                println!("  updated: {}", last_run_line(rep.last_run.as_ref(), now_unix()));
            }
            Ok(0)
        }
        Commands::Serve { stdio: _, mcp } => {
            let mut engine = SearchEngine::open(index_dir, archive_dir)?;
            engine.warm_for_serve();
            if mcp {
                mcp::serve_mcp(&mut engine).map_err(|e| format!("MCP stdio error: {e}"))?;
            } else {
                mcp::serve_jsonl(&mut engine).map_err(|e| format!("stdio server error: {e}"))?;
            }
            Ok(0)
        }
        Commands::Embed {
            provider,
            endpoint,
            model,
            dim,
            query_prefix,
            no_query_prefix,
            batch_size,
            pace_ms,
            max_cards,
            max_new,
            json,
        } => {
            let resolved_ep = resolve_embed_endpoint(endpoint.as_deref());
            let existing_hdr = vectors::CardVectorIndex::read_header(&index_dir.join("cards.vec"))
                .ok()
                .flatten();
            let mdl = model
                .or_else(|| env::var("HOV_EMBED_MODEL").ok())
                .or_else(|| existing_hdr.as_ref().map(|h| h.model.clone()))
                .unwrap_or_else(|| {
                    if provider.as_deref() == Some("gemini") {
                        "gemini-embedding-2".to_string()
                    } else {
                        "local-embed".to_string()
                    }
                });
            let prov = EmbedProvider::detect(
                provider.as_deref(),
                resolved_ep.as_deref().unwrap_or(""),
                &mdl,
            );
            let api_key = resolve_embed_api_key(prov, None);
            let qpref = if no_query_prefix {
                Some("")
            } else {
                query_prefix.as_deref()
            };
            let pace = pace_ms.unwrap_or(if prov == EmbedProvider::Gemini { 1100 } else { 0 });
            let mut engine = SearchEngine::open(index_dir, archive_dir)?;
            let rep = engine.embed_cards(&EmbedRequest {
                provider: Some(prov.as_str()),
                endpoint: resolved_ep.as_deref(),
                model: &mdl,
                api_key: api_key.as_deref(),
                output_dim: dim,
                query_prefix: qpref,
                batch_size,
                pace_ms: pace,
                max_cards,
                max_new,
            })?;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&rep).map_err(|e| e.to_string())?
                );
            } else {
                println!(
                    "Embedded {} cards [provider={}, model={}, dim={}] (reused {}, new {}, skipped empty {}) -> {} ({}, {:.1}s)",
                    rep.total_cards,
                    rep.provider,
                    rep.model,
                    rep.dim,
                    rep.reused,
                    rep.newly_embedded,
                    rep.skipped_empty,
                    rep.output_path,
                    format_bytes(rep.output_bytes),
                    rep.elapsed_secs
                );
            }
            Ok(0)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::last_run_line;
    use serde_json::json;

    #[test]
    fn status_says_how_far_behind_the_last_run_was() {
        assert_eq!(last_run_line(None, 1000), "no index run recorded");
        let done = json!({"at": 1000, "waiting": 61, "indexed": 61, "busy": 0});
        assert_eq!(last_run_line(Some(&done), 1240), "4 min ago, 61 of 61 waiting transcripts indexed");
        let put_off = json!({"at": 1000, "waiting": 176, "indexed": 0, "deferred": 176, "busy": 1});
        assert_eq!(
            last_run_line(Some(&put_off), 1000),
            "0 min ago, 0 of 176 waiting transcripts indexed; 176 left for a later run (this machine was busy)"
        );
    }
}
