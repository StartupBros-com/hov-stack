//! Exact Rust port of `scripts/session-search-cards.py` BM25F file-card scoring,
//! weighted rank fusion, clean boilerplate-stripped title extraction, and card embedding text.

use std::borrow::Cow;
use std::collections::{BTreeSet, HashMap};
use std::io::Read;
use std::sync::OnceLock;

use flate2::read::ZlibDecoder;
use regex::Regex;
use rusqlite::Connection;
use serde::de::{DeserializeSeed, Deserializer, IgnoredAny, MapAccess, Visitor};
use serde::Deserialize;

use crate::redact::redact;

pub const FIELDS: [&str; 6] = [
    "title",
    "first_user",
    "users",
    "assistant",
    "last_assistant",
    "tool",
];
pub const WEIGHTS: [f64; 6] = [3.0, 2.0, 1.0, 1.0, 1.0, 0.3];
pub const CARD_FIRST: usize = 6000;
pub const CARD_USER: usize = 1000;
pub const CARD_LAST: usize = 4000;
pub const TITLE_CHARS: usize = 100;
pub const ENDING_CHARS: usize = 200;

#[derive(Debug, Clone, Deserialize)]
pub struct CardSampler {
    #[serde(default)]
    pub kept: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CardAccumulator {
    pub first: Option<String>,
    #[serde(default)]
    pub users: Vec<String>,
    #[serde(default)]
    pub last: String,
    #[serde(default)]
    pub assistant: Option<CardSampler>,
}

#[derive(Debug, Clone)]
pub struct CardStatus {
    pub usable: bool,
    pub n: i64,
    pub revision: i64,
    pub totals: [i64; 6],
}

fn card_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[a-z0-9]+(?:-[a-z0-9]+)*").expect("valid card token regex"))
}

/// Exact port of `session-search-cards.py:query_terms()`.
pub fn query_terms(query: &str) -> Vec<String> {
    let lower = query.to_lowercase();
    let mut set = BTreeSet::new();
    for m in card_token_re().find_iter(&lower) {
        let w = m.as_str();
        if w.len() > 256 {
            continue;
        }
        set.insert(w.to_string());
        if w.contains('-') {
            for part in w.split('-') {
                set.insert(part.to_string());
            }
        }
    }
    set.into_iter().collect()
}

pub fn card_status(conn: &Connection) -> CardStatus {
    let fallback = CardStatus {
        usable: false,
        n: 0,
        revision: 0,
        totals: [0; 6],
    };
    let meta: Option<(i64, i64, i64, i64, i64, i64)> = conn
        .query_row(
            "SELECT m.version, m.n, m.revision, r.version, r.cards, r.dirty \
             FROM card_meta m LEFT JOIN card_completion r ON r.id = m.id WHERE m.id = 1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?)),
        )
        .ok();
    let Some((mv, n, rev, rv, cards, dirty)) = meta else {
        return fallback;
    };
    if mv != 1 || rv != 1 || n != cards || dirty != 0 {
        return fallback;
    }
    let mut totals = [0i64; 6];
    let mut seen = [false; 6];
    let Ok(mut stmt) = conn.prepare("SELECT field, tokens FROM card_totals LIMIT 7") else {
        return fallback;
    };
    let Ok(rows) = stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))) else {
        return fallback;
    };
    for row in rows.flatten() {
        let (field, toks) = row;
        if toks < 0 {
            return fallback;
        }
        if let Some(idx) = FIELDS.iter().position(|&f| f == field) {
            totals[idx] = toks;
            seen[idx] = true;
        }
    }
    if !seen.iter().all(|&s| s) {
        return fallback;
    }
    CardStatus {
        usable: true,
        n,
        revision: rev,
        totals,
    }
}

fn decompress_zlib_into(blob: &[u8], max_bytes: usize, out: &mut Vec<u8>) -> bool {
    out.clear();
    let mut dec = ZlibDecoder::new(blob);
    let mut buf = [0u8; 16 * 1024];
    loop {
        match dec.read(&mut buf) {
            Ok(0) => return true,
            Ok(n) => {
                if out.len() + n > max_bytes {
                    return false;
                }
                out.extend_from_slice(&buf[..n]);
            }
            Err(_) => return false,
        }
    }
}

fn decompress_zlib(blob: &[u8], max_bytes: usize) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    if decompress_zlib_into(blob, max_bytes, &mut out) {
        Some(out)
    } else {
        None
    }
}

/// Zero-allocation streaming deserializer over `analyzed` JSON blobs (`{field: {token: count}}`).
/// Sums per-field token lengths and extracts counts only for query terms, avoiding allocating
/// thousands of `HashMap`/`String` entries per candidate card.
struct AnalyzedFieldSeed<'a> {
    terms: &'a [String],
    max_term_len: usize,
    total_len: &'a mut i64,
    term_counts: &'a mut [i64],
}

impl<'de> DeserializeSeed<'de> for AnalyzedFieldSeed<'_> {
    type Value = ();

    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<(), D::Error> {
        struct FieldMapVisitor<'a> {
            terms: &'a [String],
            max_term_len: usize,
            total_len: &'a mut i64,
            term_counts: &'a mut [i64],
        }

        impl<'de> Visitor<'de> for FieldMapVisitor<'_> {
            type Value = ();

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("token count map")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<(), A::Error> {
                while let Some(key) = map.next_key::<Cow<'de, str>>()? {
                    let cnt: i64 = map.next_value()?;
                    *self.total_len += cnt;
                    if key.len() <= self.max_term_len {
                        let k = key.as_ref();
                        for (ti, term) in self.terms.iter().enumerate() {
                            if term.as_str() == k {
                                self.term_counts[ti] = cnt;
                                break;
                            }
                        }
                    }
                }
                Ok(())
            }
        }

        deserializer.deserialize_map(FieldMapVisitor {
            terms: self.terms,
            max_term_len: self.max_term_len,
            total_len: self.total_len,
            term_counts: self.term_counts,
        })
    }
}

struct AnalyzedDocSeed<'a> {
    terms: &'a [String],
    max_term_len: usize,
    lengths: &'a mut [i64; 6],
    /// Flattened `[field_idx * terms.len() + term_idx]` counts.
    counts: &'a mut [i64],
}

impl<'de> DeserializeSeed<'de> for AnalyzedDocSeed<'_> {
    type Value = ();

    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<(), D::Error> {
        struct DocMapVisitor<'a> {
            terms: &'a [String],
            max_term_len: usize,
            lengths: &'a mut [i64; 6],
            counts: &'a mut [i64],
        }

        impl<'de> Visitor<'de> for DocMapVisitor<'_> {
            type Value = ();

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("analyzed fields map")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<(), A::Error> {
                let n_terms = self.terms.len();
                while let Some(fname) = map.next_key::<Cow<'de, str>>()? {
                    if let Some(fi) = FIELDS.iter().position(|&f| f == fname.as_ref()) {
                        let start = fi * n_terms;
                        map.next_value_seed(AnalyzedFieldSeed {
                            terms: self.terms,
                            max_term_len: self.max_term_len,
                            total_len: &mut self.lengths[fi],
                            term_counts: &mut self.counts[start..start + n_terms],
                        })?;
                    } else {
                        let _ = map.next_value::<IgnoredAny>()?;
                    }
                }
                Ok(())
            }
        }

        deserializer.deserialize_map(DocMapVisitor {
            terms: self.terms,
            max_term_len: self.max_term_len,
            lengths: self.lengths,
            counts: self.counts,
        })
    }
}

fn score_analyzed_blob(
    analyzed_blob: &[u8],
    terms: &[String],
    max_term_len: usize,
    idfs: &[f64],
    averages: &[f64; 6],
    scratch: &mut Vec<u8>,
    counts: &mut Vec<i64>,
) -> f64 {
    if !decompress_zlib_into(analyzed_blob, 2 * 1024 * 1024, scratch) {
        return 0.0;
    }
    let n_terms = terms.len();
    let mut lengths = [0i64; 6];
    counts.clear();
    counts.resize(6 * n_terms, 0);

    let mut de = serde_json::Deserializer::from_slice(scratch);
    let seed = AnalyzedDocSeed {
        terms,
        max_term_len,
        lengths: &mut lengths,
        counts: counts.as_mut_slice(),
    };
    if seed.deserialize(&mut de).is_err() || de.end().is_err() {
        return 0.0;
    }

    let mut total_score = 0.0f64;
    for t_idx in 0..n_terms {
        let mut tf = 0.0f64;
        for i in 0..6 {
            let cnt = counts[i * n_terms + t_idx];
            if cnt > 0 {
                tf += WEIGHTS[i] * (cnt as f64)
                    / (0.25 + 0.75 * (lengths[i] as f64) / averages[i]);
            }
        }
        if tf > 0.0 {
            total_score += idfs[t_idx] * tf / (1.2 + tf);
        }
    }
    total_score
}

/// Fast parallel batched BM25F card scoring over `analyzed` blobs only (never touches
/// `accumulator` blobs for candidates that don't make the final page!).
pub fn score_cards(
    conn: &Connection,
    status: &CardStatus,
    files: &[String],
    query: &str,
) -> Vec<f64> {
    let mut scores = vec![0.0f64; files.len()];
    if !status.usable || files.is_empty() {
        return scores;
    }

    let terms = query_terms(query);
    if terms.is_empty() {
        return scores;
    }
    let mut df_map: HashMap<String, i64> = HashMap::with_capacity(terms.len());
    {
        let placeholders = vec!["?"; terms.len()].join(",");
        let sql = format!("SELECT term, files FROM card_df WHERE term IN ({placeholders})");
        if let Ok(mut stmt) = conn.prepare(&sql) {
            if let Ok(rows) = stmt.query_map(rusqlite::params_from_iter(terms.iter()), |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
            }) {
                for row in rows.flatten() {
                    df_map.insert(row.0, row.1);
                }
            }
        }
    }

    let n_f = status.n.max(1) as f64;
    let mut averages = [1e-9f64; 6];
    for i in 0..6 {
        if status.totals[i] > 0 {
            averages[i] = status.totals[i] as f64 / n_f;
        }
    }
    let idfs: Vec<f64> = terms
        .iter()
        .map(|t| {
            let freq = *df_map.get(t).unwrap_or(&0) as f64;
            (1.0 + (status.n as f64 - freq + 0.5) / (freq + 0.5)).ln()
        })
        .collect();

    let mut file_to_indices: HashMap<&str, Vec<usize>> = HashMap::with_capacity(files.len());
    for (idx, f) in files.iter().enumerate() {
        file_to_indices.entry(f.as_str()).or_default().push(idx);
    }

    let unique_files: Vec<&str> = file_to_indices.keys().copied().collect();
    let mut raw_blobs: Vec<(String, Vec<u8>)> = Vec::with_capacity(unique_files.len());
    for chunk in unique_files.chunks(200) {
        let placeholders = vec!["?"; chunk.len()].join(",");
        let sql = format!("SELECT file, analyzed FROM file_cards WHERE file IN ({placeholders})");
        let Ok(mut stmt) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(rows) = stmt.query_map(rusqlite::params_from_iter(chunk.iter()), |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, Vec<u8>>(1)?))
        }) else {
            continue;
        };
        for row in rows.flatten() {
            raw_blobs.push(row);
        }
    }

    let max_term_len = terms.iter().map(|t| t.len()).max().unwrap_or(0);
    let n_blobs = raw_blobs.len();
    let threads = std::thread::available_parallelism()
        .map(|p| p.get())
        .unwrap_or(4)
        .clamp(1, 8)
        .min(n_blobs.div_ceil(16).max(1));

    let computed: Vec<(&str, f64)> = if threads <= 1 || n_blobs < 16 {
        let mut scratch = Vec::with_capacity(64 * 1024);
        let mut counts = Vec::with_capacity(6 * terms.len());
        raw_blobs
            .iter()
            .map(|(f, blob)| {
                (
                    f.as_str(),
                    score_analyzed_blob(
                        blob,
                        &terms,
                        max_term_len,
                        &idfs,
                        &averages,
                        &mut scratch,
                        &mut counts,
                    ),
                )
            })
            .collect()
    } else {
        let chunk_size = n_blobs.div_ceil(threads);
        std::thread::scope(|s| {
            let mut handles = Vec::with_capacity(threads);
            for slice in raw_blobs.chunks(chunk_size) {
                let terms_ref = &terms;
                let idfs_ref = &idfs;
                let avg_ref = &averages;
                handles.push(s.spawn(move || {
                    let mut scratch = Vec::with_capacity(64 * 1024);
                    let mut counts = Vec::with_capacity(6 * terms_ref.len());
                    slice
                        .iter()
                        .map(|(f, blob)| {
                            (
                                f.as_str(),
                                score_analyzed_blob(
                                    blob,
                                    terms_ref,
                                    max_term_len,
                                    idfs_ref,
                                    avg_ref,
                                    &mut scratch,
                                    &mut counts,
                                ),
                            )
                        })
                        .collect::<Vec<_>>()
                }));
            }
            handles
                .into_iter()
                .flat_map(|h| h.join().unwrap_or_default())
                .collect()
        })
    };

    for (file, sc) in computed {
        if let Some(indices) = file_to_indices.get(file) {
            for &idx in indices {
                scores[idx] = sc;
            }
        }
    }

    scores
}

pub fn load_accumulators(
    conn: &Connection,
    files: &[String],
) -> HashMap<String, CardAccumulator> {
    let mut out = HashMap::new();
    if files.is_empty() {
        return out;
    }
    for chunk in files.chunks(200) {
        let placeholders = vec!["?"; chunk.len()].join(",");
        let sql = format!("SELECT file, accumulator FROM file_cards WHERE file IN ({placeholders})");
        let Ok(mut stmt) = conn.prepare(&sql) else {
            continue;
        };
        let Ok(rows) = stmt.query_map(rusqlite::params_from_iter(chunk.iter()), |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get_ref(1)?.as_bytes().ok().map(|b| b.to_vec()),
                r.get_ref(1)?.as_str().ok().map(|s| s.to_string()),
            ))
        }) else {
            continue;
        };
        for row in rows.flatten() {
            let (file, acc_bytes, acc_str) = row;
            let raw = if let Some(b) = acc_bytes {
                match decompress_zlib(&b, 512 * 1024) {
                    Some(v) => v,
                    None => continue,
                }
            } else if let Some(s) = acc_str {
                s.into_bytes()
            } else {
                continue;
            };
            if let Ok(acc) = serde_json::from_slice::<CardAccumulator>(&raw) {
                out.insert(file, acc);
            }
        }
    }
    out
}

/// Exact port of `session-search-cards.py:fuse()` — weighted rank fusion (k=10, lambda=0.5)
/// over the first `min(len, 120)` candidates.
pub fn fuse_indices(len: usize, card_scores: &[f64]) -> Vec<usize> {
    let count = len.min(120).min(card_scores.len());
    let mut by_card: Vec<usize> = (0..count).collect();
    by_card.sort_by(|&a, &b| {
        card_scores[b]
            .total_cmp(&card_scores[a])
            .then_with(|| a.cmp(&b))
    });
    let mut card_rank = vec![0usize; count];
    for (rank0, &idx) in by_card.iter().enumerate() {
        card_rank[idx] = rank0 + 1;
    }
    let mut fused: Vec<usize> = (0..count).collect();
    fused.sort_by(|&a, &b| {
        let sa = 1.0 / (10.0 + (a + 1) as f64) + 1.0 / (10.0 + card_rank[a] as f64);
        let sb = 1.0 / (10.0 + (b + 1) as f64) + 1.0 / (10.0 + card_rank[b] as f64);
        sb.total_cmp(&sa).then_with(|| a.cmp(&b))
    });
    fused.extend(count..len);
    fused
}

/// Drop the potentially truncated last word when text was stored capped at `cap` chars.
pub fn uncut(text: &str, cap: usize) -> &str {
    if text.chars().count() < cap {
        return text;
    }
    text.trim_end_matches(|c: char| !c.is_whitespace())
}

const SKIP_TAGS: &[&str] = &[
    "system-reminder",
    "local-command-stdout",
    "local-command-stderr",
    "local-command-caveat",
    "command-message",
    "command-name",
    "command-stdout",
    "task-notification",
    "user-prompt-submit-hook",
    "environment_context",
    "user_instructions",
    "bash-stdout",
    "bash-stderr",
    "bash-input",
    "ADDITIONAL_METADATA",
    "USER_SETTINGS_CHANGE",
];

const LIFT_TAGS: &[&str] = &["command-args", "user_query", "task", "USER_REQUEST"];

struct TitleRules {
    wrapper: Regex,
    html_comment: Regex,
    boilerplate: Regex,
}

fn title_rules() -> &'static TitleRules {
    static R: OnceLock<TitleRules> = OnceLock::new();
    R.get_or_init(|| TitleRules {
        wrapper: Regex::new(
            r"(?i)^\s*(?:<[^>]{1,80}>.*|\[Request interrupted.*|\[Workflow harness.*|Caveat:.*|This session is being continued.*|Earlier conversation context is saved at .*|Base directory for this skill.*|#+\s*$|[-=*_`~\s]*)$",
        )
        .expect("valid wrapper regex"),
        html_comment: Regex::new(r"(?s)<!--.*?-->").expect("valid html_comment regex"),
        boilerplate: Regex::new(
            r"(?i)^\s*(?:You are (?:a |an |the )?(?:project-standards |one independent|read-only )?(?:reviewer|runner|verifier|auditor|scout)|Read your persona spec|Audit this change against|Local tooling on this machine\.\*\*)",
        )
        .expect("valid boilerplate regex"),
    })
}

fn strip_tag_block(text: &str, tag: &str) -> String {
    let open = format!("<{tag}>");
    let close = format!("</{tag}>");
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(s) = rest.find(&open) {
        out.push_str(&rest[..s]);
        let after_open = &rest[s + open.len()..];
        if let Some(e) = after_open.find(&close) {
            rest = &after_open[e + close.len()..];
        } else {
            return out;
        }
    }
    out.push_str(rest);
    out
}

fn extract_tag_inner<'a>(text: &'a str, tag: &str) -> Option<&'a str> {
    let open = format!("<{tag}>");
    let close = format!("</{tag}>");
    let s = text.find(&open)?;
    let after = &text[s + open.len()..];
    let e = after.find(&close)?;
    let inner = after[..e].trim();
    if inner.is_empty() {
        None
    } else {
        Some(inner)
    }
}

pub fn meaningful_lines(raw: &str, skip_boilerplate: bool) -> Vec<String> {
    let r = title_rules();
    let mut text = raw.to_string();
    for &tag in LIFT_TAGS {
        if let Some(inner) = extract_tag_inner(&text, tag) {
            text = format!("{inner}\n{text}");
            break;
        }
    }
    for &tag in SKIP_TAGS {
        if text.contains(tag) {
            text = strip_tag_block(&text, tag);
        }
    }
    if text.contains("<!--") {
        text = r.html_comment.replace_all(&text, "").into_owned();
    }
    let mut out = Vec::new();
    for line in text.split('\n') {
        let compact: String = line.split_whitespace().collect::<Vec<_>>().join(" ");
        if compact.len() < 8 || r.wrapper.is_match(&compact) {
            continue;
        }
        if skip_boilerplate && r.boilerplate.is_match(&compact) {
            continue;
        }
        if compact.chars().any(|c| c.is_alphanumeric()) {
            let trimmed = compact.trim_start_matches(['#', '>', '*', '-', ' ']);
            if trimmed.len() >= 8 {
                out.push(trimmed.to_string());
            }
        }
    }
    out
}

pub fn clean_title(acc: &CardAccumulator, do_redact: bool) -> Option<String> {
    let mut texts: Vec<String> = Vec::with_capacity(1 + acc.users.len());
    if let Some(ref f) = acc.first {
        let u = uncut(f, CARD_FIRST);
        texts.push(if do_redact { redact(u).into_owned() } else { u.to_string() });
    }
    for user in &acc.users {
        let u = uncut(user, CARD_USER);
        texts.push(if do_redact { redact(u).into_owned() } else { u.to_string() });
    }
    // Pass 1: prefer a non-boilerplate line; Pass 2: fall back to any meaningful line.
    for skip_bp in [true, false] {
        for t in &texts {
            if let Some(line) = meaningful_lines(t, skip_bp).into_iter().next() {
                return Some(line.chars().take(TITLE_CHARS).collect());
            }
        }
    }
    None
}

pub fn clean_ending(acc: &CardAccumulator, do_redact: bool) -> Option<String> {
    if acc.last.is_empty() {
        return None;
    }
    let u = uncut(&acc.last, CARD_LAST);
    let safe = if do_redact {
        redact(u).into_owned()
    } else {
        u.to_string()
    };
    let joined = meaningful_lines(&safe, false).join(" ");
    if joined.is_empty() {
        None
    } else {
        Some(joined.chars().take(ENDING_CHARS).collect())
    }
}

/// Build a rich (~1,400 char) redacted text representation of a file card for card-level
/// dense semantic embedding (`vectors.rs`). Captures workspace, clean title, user request,
/// follow-up turns, key assistant work samples, and final outcome while excluding noisy
/// raw `tool_output` dumps.
pub fn card_embedding_text(
    acc: &CardAccumulator,
    workspace: Option<&str>,
    origin_agent: &str,
) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(ws) = workspace {
        if !ws.is_empty() {
            parts.push(format!("Workspace: {ws} ({origin_agent})"));
        }
    }
    if let Some(title) = clean_title(acc, true) {
        parts.push(format!("Title: {title}"));
    }
    if let Some(ref f) = acc.first {
        let safe = redact(uncut(f, CARD_FIRST));
        let clean: String = meaningful_lines(&safe, true)
            .into_iter()
            .take(8)
            .collect::<Vec<_>>()
            .join(" ");
        if !clean.is_empty() {
            let trunc: String = clean.chars().take(900).collect();
            parts.push(format!("Request: {trunc}"));
        }
    }
    if !acc.users.is_empty() {
        let mut follow = String::new();
        for u in acc.users.iter().take(6) {
            let safe = redact(uncut(u, CARD_USER));
            if let Some(line) = meaningful_lines(&safe, true).into_iter().next() {
                if !follow.is_empty() {
                    follow.push_str(" | ");
                }
                follow.extend(line.chars().take(180));
            }
        }
        if !follow.is_empty() {
            parts.push(format!("Followups: {follow}"));
        }
    }
    if let Some(ref asst) = acc.assistant {
        let mut notes = String::new();
        for sample in asst.kept.iter().take(3) {
            let safe = redact(sample);
            let joined = meaningful_lines(&safe, false).join(" ");
            if !joined.is_empty() {
                if !notes.is_empty() {
                    notes.push_str(" | ");
                }
                notes.extend(joined.chars().take(250));
            }
        }
        if !notes.is_empty() {
            parts.push(format!("Key work: {notes}"));
        }
    }
    if !acc.last.is_empty() {
        let safe = redact(uncut(&acc.last, CARD_LAST));
        let joined = meaningful_lines(&safe, false).join(" ");
        if !joined.is_empty() {
            let trunc: String = joined.chars().take(400).collect();
            parts.push(format!("Outcome: {trunc}"));
        }
    }
    parts.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn query_terms_splits_hyphens_matching_python() {
        assert_eq!(
            query_terms("multi-part Query"),
            vec!["multi", "multi-part", "part", "query"]
        );
    }

    #[test]
    fn clean_title_skips_toc_comments_and_reviewer_boilerplate() {
        let acc = CardAccumulator {
            first: Some(
                "<!-- TOC: Core | Prompt -->\nYou are a project-standards reviewer. Read your persona spec first.\nAudit Stripe webhook signature verification across all routes.".to_string(),
            ),
            users: vec![],
            last: String::new(),
            assistant: None,
        };
        assert_eq!(
            clean_title(&acc, true).as_deref(),
            Some("Audit Stripe webhook signature verification across all routes.")
        );
    }

    #[test]
    fn clean_title_skips_hov_router_agy_handoff_banner() {
        let acc = CardAccumulator {
            first: Some(
                "Earlier conversation context is saved at /home/user/.local/state/hov-router/agy-adapter/tmp/11c62b22404b42cc/handoff-5b82329b25afec09-68.md; read it if needed to answer the request below.\n\nwow I am surprised that model won, as it is quite far down on MTEB!".to_string(),
            ),
            users: vec![],
            last: String::new(),
            assistant: None,
        };
        assert_eq!(
            clean_title(&acc, true).as_deref(),
            Some("wow I am surprised that model won, as it is quite far down on MTEB!")
        );
    }

    #[test]
    fn fuse_indices_boosts_high_card_rank() {
        // 4 items: idx 0 has lex=1, card=4 (1/11 + 1/14 = 0.1623);
        // idx 1 has lex=2, card=1 (1/12 + 1/11 = 0.1742) -> promotes to #1.
        let order = fuse_indices(4, &[0.1, 5.0, 0.3, 0.2]);
        assert_eq!(order[0], 1);

        // Exact symmetric tie (idx 0: lex=1, card=3 vs idx 2: lex=3, card=1) breaks by lower lex rank.
        let tie = fuse_indices(3, &[0.1, 0.2, 5.0]);
        assert_eq!(tie[0], 0);
        assert_eq!(tie[1], 2);
    }

    #[test]
    fn streaming_score_analyzed_blob_matches_bm25f_reference() {
        use flate2::write::ZlibEncoder;
        use flate2::Compression;
        use std::io::Write;

        let doc = serde_json::json!({
            "title": {"stripe": 2, "webhook": 1},
            "first_user": {"stripe": 1, "other": 9},
            "users": {"retry": 3},
            "assistant": {"webhook": 4, "token": 10},
            "last_assistant": {"done": 2},
            "tool": {"stripe": 5, "curl": 15},
            "ignored_extra_field": {"stripe": 99}
        });
        let mut enc = ZlibEncoder::new(Vec::new(), Compression::default());
        enc.write_all(doc.to_string().as_bytes()).unwrap();
        let blob = enc.finish().unwrap();

        let terms = vec!["stripe".to_string(), "webhook".to_string(), "missing".to_string()];
        let idfs = vec![1.5f64, 2.2f64, 3.0f64];
        let avgs = [4.0, 10.0, 5.0, 20.0, 4.0, 25.0];
        let mut scratch = Vec::new();
        let mut counts = Vec::new();
        let got = score_analyzed_blob(&blob, &terms, 7, &idfs, &avgs, &mut scratch, &mut counts);

        let lens = [3.0, 10.0, 3.0, 14.0, 2.0, 20.0];
        let tf_stripe = WEIGHTS[0] * 2.0 / (0.25 + 0.75 * lens[0] / avgs[0])
            + WEIGHTS[1] * 1.0 / (0.25 + 0.75 * lens[1] / avgs[1])
            + WEIGHTS[5] * 5.0 / (0.25 + 0.75 * lens[5] / avgs[5]);
        let tf_webhook = WEIGHTS[0] * 1.0 / (0.25 + 0.75 * lens[0] / avgs[0])
            + WEIGHTS[3] * 4.0 / (0.25 + 0.75 * lens[3] / avgs[3]);
        let expected = idfs[0] * tf_stripe / (1.2 + tf_stripe)
            + idfs[1] * tf_webhook / (1.2 + tf_webhook);
        assert!((got - expected).abs() < 1e-12, "got={got} expected={expected}");
    }
}
