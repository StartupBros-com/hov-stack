//! Resident stdio server supporting both:
//! 1. Native JSON-lines RPC (`hov-search serve --stdio`) for sub-20ms resident scripting/agents.
//! 2. Standard MCP JSON-RPC 2.0 (`hov-search serve --stdio --mcp`), supporting both
//!    newline-delimited JSON-RPC (MCP 2025-03-26+) and `Content-Length:` headers.
//!
//! Keeps the Tantivy `IndexReader`, `driver.sqlite3` connection, and optional `cards.vec`
//! warm in memory while checking `meta.json` mtime per request to pick up live index commits.

use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::db::{parse_time_arg, TIME_FORMS};
use crate::engine::{SearchEngine, SearchRequest, SessionsRequest};

const PROTOCOL_VERSION: &str = "2025-06-18";

pub fn serve_jsonl(engine: &mut SearchEngine) -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let reader = BufReader::new(stdin.lock());
    let mut writer = BufWriter::new(stdout.lock());

    for line_res in reader.lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(e) => {
                write_json_line(&mut writer, &json!({ "ok": false, "error": format!("bad json: {e}") }))?;
                continue;
            }
        };
        let id = req.get("id").cloned();
        let op = req
            .get("op")
            .or_else(|| req.get("method"))
            .and_then(|v| v.as_str())
            .unwrap_or("search");

        if op == "shutdown" || op == "quit" {
            let mut resp = json!({ "ok": true, "result": { "shutdown": true } });
            if let Some(idv) = id {
                resp["id"] = idv;
            }
            write_json_line(&mut writer, &resp)?;
            break;
        }

        engine.reload_if_needed();
        let outcome = dispatch_op(engine, op, &req);
        let mut resp = match outcome {
            Ok(val) => json!({ "ok": true, "result": val }),
            Err(err) => json!({ "ok": false, "error": err }),
        };
        if let Some(idv) = id {
            resp["id"] = idv;
        }
        write_json_line(&mut writer, &resp)?;
    }
    Ok(())
}

pub fn serve_mcp(engine: &mut SearchEngine) -> io::Result<()> {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::new(stdin.lock());
    let mut writer = BufWriter::new(stdout.lock());

    while let Some((msg_bytes, framed)) = read_mcp_message(&mut reader)? {
        let req: Value = match serde_json::from_slice(&msg_bytes) {
            Ok(v) => v,
            Err(e) => {
                let err = json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32700, "message": format!("Parse error: {e}") }
                });
                write_mcp_message(&mut writer, &err, framed)?;
                continue;
            }
        };

        let id = req.get("id").cloned();
        let method = req.get("method").and_then(|v| v.as_str()).unwrap_or("");
        let params = req.get("params").cloned().unwrap_or_else(|| json!({}));

        // JSON-RPC notifications (no `id`) must not receive a response.
        if id.is_none() {
            continue;
        }
        let id = id.unwrap();

        let response = match method {
            "initialize" => {
                let client_proto = params
                    .get("protocolVersion")
                    .and_then(|v| v.as_str())
                    .unwrap_or(PROTOCOL_VERSION);
                json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "protocolVersion": client_proto,
                        "capabilities": {
                            "tools": { "listChanged": false }
                        },
                        "serverInfo": {
                            "name": "hov-search",
                            "version": env!("CARGO_PKG_VERSION")
                        }
                    }
                })
            }
            "ping" => json!({ "jsonrpc": "2.0", "id": id, "result": {} }),
            "tools/list" => json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": { "tools": mcp_tool_definitions() }
            }),
            "tools/call" => {
                let tool_name = params
                    .get("name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                let args = params
                    .get("arguments")
                    .cloned()
                    .unwrap_or_else(|| json!({}));
                engine.reload_if_needed();
                let op = match tool_name {
                    "hov_search" | "search" => "search",
                    "hov_show" | "show" => "show",
                    "hov_sessions" | "sessions" => "sessions",
                    "hov_stats" | "stats" => "stats",
                    "hov_status" | "status" => "status",
                    "hov_timeline" | "timeline" => "timeline",
                    other => other,
                };
                match dispatch_op(engine, op, &args) {
                    Ok(val) => {
                        let text = serde_json::to_string_pretty(&val).unwrap_or_default();
                        json!({
                            "jsonrpc": "2.0",
                            "id": id,
                            "result": {
                                "content": [{ "type": "text", "text": text }],
                                "structuredContent": val,
                                "isError": false
                            }
                        })
                    }
                    Err(err) => json!({
                        "jsonrpc": "2.0",
                        "id": id,
                        "result": {
                            "content": [{ "type": "text", "text": format!("error: {err}") }],
                            "isError": true
                        }
                    }),
                }
            }
            other => json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": { "code": -32601, "message": format!("Method not found: {other}") }
            }),
        };

        write_mcp_message(&mut writer, &response, framed)?;
    }
    Ok(())
}

fn read_mcp_message(reader: &mut impl BufRead) -> io::Result<Option<(Vec<u8>, bool)>> {
    let mut line = String::new();
    loop {
        line.clear();
        let n = reader.read_line(&mut line)?;
        if n == 0 {
            return Ok(None);
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        // Standard LSP / MCP Content-Length header framing.
        if let Some(rest) = trimmed
            .strip_prefix("Content-Length:")
            .or_else(|| trimmed.strip_prefix("content-length:"))
        {
            let content_len: usize = rest
                .trim()
                .parse()
                .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "bad Content-Length"))?;
            // Consume remaining header lines up to blank separator line.
            loop {
                line.clear();
                let h = reader.read_line(&mut line)?;
                if h == 0 || line.trim().is_empty() {
                    break;
                }
            }
            let mut body = vec![0u8; content_len];
            reader.read_exact(&mut body)?;
            return Ok(Some((body, true)));
        }
        // Newline-delimited JSON-RPC (MCP stdio standard).
        return Ok(Some((trimmed.as_bytes().to_vec(), false)));
    }
}

fn write_mcp_message(writer: &mut impl Write, val: &Value, framed: bool) -> io::Result<()> {
    let body = serde_json::to_vec(val)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e.to_string()))?;
    if framed {
        write!(writer, "Content-Length: {}\r\n\r\n", body.len())?;
        writer.write_all(&body)?;
    } else {
        writer.write_all(&body)?;
        writer.write_all(b"\n")?;
    }
    writer.flush()
}

fn write_json_line(writer: &mut impl Write, val: &Value) -> io::Result<()> {
    serde_json::to_writer(&mut *writer, val)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e.to_string()))?;
    writer.write_all(b"\n")?;
    writer.flush()
}

fn dispatch_op(engine: &mut SearchEngine, op: &str, args: &Value) -> Result<Value, String> {
    let now_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);

    match op {
        "ping" => Ok(json!({ "pong": true, "version": env!("CARGO_PKG_VERSION") })),
        "search" => {
            let query = args
                .get("query")
                .and_then(|v| v.as_str())
                .ok_or_else(|| "missing required parameter: query".to_string())?
                .to_string();
            let mut req = SearchRequest {
                query,
                limit: args.get("limit").and_then(|v| v.as_u64()).unwrap_or(10) as usize,
                offset: args.get("offset").and_then(|v| v.as_u64()).unwrap_or(0) as usize,
                group_by: args
                    .get("group_by")
                    .and_then(|v| v.as_str())
                    .unwrap_or("session")
                    .to_string(),
                session_order: args
                    .get("session_order")
                    .and_then(|v| v.as_str())
                    .unwrap_or("best-file")
                    .to_string(),
                agents: str_or_vec(args.get("agent")).into_iter().chain(str_or_vec(args.get("agents"))).collect(),
                workspaces: str_or_vec(args.get("workspace"))
                    .into_iter()
                    .chain(str_or_vec(args.get("workspaces")))
                    .collect(),
                since: time_bound(args, "since", now_secs)?,
                until: time_bound(args, "until", now_secs)?,
                exclude_sessions: str_or_vec(args.get("exclude_session")),
                keep_own_session: args
                    .get("keep_own_session")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                include_echoes: args
                    .get("include_echoes")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                include_mirrors: args
                    .get("include_mirrors")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                fields: args
                    .get("fields")
                    .and_then(|v| v.as_str())
                    .map(str::to_string),
                no_cards: args
                    .get("no_cards")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                hybrid: args.get("hybrid").and_then(|v| v.as_bool()).unwrap_or(false),
                lexical_only: args
                    .get("lexical_only")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                semantic_only: args
                    .get("semantic_only")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
                or_retry: args.get("or_retry").and_then(|v| v.as_bool()).unwrap_or(true),
                embed_endpoint: args
                    .get("embed_endpoint")
                    .and_then(|v| v.as_str())
                    .map(str::to_string),
                embed_model: args
                    .get("embed_model")
                    .and_then(|v| v.as_str())
                    .map(str::to_string),
                embed_provider: args
                    .get("embed_provider")
                    .and_then(|v| v.as_str())
                    .map(str::to_string),
                rrf_k: args.get("rrf_k").and_then(|v| v.as_f64()),
                sem_weight: args.get("sem_weight").and_then(|v| v.as_f64()),
                ..SearchRequest::default()
            };
            if let Some(days) = args.get("days").and_then(|v| v.as_i64()) {
                let d_since = now_secs - days * 86_400;
                req.since = Some(req.since.map_or(d_since, |s| s.max(d_since)));
            }
            let resp = engine.search(&req)?;
            serde_json::to_value(resp).map_err(|e| e.to_string())
        }
        "show" => {
            let target = args
                .get("ref")
                .or_else(|| args.get("target"))
                .and_then(|v| v.as_str())
                .ok_or_else(|| "missing required parameter: ref".to_string())?;
            let context = args.get("context").and_then(|v| v.as_u64()).unwrap_or(2) as usize;
            let reply = args.get("reply").and_then(|v| v.as_bool()).unwrap_or(false);
            let resp = engine.show(target, context, false, reply)?;
            serde_json::to_value(resp).map_err(|e| e.to_string())
        }
        "sessions" => {
            let agent = args.get("agent").and_then(|v| v.as_str());
            let workspace = args.get("workspace").and_then(|v| v.as_str());
            let since = time_bound(args, "since", now_secs)?;
            let until = time_bound(args, "until", now_secs)?;
            let limit = args.get("limit").and_then(|v| v.as_u64()).unwrap_or(20) as usize;
            let offset = args.get("offset").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
            let (total, sessions) = engine.sessions(&SessionsRequest {
                agent,
                workspace,
                since,
                until,
                limit,
                offset,
                no_redact: false,
            })?;
            Ok(json!({ "total": total, "count": sessions.len(), "sessions": sessions }))
        }
        "timeline" => {
            let days = args.get("days").and_then(|v| v.as_u64()).unwrap_or(14) as usize;
            let agent = args.get("agent").and_then(|v| v.as_str());
            let workspace = args.get("workspace").and_then(|v| v.as_str());
            let items = engine.timeline(days, agent, workspace)?;
            serde_json::to_value(items).map_err(|e| e.to_string())
        }
        "stats" => {
            let top_ws = args
                .get("top_workspaces")
                .and_then(|v| v.as_u64())
                .unwrap_or(15) as usize;
            let recent_days = args
                .get("recent_days")
                .and_then(|v| v.as_u64())
                .unwrap_or(14) as usize;
            let st = engine.stats(top_ws, recent_days)?;
            serde_json::to_value(st).map_err(|e| e.to_string())
        }
        "status" => {
            let st = engine.status()?;
            serde_json::to_value(st).map_err(|e| e.to_string())
        }
        other => Err(format!("unknown operation: {other}")),
    }
}

/// A `since` or `until` argument; blank means none. One that cannot be read is an error: dropping it
/// would search every date.
fn time_bound(args: &Value, name: &str, now_secs: i64) -> Result<Option<i64>, String> {
    let raw = match args.get(name) {
        None | Some(Value::Null) => return Ok(None),
        Some(Value::String(s)) => s.trim().to_string(),
        Some(other) => other.to_string(),
    };
    if raw.is_empty() {
        return Ok(None);
    }
    parse_time_arg(&raw, now_secs, name == "until")
        .map(Some)
        .ok_or_else(|| format!("cannot parse {name} {raw:?} ({TIME_FORMS})"))
}

fn str_or_vec(val: Option<&Value>) -> Vec<String> {
    match val {
        Some(Value::String(s)) if !s.trim().is_empty() => vec![s.clone()],
        Some(Value::Array(arr)) => arr
            .iter()
            .filter_map(|v| v.as_str().map(str::to_string))
            .filter(|s| !s.trim().is_empty())
            .collect(),
        _ => Vec::new(),
    }
}

fn mcp_tool_definitions() -> Value {
    json!([
        {
            "name": "hov_search",
            "description": "Search past coding-agent sessions (Claude, Codex, Antigravity, Cursor, Pi, OMP, Factory, Grok, OpenCode) with Tantivy proximity ranking, file-card BM25F fusion, global search-echo suppression, and optional card-vector hybrid RRF.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": { "type": "string", "description": "Search query (supports phrases \"...\", boolean AND/OR/NOT, prefix wildcards auth*)" },
                    "limit": { "type": "integer", "default": 10, "description": "Maximum results to return" },
                    "offset": { "type": "integer", "default": 0 },
                    "group_by": { "type": "string", "enum": ["session", "file", "doc"], "default": "session" },
                    "agent": { "type": "string", "description": "Filter by originating agent (claude, codex, antigravity, cursor, pi, omp, factory, grok, opencode)" },
                    "workspace": { "type": "string", "description": "Substring filter on session working directory" },
                    "since": { "type": "string", "description": "Lower time bound (YYYY-MM-DD, YYYY-MM-DDTHH:MM, ISO-8601, 7d, 24h, today, yesterday)" },
                    "until": { "type": "string", "description": "Upper time bound" },
                    "days": { "type": "integer", "description": "Shorthand for last N days" },
                    "fields": { "type": "string", "description": "Optional field preset ('minimal', 'summary') or comma-separated list" },
                    "include_mirrors": { "type": "boolean", "default": false, "description": "Keep cross-agent router mirror sessions instead of collapsing them in session mode" },
                    "hybrid": { "type": "boolean", "default": false, "description": "Explicitly request card-vector RRF hybrid search (auto-enabled when cards.vec covers >=80% and endpoint is configured)" },
                    "lexical_only": { "type": "boolean", "default": false, "description": "Force pure lexical+cards search without vector fusion" },
                    "include_echoes": { "type": "boolean", "default": false, "description": "Include prior session-search / cass command echoes (suppressed by default)" }
                },
                "required": ["query"]
            }
        },
        {
            "name": "hov_show",
            "description": "Inspect transcript lines around a hit reference (<file>:<line>, <file>, or <session_id>) using O(1) zstd frame checkpoints with automatic secret redaction.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ref": { "type": "string", "description": "Hit reference (<file>:<line>), archive file name, or session id" },
                    "context": { "type": "integer", "default": 2, "description": "Number of JSONL lines before and after target line" },
                    "reply": { "type": "boolean", "default": false, "description": "Also return the completed same-turn Claude reply (main thread only), or an empty list if unresolved" }
                },
                "required": ["ref"]
            }
        },
        {
            "name": "hov_sessions",
            "description": "List recent indexed coding-agent sessions with clean titles, originating agents, workspaces, and timestamps.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent": { "type": "string" },
                    "workspace": { "type": "string" },
                    "since": { "type": "string" },
                    "until": { "type": "string" },
                    "limit": { "type": "integer", "default": 20 },
                    "offset": { "type": "integer", "default": 0 }
                }
            }
        },
        {
            "name": "hov_timeline",
            "description": "Day-by-day summary of coding-agent session activity across agents and workspaces.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "days": { "type": "integer", "default": 14 },
                    "agent": { "type": "string" },
                    "workspace": { "type": "string" }
                }
            }
        },
        {
            "name": "hov_stats",
            "description": "Corpus-wide statistics: streams, indexed message blocks, raw size, per-agent breakdown, top workspaces, and recent days.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "top_workspaces": { "type": "integer", "default": 15 },
                    "recent_days": { "type": "integer", "default": 14 }
                }
            }
        },
        {
            "name": "hov_status",
            "description": "Operational health summary: Tantivy index, driver.sqlite3, file_cards, frame_offsets, echo_blocks, cards.vec, and last indexer run.",
            "inputSchema": {
                "type": "object",
                "properties": {}
            }
        }
    ])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_unreadable_date_is_an_error_and_never_every_date() {
        let args = json!({ "since": "last tuesday", "until": "2026-12-24T03:01", "blank": "", "none": null, "n": 1_700_000_000 });
        assert!(time_bound(&args, "since", 0).unwrap_err().contains("last tuesday"));
        assert_eq!(time_bound(&args, "until", 0).unwrap(), Some(1_798_081_319));
        for unset in ["blank", "none", "absent"] {
            assert_eq!(time_bound(&args, unset, 0).unwrap(), None, "{unset}");
        }
        assert_eq!(time_bound(&args, "n", 0).unwrap(), Some(1_700_000_000));
    }
}
