//! Parallel in-process libzstd + SIMD `memchr` archive line extraction, multi-agent JSONL
//! transcript block parsers (Claude, Codex, Pi, Factory, Antigravity), and query-centered
//! excerpt cutting.

use std::collections::HashMap;
use std::fs::File;
use std::io::{self, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{mpsc, OnceLock};
use std::time::{Duration, Instant};

use regex::Regex;
use serde::Deserialize;
use serde_json::Value;

use crate::query_parser::{lex_query, parse_query, Expr};

pub const WIDTH: usize = 240;
pub const SLACK: usize = 24;
pub const LINE_CAP: usize = 8 << 20;
pub const WORDS_MAX: usize = 32;

#[derive(Debug, Clone, Deserialize)]
pub struct ExtractRequest {
    #[serde(default = "default_deadline_ms")]
    pub deadline_ms: u64,
    #[serde(default = "default_line_cap")]
    pub line_cap: usize,
    #[serde(default = "default_workers")]
    pub workers: usize,
    pub jobs: Vec<ExtractJob>,
}

fn default_deadline_ms() -> u64 {
    2500
}
fn default_line_cap() -> usize {
    LINE_CAP
}
fn default_workers() -> usize {
    8
}
fn default_first_line() -> usize {
    1
}

#[derive(Debug, Clone, Deserialize)]
pub struct ExtractJob {
    pub path: String,
    pub limit: i64,
    pub wanted: Vec<usize>,
    #[serde(default)]
    pub store_off: i64,
    #[serde(default)]
    pub content_off: i64,
    #[serde(default = "default_first_line")]
    pub first_line: usize,
    #[serde(default)]
    pub skip_partial: bool,
}

#[derive(Debug, Clone)]
pub struct TranscriptBlock {
    pub role: String,
    pub kind: String,
    pub text: String,
}

pub fn extract_one_job(
    job_idx: u32,
    job: &ExtractJob,
    line_cap: usize,
    deadline: Instant,
    stop_flag: &AtomicBool,
    tx: &mpsc::Sender<(u32, u32, Option<Vec<u8>>)>,
) {
    let mut wanted: Vec<usize> = job.wanted.iter().copied().filter(|&n| n > 0).collect();
    wanted.sort_unstable();
    wanted.dedup();
    if wanted.is_empty() || job.limit <= 0 {
        return;
    }

    let (mut store_off, mut content_off, mut first_line, mut skip_partial) = (
        job.store_off,
        job.content_off,
        job.first_line,
        job.skip_partial,
    );
    if first_line > wanted[0] || store_off < 0 || content_off < 0 || content_off > job.limit {
        store_off = 0;
        content_off = 0;
        first_line = 1;
        skip_partial = false;
    }
    let mut left = (job.limit - content_off) as u64;
    if left == 0 {
        return;
    }

    let mut file = match File::open(&job.path) {
        Ok(f) => f,
        Err(_) => return,
    };
    if store_off > 0 && file.seek(SeekFrom::Start(store_off as u64)).is_err() {
        return;
    }
    let mut dec = match zstd::stream::read::Decoder::with_buffer(BufReader::with_capacity(
        64 * 1024,
        file,
    )) {
        Ok(d) => d,
        Err(_) => return,
    };

    let mut seen = first_line.saturating_sub(1);
    let mut w_idx = 0usize;
    let mut part: Option<Vec<u8>> = None;
    let mut buf = vec![0u8; 256 * 1024];

    while w_idx < wanted.len() && left > 0 {
        if stop_flag.load(Ordering::Relaxed) || Instant::now() >= deadline {
            break;
        }
        let n = match dec.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => n,
        };
        let take = (n as u64).min(left) as usize;
        let chunk = &buf[..take];
        left -= take as u64;
        let mut pos = 0usize;

        if skip_partial {
            match memchr::memchr(b'\n', chunk) {
                Some(nl) => {
                    pos = nl + 1;
                    skip_partial = false;
                }
                None => continue,
            }
        }

        while w_idx < wanted.len() && pos < chunk.len() {
            let target = wanted[w_idx];
            if target <= seen {
                w_idx += 1;
                continue;
            }
            if part.is_none() {
                let skip = target - 1 - seen;
                if skip > 0 {
                    let mut skipped = 0usize;
                    let mut next_pos: Option<usize> = None;
                    for rel in memchr::memchr_iter(b'\n', &chunk[pos..]) {
                        skipped += 1;
                        if skipped == skip {
                            next_pos = Some(pos + rel + 1);
                            break;
                        }
                    }
                    if let Some(np) = next_pos {
                        pos = np;
                        seen += skip;
                    } else {
                        seen += skipped;
                        break;
                    }
                }
                part = Some(Vec::new());
            }
            let p = part.as_mut().unwrap();
            let end_opt = memchr::memchr(b'\n', &chunk[pos..]).map(|r| pos + r);
            let stop = end_opt.unwrap_or(chunk.len());
            if p.len() + (stop - pos) > line_cap {
                if tx.send((job_idx, target as u32, None)).is_err() {
                    stop_flag.store(true, Ordering::Relaxed);
                    return;
                }
                w_idx += 1;
                part = None;
                continue;
            }
            p.extend_from_slice(&chunk[pos..stop]);
            if let Some(end) = end_opt {
                let data = part.take().unwrap();
                if tx.send((job_idx, target as u32, Some(data))).is_err() {
                    stop_flag.store(true, Ordering::Relaxed);
                    return;
                }
                w_idx += 1;
                seen += 1;
                pos = end + 1;
            } else {
                break;
            }
        }
    }
}

/// Extract wanted lines for all jobs in parallel directly in-process.
pub fn extract_jobs_inproc(
    jobs: &[ExtractJob],
    line_cap: usize,
    deadline: Instant,
    max_workers: usize,
) -> HashMap<(u32, u32), Option<Vec<u8>>> {
    let mut out = HashMap::new();
    if jobs.is_empty() || Instant::now() >= deadline {
        return out;
    }
    let n_workers = max_workers.clamp(1, 16).min(jobs.len());
    let next_job = AtomicUsize::new(0);
    let stop_flag = AtomicBool::new(false);
    let (tx, rx) = mpsc::channel();

    std::thread::scope(|s| {
        for _ in 0..n_workers {
            let tx_w = tx.clone();
            let next_ref = &next_job;
            let stop_ref = &stop_flag;
            s.spawn(move || loop {
                if stop_ref.load(Ordering::Relaxed) || Instant::now() >= deadline {
                    break;
                }
                let idx = next_ref.fetch_add(1, Ordering::Relaxed);
                if idx >= jobs.len() {
                    break;
                }
                extract_one_job(idx as u32, &jobs[idx], line_cap, deadline, stop_ref, &tx_w);
            });
        }
        drop(tx);
        while let Ok((job_idx, line_no, data)) = rx.recv() {
            out.insert((job_idx, line_no), data);
        }
    });
    out
}

/// Backwards-compatible `extract-lines` stdin/stdout binary-framed subcommand.
pub fn cmd_extract_lines() -> io::Result<()> {
    let mut raw = String::new();
    io::stdin().read_to_string(&mut raw)?;
    let req: ExtractRequest = serde_json::from_str(&raw)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, format!("bad extract request: {e}")))?;
    if req.jobs.is_empty() || req.deadline_ms == 0 {
        return Ok(());
    }
    let deadline = Instant::now() + Duration::from_millis(req.deadline_ms);
    let n_workers = req.workers.clamp(1, 16).min(req.jobs.len());
    let next_job = AtomicUsize::new(0);
    let stop_flag = AtomicBool::new(false);
    let (tx, rx) = mpsc::channel::<(u32, u32, Option<Vec<u8>>)>();

    std::thread::scope(|s| {
        for _ in 0..n_workers {
            let tx_w = tx.clone();
            let jobs_ref = &req.jobs;
            let next_ref = &next_job;
            let stop_ref = &stop_flag;
            let line_cap = req.line_cap;
            s.spawn(move || loop {
                if stop_ref.load(Ordering::Relaxed) || Instant::now() >= deadline {
                    break;
                }
                let idx = next_ref.fetch_add(1, Ordering::Relaxed);
                if idx >= jobs_ref.len() {
                    break;
                }
                extract_one_job(
                    idx as u32,
                    &jobs_ref[idx],
                    line_cap,
                    deadline,
                    stop_ref,
                    &tx_w,
                );
            });
        }
        drop(tx);

        let stdout = io::stdout();
        let mut out = BufWriter::new(stdout.lock());
        while let Ok((job_idx, line_no, data_opt)) = rx.recv() {
            let mut hdr = [0u8; 12];
            hdr[0..4].copy_from_slice(&job_idx.to_le_bytes());
            hdr[4..8].copy_from_slice(&line_no.to_le_bytes());
            let res = match data_opt {
                Some(data) => {
                    hdr[8..12].copy_from_slice(&(data.len() as i32).to_le_bytes());
                    out.write_all(&hdr).and_then(|_| out.write_all(&data))
                }
                None => {
                    hdr[8..12].copy_from_slice(&(-1i32).to_le_bytes());
                    out.write_all(&hdr)
                }
            };
            if let Err(e) = res.and_then(|_| out.flush()) {
                stop_flag.store(true, Ordering::Relaxed);
                return if e.kind() == io::ErrorKind::BrokenPipe {
                    Ok(())
                } else {
                    Err(e)
                };
            }
        }
        Ok(())
    })
}

// ---- Multi-agent transcript block parsers ------------------------------------

fn flat_text(value: &Value, depth: usize) -> String {
    if depth > 6 {
        return String::new();
    }
    match value {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        Value::Bool(b) => {
            if *b {
                "True".to_string()
            } else {
                "False".to_string()
            }
        }
        Value::Array(items) => items
            .iter()
            .map(|v| flat_text(v, depth + 1))
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("\n"),
        Value::Object(map) => {
            if let Some(t) = map.get("type").and_then(|v| v.as_str()) {
                if t == "text" {
                    if let Some(s) = map.get("text").and_then(|v| v.as_str()) {
                        return s.to_string();
                    }
                }
                if t == "image" || t == "input_image" {
                    return String::new();
                }
            }
            for k in ["text", "content", "output", "stdout"] {
                if let Some(v) = map.get(k) {
                    return flat_text(v, depth + 1);
                }
            }
            serde_json::to_string(value).unwrap_or_default()
        }
    }
}

fn push_nonblank(out: &mut Vec<TranscriptBlock>, role: &str, kind: &str, text: String) {
    if !text.trim().is_empty() {
        out.push(TranscriptBlock {
            role: role.to_string(),
            kind: kind.to_string(),
            text,
        });
    }
}

fn message_blocks(who: &str, role: &str, content: Option<&Value>, out: &mut Vec<TranscriptBlock>) {
    let spoken = if who == "user" {
        "user_prompt"
    } else {
        "assistant_text"
    };
    let Some(content) = content else { return };
    match content {
        Value::String(s) => push_nonblank(out, role, spoken, s.clone()),
        Value::Array(blocks) => {
            for b in blocks {
                let Some(obj) = b.as_object() else { continue };
                let kind_of = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                match kind_of {
                    "text" => {
                        let text = obj
                            .get("text")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        push_nonblank(out, role, spoken, text);
                    }
                    "thinking" => {
                        let text = obj
                            .get("thinking")
                            .and_then(|v| v.as_str())
                            .unwrap_or("")
                            .to_string();
                        push_nonblank(out, role, "thinking", text);
                    }
                    "tool_use" | "server_tool_use" => {
                        let name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("");
                        let inp = obj
                            .get("input")
                            .map(|v| serde_json::to_string(v).unwrap_or_default())
                            .unwrap_or_else(|| "null".to_string());
                        push_nonblank(out, role, "tool_input", format!("{name} {inp}"));
                    }
                    k if k == "tool_result"
                        || k == "advisor_tool_result"
                        || k.ends_with("_tool_result") =>
                    {
                        let text = obj
                            .get("content")
                            .map(|v| flat_text(v, 0))
                            .unwrap_or_default();
                        push_nonblank(out, role, "tool_output", text);
                    }
                    _ => {}
                }
            }
        }
        _ => {}
    }
}

fn agy_unwrap(raw: &str) -> String {
    static REQ_RE: OnceLock<Regex> = OnceLock::new();
    static META_RE: OnceLock<Regex> = OnceLock::new();
    let req_re = REQ_RE
        .get_or_init(|| Regex::new(r"(?s)<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>").unwrap());
    if let Some(cap) = req_re.captures(raw) {
        let inner = cap[1].trim();
        if !inner.is_empty() {
            return inner.to_string();
        }
    }
    let meta_re = META_RE.get_or_init(|| {
        Regex::new(r"(?s)<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>").unwrap()
    });
    meta_re.replace_all(raw, "").trim().to_string()
}

fn recoverable(agent: &str, record: &Value) -> bool {
    fn strings(obj: &Value, keys: &[&str]) -> bool {
        keys.iter().all(|k| obj.get(*k).is_none_or(Value::is_string))
    }
    let kind = record["type"].as_str();
    if agent == "codex" {
        let payload = &record["payload"];
        return kind == Some("response_item")
            && record["timestamp"].is_string()
            && payload["type"].is_string()
            && strings(payload, &["name", "role", "call_id"]);
    }
    let msg = &record["message"];
    let keys = ["type", "text", "thinking", "name", "id", "tool_use_id"];
    if !strings(msg, &["toolCallId"]) {
        return false;
    }
    match &msg["content"] {
        Value::String(_) => (),
        Value::Array(items) if items.iter().all(|b| b.is_object() && strings(b, &keys)) => (),
        _ => return false,
    }
    let role = msg["role"].as_str();
    match agent {
        "claude" => matches!(kind, Some("user" | "assistant")) && role == kind,
        "pi" | "omp" | "factory" => {
            kind == Some("message")
                && record["id"].as_str().is_some_and(|id| !id.is_empty())
                && matches!(role, Some("user" | "assistant" | "toolResult"))
        }
        _ => false,
    }
}

/// Adapted from franken_agent_detection (see NOTICE.md). Match line_records in
/// session-search.py: start before the error column, never at a nested value.
fn recover_suffix(agent: &str, line: &[u8]) -> Option<Vec<Value>> {
    if line.len() > LINE_CAP || (agent == "claude" && line.starts_with(br#"{"type":"api-request"#))
    {
        return None;
    }
    let mut budget = 16usize << 20;
    let mut attempts = 64usize;
    let mut previous = None;
    'candidate: for (offset, &byte) in line.iter().enumerate() {
        if matches!(byte, b' ' | b'\r' | b'\n' | b'\t') {
            continue;
        }
        let prev = previous.replace(byte);
        if byte != b'{' || matches!(prev, Some(b':' | b'[' | b',')) {
            continue;
        }
        let suffix = &line[offset..];
        if suffix[1..].iter().find(|b| !b.is_ascii_whitespace()) != Some(&b'"') {
            continue;
        }
        budget = budget.checked_sub(suffix.len())?;
        attempts = attempts.checked_sub(1)?;
        let mut records = Vec::new();
        for parsed in serde_json::Deserializer::from_slice(suffix).into_iter::<Value>() {
            let Ok(record) = parsed else {
                continue 'candidate;
            };
            if !recoverable(agent, &record) {
                continue 'candidate;
            }
            if records.len() == 1024 {
                return None;
            }
            records.push(record);
        }
        return Some(records);
    }
    None
}

/// Parse one raw JSONL line from the archive into `(role, kind, text)` blocks matching
/// `scripts/session-search.py` block ordinals 1-for-1.
pub fn parse_record_blocks(parser_agent: &str, raw_line: &[u8]) -> Option<Vec<TranscriptBlock>> {
    if let Ok(val) = serde_json::from_slice(raw_line) {
        return record_blocks(parser_agent, &val);
    }
    let mut blocks = Vec::new();
    for val in recover_suffix(parser_agent, raw_line)? {
        blocks.extend(record_blocks(parser_agent, &val)?);
    }
    Some(blocks)
}

fn record_blocks(parser_agent: &str, val: &Value) -> Option<Vec<TranscriptBlock>> {
    let rec = val.as_object()?;
    let mut out = Vec::new();
    match parser_agent {
        "claude" => {
            let who = rec.get("type").and_then(|v| v.as_str()).unwrap_or("");
            if who == "user" || who == "assistant" {
                if let Some(msg) = rec.get("message").and_then(|v| v.as_object()) {
                    let role = msg.get("role").and_then(|v| v.as_str()).unwrap_or(who);
                    message_blocks(who, role, msg.get("content"), &mut out);
                }
            }
        }
        "factory" => {
            if rec.get("type").and_then(|v| v.as_str()) == Some("message") {
                if let Some(msg) = rec.get("message").and_then(|v| v.as_object()) {
                    let role = msg.get("role").and_then(|v| v.as_str()).unwrap_or("");
                    if role == "user" || role == "assistant" {
                        message_blocks(role, role, msg.get("content"), &mut out);
                    }
                }
            }
        }
        "codex" => {
            if rec.get("type").and_then(|v| v.as_str()) == Some("response_item") {
                if let Some(payload) = rec.get("payload").and_then(|v| v.as_object()) {
                    let kind_of = payload.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    match kind_of {
                        "message" => {
                            let role = payload
                                .get("role")
                                .and_then(|v| v.as_str())
                                .unwrap_or("assistant");
                            let kind = if role == "user" {
                                "user_prompt"
                            } else {
                                "assistant_text"
                            };
                            let text = payload
                                .get("content")
                                .map(|v| flat_text(v, 0))
                                .unwrap_or_default();
                            push_nonblank(&mut out, role, kind, text);
                        }
                        "reasoning" => {
                            let text = payload
                                .get("summary")
                                .map(|v| flat_text(v, 0))
                                .unwrap_or_default();
                            push_nonblank(&mut out, "assistant", "thinking", text);
                        }
                        "function_call" | "custom_tool_call" | "local_shell_call" => {
                            let name = payload
                                .get("name")
                                .and_then(|v| v.as_str())
                                .unwrap_or(kind_of);
                            let arg = payload
                                .get("arguments")
                                .or_else(|| payload.get("input"))
                                .or_else(|| payload.get("action"))
                                .map(|v| flat_text(v, 0))
                                .unwrap_or_default();
                            push_nonblank(&mut out, "assistant", "tool_input", format!("{name} {arg}"));
                        }
                        "function_call_output" | "custom_tool_call_output" => {
                            let text = payload
                                .get("output")
                                .map(|v| flat_text(v, 0))
                                .unwrap_or_default();
                            push_nonblank(&mut out, "tool", "tool_output", text);
                        }
                        _ => {}
                    }
                }
            }
        }
        "pi" | "omp" => {
            if rec.get("type").and_then(|v| v.as_str()) == Some("message") {
                if let Some(msg) = rec.get("message").and_then(|v| v.as_object()) {
                    let role = msg.get("role").and_then(|v| v.as_str()).unwrap_or("");
                    if role == "toolResult" {
                        let text = msg
                            .get("content")
                            .map(|v| flat_text(v, 0))
                            .unwrap_or_default();
                        push_nonblank(&mut out, "tool", "tool_output", text);
                    } else if role == "user" || role == "assistant" {
                        let spoken = if role == "user" {
                            "user_prompt"
                        } else {
                            "assistant_text"
                        };
                        match msg.get("content") {
                            Some(Value::String(s)) => push_nonblank(&mut out, role, spoken, s.clone()),
                            Some(Value::Array(blocks)) => {
                                for b in blocks {
                                    let Some(obj) = b.as_object() else { continue };
                                    match obj.get("type").and_then(|v| v.as_str()).unwrap_or("") {
                                        "text" => {
                                            let text = obj
                                                .get("text")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or("")
                                                .to_string();
                                            push_nonblank(&mut out, role, spoken, text);
                                        }
                                        "thinking" => {
                                            let text = obj
                                                .get("thinking")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or("")
                                                .to_string();
                                            push_nonblank(&mut out, role, "thinking", text);
                                        }
                                        "toolCall" => {
                                            let name = obj
                                                .get("name")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or("");
                                            let args = obj
                                                .get("arguments")
                                                .map(|v| serde_json::to_string(v).unwrap_or_default())
                                                .unwrap_or_else(|| "null".to_string());
                                            push_nonblank(
                                                &mut out,
                                                role,
                                                "tool_input",
                                                format!("{name} {args}"),
                                            );
                                        }
                                        _ => {}
                                    }
                                }
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
        "antigravity" => {
            let rtype = rec.get("type").and_then(|v| v.as_str()).unwrap_or("");
            match rtype {
                "USER_INPUT" => {
                    if let Some(raw) = rec.get("content").and_then(|v| v.as_str()) {
                        push_nonblank(&mut out, "user", "user_prompt", agy_unwrap(raw));
                    }
                }
                "PLANNER_RESPONSE" => {
                    if let Some(th) = rec.get("thinking").and_then(|v| v.as_str()) {
                        push_nonblank(&mut out, "assistant", "thinking", th.to_string());
                    }
                    if let Some(c) = rec.get("content").and_then(|v| v.as_str()) {
                        push_nonblank(&mut out, "assistant", "assistant_text", c.to_string());
                    }
                    if let Some(tcs) = rec.get("tool_calls").and_then(|v| v.as_array()) {
                        for tc in tcs {
                            if let Some(obj) = tc.as_object() {
                                let name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("");
                                let args = obj
                                    .get("args")
                                    .map(|v| serde_json::to_string(v).unwrap_or_default())
                                    .unwrap_or_else(|| "null".to_string());
                                let txt = if name.is_empty() {
                                    args
                                } else {
                                    format!("{name} {args}")
                                };
                                push_nonblank(&mut out, "assistant", "tool_input", txt);
                            }
                        }
                    }
                }
                "GENERIC" => {
                    let mut parts = Vec::new();
                    for k in ["content", "error"] {
                        if let Some(s) = rec.get(k).and_then(|v| v.as_str()) {
                            if !s.trim().is_empty() {
                                parts.push(s);
                            }
                        }
                    }
                    if !parts.is_empty() {
                        push_nonblank(&mut out, "tool", "tool_output", parts.join("\n"));
                    }
                }
                "ERROR_MESSAGE" => {
                    if let Some(s) = rec
                        .get("error")
                        .or_else(|| rec.get("content"))
                        .and_then(|v| v.as_str())
                    {
                        push_nonblank(&mut out, "tool", "tool_output", s.to_string());
                    }
                }
                "CHECKPOINT" => {
                    if let Some(c) = rec.get("content").and_then(|v| v.as_str()) {
                        push_nonblank(&mut out, "assistant", "assistant_text", c.to_string());
                    }
                }
                _ => {}
            }
        }
        _ => {}
    }
    Some(out)
}

// ---- Excerpt extraction matching session-search-evidence.py ------------------

fn collect_positive_words(expr: &Expr, out: &mut Vec<String>) {
    if out.len() >= WORDS_MAX {
        return;
    }
    match expr {
        Expr::Term(w) | Expr::Wildcard(w) => {
            if !out.contains(w) && out.len() < WORDS_MAX {
                out.push(w.clone());
            }
        }
        Expr::Phrase(ws) => {
            for w in ws {
                if !out.contains(w) && out.len() < WORDS_MAX {
                    out.push(w.clone());
                }
            }
        }
        Expr::Not(_) => {}
        Expr::And(kids) | Expr::Or(kids) => {
            for k in kids {
                collect_positive_words(k, out);
            }
        }
    }
}

pub fn query_words(query: &str, upper_only: bool) -> Vec<String> {
    let (toks, _) = lex_query(query, upper_only);
    let (tree, _) = parse_query(&toks);
    let mut out = Vec::new();
    if let Some(expr) = tree {
        collect_positive_words(&expr, &mut out);
    }
    out
}

fn best_window(occ: &[(usize, usize, usize)], width: usize, nwords: usize) -> (usize, usize, usize) {
    let mut best = (0usize, 0usize, 0usize);
    let mut counts = vec![0usize; nwords];
    let mut distinct = 0usize;
    let mut right = 0usize;
    for left in 0..occ.len() {
        if left > 0 && left - 1 < right {
            let w = occ[left - 1].2;
            counts[w] -= 1;
            if counts[w] == 0 {
                distinct -= 1;
            }
        }
        right = right.max(left);
        let limit = occ[left].0 + width;
        while right < occ.len() && occ[right].1 <= limit {
            let w = occ[right].2;
            if counts[w] == 0 {
                distinct += 1;
            }
            counts[w] += 1;
            right += 1;
        }
        if distinct > best.0 {
            best = (distinct, left, right);
            if distinct == nwords {
                break;
            }
        }
    }
    best
}

fn format_excerpt_slice(slice: &str, has_prefix: bool, has_suffix: bool) -> String {
    let mut out = String::with_capacity(slice.len() + 8);
    if has_prefix {
        out.push_str("... ");
    }
    let mut first = true;
    for part in slice.split_whitespace() {
        if !first {
            out.push(' ');
        }
        out.push_str(part);
        first = false;
    }
    if has_suffix {
        out.push_str(" ...");
    }
    out
}

fn cut_ascii(text: &str, mut lo: usize, mut hi: usize, keep_from: usize, keep_to: usize) -> String {
    let bytes = text.as_bytes();
    let n = bytes.len();
    if lo > 0 && !(bytes[lo - 1] as char).is_whitespace() {
        let end = keep_from.min(lo + SLACK).min(n);
        for (at, &b) in bytes.iter().enumerate().take(end).skip(lo) {
            if (b as char).is_whitespace() {
                lo = at + 1;
                break;
            }
        }
    }
    if hi < n && !(bytes[hi] as char).is_whitespace() {
        let start = keep_to.max(hi.saturating_sub(SLACK));
        for at in (start..hi).rev() {
            if (bytes[at] as char).is_whitespace() {
                hi = at;
                break;
            }
        }
    }
    format_excerpt_slice(&text[lo..hi], lo > 0, hi < n)
}

fn cut_chars(chars: &[char], mut lo: usize, mut hi: usize, keep_from: usize, keep_to: usize) -> String {
    let n = chars.len();
    if lo > 0 && !chars[lo - 1].is_whitespace() {
        let end = keep_from.min(lo + SLACK).min(n);
        for (at, &ch) in chars.iter().enumerate().take(end).skip(lo) {
            if ch.is_whitespace() {
                lo = at + 1;
                break;
            }
        }
    }
    if hi < n && !chars[hi].is_whitespace() {
        let start = keep_to.max(hi.saturating_sub(SLACK));
        for at in (start..hi).rev() {
            if chars[at].is_whitespace() {
                hi = at;
                break;
            }
        }
    }
    let slice: String = chars[lo..hi].iter().collect();
    format_excerpt_slice(&slice, lo > 0, hi < n)
}

fn match_token_against_words(
    tok_raw: &str,
    tok_is_ascii: bool,
    words: &[String],
    has_wildcard: &[bool],
    scratch: &mut String,
) -> Option<usize> {
    let mut lower_ready = false;
    for (wi, pat) in words.iter().enumerate() {
        let matched = if has_wildcard[wi] {
            if !lower_ready {
                scratch.clear();
                if tok_is_ascii {
                    scratch.push_str(tok_raw);
                    scratch.make_ascii_lowercase();
                } else {
                    for c in tok_raw.chars() {
                        for lc in c.to_lowercase() {
                            scratch.push(lc);
                        }
                    }
                }
                lower_ready = true;
            }
            crate::query_parser::glob_matches(pat, scratch)
        } else if tok_is_ascii && pat.is_ascii() {
            tok_raw.len() == pat.len() && tok_raw.eq_ignore_ascii_case(pat)
        } else {
            if !lower_ready {
                scratch.clear();
                for c in tok_raw.chars() {
                    for lc in c.to_lowercase() {
                        scratch.push(lc);
                    }
                }
                lower_ready = true;
            }
            scratch.as_str() == pat.as_str()
        };
        if matched {
            return Some(wi);
        }
    }
    None
}

/// Cut up to `width` characters around the densest window of distinct query words.
/// Input `text` should already be redacted.
pub fn excerpt(text: &str, words: &[String], width: usize) -> (String, usize) {
    if text.is_empty() {
        return (String::new(), 0);
    }
    if text.is_ascii() {
        let bytes = text.as_bytes();
        let n = bytes.len();
        if words.is_empty() {
            return (cut_ascii(text, 0, n.min(width), 0, 0), 0);
        }
        let has_wildcard: Vec<bool> = words.iter().map(|w| w.contains('*')).collect();
        let mut occ: Vec<(usize, usize, usize)> = Vec::new();
        let mut found_mask = 0u64;
        let mut found_extra: Vec<usize> = Vec::new();
        let mut scratch = String::new();
        let mut i = 0usize;
        while i < n {
            if bytes[i].is_ascii_alphanumeric() {
                let st = i;
                i += 1;
                while i < n && bytes[i].is_ascii_alphanumeric() {
                    i += 1;
                }
                if let Some(wi) =
                    match_token_against_words(&text[st..i], true, words, &has_wildcard, &mut scratch)
                {
                    occ.push((st, i, wi));
                    if wi < 64 {
                        found_mask |= 1u64 << wi;
                    } else if !found_extra.contains(&wi) {
                        found_extra.push(wi);
                    }
                }
            } else {
                i += 1;
            }
        }
        if occ.is_empty() {
            return (cut_ascii(text, 0, n.min(width), 0, 0), 0);
        }
        let (distinct, mut left, mut right) = best_window(&occ, width, words.len());
        if distinct == 0 {
            left = 0;
            right = 1;
        }
        let start = occ[left].0;
        let end = occ[right - 1].1.min(start + width);
        let span = end.saturating_sub(start);
        let lo = start.saturating_sub((width.saturating_sub(span)) / 2);
        let hi = n.min(lo + width);
        let lo = hi.saturating_sub(width);
        let found_count = found_mask.count_ones() as usize + found_extra.len();
        return (cut_ascii(text, lo, hi, start, end), found_count);
    }

    let chars: Vec<char> = text.chars().collect();
    if chars.is_empty() {
        return (String::new(), 0);
    }
    if words.is_empty() {
        return (cut_chars(&chars, 0, chars.len().min(width), 0, 0), 0);
    }

    let has_wildcard: Vec<bool> = words.iter().map(|w| w.contains('*')).collect();
    let mut occ: Vec<(usize, usize, usize)> = Vec::new();
    let mut found_mask = 0u64;
    let mut found_extra: Vec<usize> = Vec::new();
    let mut tok_buf = String::new();
    let mut scratch = String::new();
    let mut i = 0usize;
    let n = chars.len();
    while i < n {
        if chars[i].is_alphanumeric() {
            let st = i;
            tok_buf.clear();
            let mut is_ascii = true;
            while i < n && chars[i].is_alphanumeric() {
                let c = chars[i];
                if !c.is_ascii() {
                    is_ascii = false;
                }
                tok_buf.push(c);
                i += 1;
            }
            if let Some(wi) =
                match_token_against_words(&tok_buf, is_ascii, words, &has_wildcard, &mut scratch)
            {
                occ.push((st, i, wi));
                if wi < 64 {
                    found_mask |= 1u64 << wi;
                } else if !found_extra.contains(&wi) {
                    found_extra.push(wi);
                }
            }
        } else {
            i += 1;
        }
    }

    if occ.is_empty() {
        return (cut_chars(&chars, 0, chars.len().min(width), 0, 0), 0);
    }
    let (distinct, mut left, mut right) = best_window(&occ, width, words.len());
    if distinct == 0 {
        left = 0;
        right = 1;
    }
    let start = occ[left].0;
    let end = occ[right - 1].1.min(start + width);
    let span = end.saturating_sub(start);
    let lo = start.saturating_sub((width.saturating_sub(span)) / 2);
    let hi = chars.len().min(lo + width);
    let lo = hi.saturating_sub(width);
    let found_count = found_mask.count_ones() as usize + found_extra.len();
    (cut_chars(&chars, lo, hi, start, end), found_count)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn excerpt_centers_on_densest_distinct_words() {
        let text = format!(
            "{} stripe webhook signature verification works cleanly {}",
            "filler ".repeat(60),
            "tail ".repeat(60)
        );
        let words = query_words("stripe signature", true);
        let (cut, count) = excerpt(&text, &words, 100);
        assert_eq!(count, 2);
        assert!(cut.contains("stripe webhook signature"));
        assert!(cut.starts_with("... "));
        assert!(cut.ends_with(" ..."));

        // Non-ASCII + wildcard + mixed case parity check.
        let unicode_text = format!(
            "{} café Stripe_V2   WebHook\t\nSIGNATURES naïve {}",
            "word ".repeat(30),
            "end ".repeat(30)
        );
        let uwords = query_words("stripe* webhook sign*", true);
        let (ucut, ucnt) = excerpt(&unicode_text, &uwords, 80);
        assert_eq!(ucnt, 3);
        assert!(ucut.contains("Stripe_V2 WebHook SIGNATURES"));
    }

    #[test]
    fn torn_line_recovers_only_complete_top_level_messages_in_order() {
        let msg = r#"{"type":"user","message":{"role":"user","content":"first"}}"#;
        let reply = r#"{"type":"assistant","message":{"role":"assistant","content":"second"}}"#;
        let parse = |s: &str| parse_record_blocks("claude", s.as_bytes());
        let blocks = parse(&format!("{{\"text\":\"lost{msg} {reply}")).unwrap();
        assert_eq!(blocks.len(), 2);
        assert_eq!(blocks[0].text, "first");
        assert_eq!(blocks[1].text, "second");
        for prefix in ["{\"body\":  ", "[ ", "[1, "] {
            assert!(parse(&format!("{prefix}{msg}")).is_none());
        }
        assert!(parse(&format!("torn{msg}junk")).is_none());
        let overflow = msg.replacen('{', r#"{"num":1e999,"#, 1);
        let recovered = parse(&format!("torn{overflow}{reply}")).unwrap();
        assert_eq!(recovered.len(), 1);
        assert_eq!(recovered[0].text, "second");
        let invalid = msg.replace(r#""first""#, r#"[{"type":"text","text":1}]"#);
        assert!(parse(&format!("torn{invalid}")).is_none());
        assert!(parse(&format!(r#"{{"type":"api-request","body":"{msg}"#)).is_none());
        assert!(parse(&msg.repeat(1025)).is_none());
        assert!(parse(&format!("{}{msg}", "{\"".repeat(64))).is_none());
    }

    #[test]
    fn parse_claude_record_extracts_all_block_kinds() {
        let line = serde_json::json!({
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "checking webhook"},
                    {"type": "text", "text": "verified signature"},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}
                ]
            }
        })
        .to_string();
        let blocks = parse_record_blocks("claude", line.as_bytes()).unwrap();
        assert_eq!(blocks.len(), 3);
        assert_eq!(blocks[0].kind, "thinking");
        assert_eq!(blocks[1].kind, "assistant_text");
        assert_eq!(blocks[2].kind, "tool_input");
    }

    #[test]
    fn parse_omp_record_extracts_user_assistant_tool_call_and_tool_result() {
        let user_line = serde_json::json!({
            "type": "message",
            "message": {
                "role": "user",
                "content": "fix the continuity check"
            }
        })
        .to_string();
        let user_blocks = parse_record_blocks("omp", user_line.as_bytes()).unwrap();
        assert_eq!(user_blocks.len(), 1);
        assert_eq!(user_blocks[0].role, "user");
        assert_eq!(user_blocks[0].kind, "user_prompt");
        assert_eq!(user_blocks[0].text, "fix the continuity check");

        let assistant_line = serde_json::json!({
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "inspecting title slot"},
                    {"type": "text", "text": "masking first 256 bytes"},
                    {"type": "toolCall", "id": "call_1", "name": "bash", "arguments": {"command": "pytest"}}
                ]
            }
        })
        .to_string();
        let assistant_blocks = parse_record_blocks("omp", assistant_line.as_bytes()).unwrap();
        assert_eq!(assistant_blocks.len(), 3);
        assert_eq!(assistant_blocks[0].kind, "thinking");
        assert_eq!(assistant_blocks[1].kind, "assistant_text");
        assert_eq!(assistant_blocks[2].kind, "tool_input");
        assert!(assistant_blocks[2].text.contains("bash"));
        assert!(assistant_blocks[2].text.contains("pytest"));

        let result_line = serde_json::json!({
            "type": "message",
            "message": {
                "role": "toolResult",
                "toolCallId": "call_1",
                "content": [{"type": "text", "text": "3 passed"}]
            }
        })
        .to_string();
        let result_blocks = parse_record_blocks("omp", result_line.as_bytes()).unwrap();
        assert_eq!(result_blocks.len(), 1);
        assert_eq!(result_blocks[0].role, "tool");
        assert_eq!(result_blocks[0].kind, "tool_output");
        assert_eq!(result_blocks[0].text, "3 passed");
    }
}
