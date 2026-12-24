//! `said`: what the person at the keyboard typed, read from Claude Code's own prompt history.
//!
//! The index calls every user record a user prompt, and nearly all of that text is instructions
//! to helpers, compaction summaries and notices. `~/.claude/history.jsonl` holds only what was
//! typed, messages sent in the middle of a turn included, and is small enough to read whole.
//! Pasted text is not the person's words: it stays a `[Pasted text #1]` marker here, and `search`
//! finds it in the transcript.

use std::collections::HashSet;
use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::db::format_utc_ts;
use crate::redact::redact;

#[derive(Default)]
pub struct SaidRequest {
    pub query: String,
    pub workspace: Option<String>,
    pub session: Option<String>,
    pub since: Option<i64>,
    pub until: Option<i64>,
    pub limit: usize,
}

#[derive(Debug, Serialize)]
pub struct Said {
    pub time: String,
    pub session: String,
    pub workspace: String,
    /// How many of the asked words the message holds.
    pub words: usize,
    pub text: String,
}

#[derive(Debug, Serialize)]
pub struct SaidReport {
    pub query: String,
    pub asked_words: usize,
    /// Messages that matched as well as the ones shown.
    pub matched: usize,
    pub messages: Vec<Said>,
}

#[derive(Deserialize)]
struct Entry {
    #[serde(default)]
    display: String,
    #[serde(default)]
    timestamp: i64,
    #[serde(default)]
    project: String,
    #[serde(default, rename = "sessionId")]
    session: String,
    #[serde(default, rename = "pastedContents")]
    pasted: serde_json::Value,
}

pub fn default_history() -> PathBuf {
    let config = std::env::var_os("CLAUDE_CONFIG_DIR").map(PathBuf::from);
    config
        .unwrap_or_else(|| PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".claude"))
        .join("history.jsonl")
}

/// The words and `"quoted phrases"` of a query, lowercased, each once.
fn terms(query: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for (i, part) in query.to_lowercase().split('"').enumerate() {
        let found: Vec<String> = if i % 2 == 1 {
            vec![part.split_whitespace().collect::<Vec<_>>().join(" ")]
        } else {
            part.split_whitespace().map(str::to_string).collect()
        };
        for term in found {
            if !term.is_empty() && !out.contains(&term) {
                out.push(term);
            }
        }
    }
    out
}

/// Whether `text` holds `term` at the start of a word: `delete` finds "deleted", not "undelete".
fn holds(text: &str, term: &str) -> bool {
    text.match_indices(term).any(|(at, _)| {
        !text[..at].chars().next_back().is_some_and(char::is_alphanumeric)
            || !term.starts_with(char::is_alphanumeric)
    })
}

/// Without control characters, which could erase or restyle what a terminal shows.
fn printable(text: &str) -> String {
    text.chars().filter(|c| !c.is_control() || matches!(c, '\n' | '\t')).collect()
}

/// A message as it is shown. A control character can stand right before a token or inside one,
/// so secrets are masked before those characters go and again after, and where any stood, a
/// mask takes the rest of its word along.
fn safe(text: &str) -> String {
    let shown = printable(text);
    if shown.len() == text.len() {
        return redact(shown.trim()).into_owned();
    }
    let masked = redact(text);
    let mut parts = masked.split("<redacted>");
    let mut out = parts.next().unwrap_or_default().to_string();
    for part in parts {
        out.push_str("<redacted>");
        out.push_str(&part[part.find([' ', '\n', '\t']).unwrap_or(part.len())..]);
    }
    redact(printable(&out).trim()).into_owned()
}

/// The messages that hold the most of the asked words, newest first. No words: the newest ones.
pub fn said(history: &Path, req: &SaidRequest) -> Result<SaidReport, String> {
    let file = File::open(history)
        .map_err(|e| format!("cannot read the prompt history {}: {e}", history.display()))?;
    let terms = terms(&req.query);
    let mut hits: Vec<(usize, i64, String, Entry)> = Vec::new();
    let (mut lines, mut readable) = (0usize, 0usize);
    for line in BufReader::new(file).split(b'\n') {
        let line = line.map_err(|e| format!("cannot read {}: {e}", history.display()))?;
        lines += 1;
        let Ok(entry) = serde_json::from_slice::<Entry>(&line) else {
            continue;
        };
        readable += usize::from(!entry.display.is_empty());
        let at = entry.timestamp / 1000;
        if req.since.is_some_and(|s| at < s)
            || req.until.is_some_and(|u| at > u)
            || req.session.as_ref().is_some_and(|s| !entry.session.starts_with(s.as_str()))
            || req.workspace.as_ref().is_some_and(|w| !entry.project.contains(w.as_str()))
            || entry.display.trim().is_empty()
        {
            continue;
        }
        let text = entry.display.to_lowercase();
        let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
        let words = terms.iter().filter(|t| holds(&text, t)).count();
        if words > 0 || terms.is_empty() {
            hits.push((words, at, text, entry));
        }
    }
    if lines > 0 && readable == 0 {
        return Err(format!(
            "no message could be read from {}: its format may have changed",
            history.display()
        ));
    }
    let best = hits.iter().map(|h| h.0).max().unwrap_or(0);
    hits.retain(|h| h.0 == best);
    hits.sort_by_key(|h| std::cmp::Reverse(h.1));
    // A message repeated in a session is shown once, at the last time it was sent.
    let mut seen: HashSet<(String, String, String)> = HashSet::new();
    hits.retain(|(_, _, text, e)| {
        seen.insert((e.session.clone(), text.clone(), e.pasted.to_string()))
    });
    Ok(SaidReport {
        query: req.query.clone(),
        asked_words: terms.len(),
        matched: hits.len(),
        messages: hits
            .into_iter()
            .take(req.limit)
            .map(|(words, at, _, entry)| Said {
                time: format_utc_ts(at),
                session: entry.session,
                workspace: entry.project,
                words,
                text: safe(&entry.display),
            })
            .collect(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_typed_messages_by_word_phrase_date_and_place() {
        let path = std::env::temp_dir().join(format!("hov-said-{}.jsonl", std::process::id()));
        // Assembled here so that no literal key sits in the repo.
        let undelete = format!(
            r#"{{"display":"undelete it, key {}{}","timestamp":4000000,"project":"/w/b"}}"#,
            "ghp_",
            "Q7f".repeat(12)
        );
        // A stray control character right before a token, and one inside it.
        let hidden = format!(
            r#"{{"display":"the key\r{0}{1} and \u001b[32m{0}{1} and gh\u0007p_{1} and {0}{1}\u0007{1}","timestamp":60000,"project":"/w/d"}}"#,
            "ghp_",
            "K3k".repeat(12)
        );
        let rows = [
            hidden.as_str(),
            r#"{"display":"ran the cleanup command!","timestamp":2000000,"project":"/w/a","sessionId":"s1"}"#,
            r#"{"display":"ran the cleanup command!","timestamp":2001000,"project":"/w/a","sessionId":"s1"}"#,
            r#"{"display":"are we good to delete the frozen data?","timestamp":3000000,"project":"/w/b","sessionId":"s2"}"#,
            undelete.as_str(),
            "not json",
            r#"{"display":" ","timestamp":5000000,"project":"/w/b","sessionId":"s2"}"#,
            r#"{"display":"go\u001b[2J ahead","timestamp":100000,"project":"/w/c","sessionId":"s3"}"#,
            r#"{"display":"[Pasted text #1]","timestamp":200000,"project":"/w/c","sessionId":"s3","pastedContents":{"1":{"content":"a"}}}"#,
            r#"{"display":"[Pasted text #1]","timestamp":300000,"project":"/w/c","sessionId":"s3","pastedContents":{"1":{"content":"b"}}}"#,
            r#"{"display":"go\u001b[2J ahead","timestamp":400000,"project":"/w/c","sessionId":"s3"}"#,
        ];
        std::fs::write(&path, rows.join("\n")).unwrap();
        let ask = |query: &str, edit: fn(&mut SaidRequest)| {
            let mut req = SaidRequest { query: query.into(), limit: 10, ..Default::default() };
            edit(&mut req);
            said(&path, &req).unwrap()
        };
        let texts = |r: &SaidReport| r.messages.iter().map(|m| m.text.clone()).collect::<Vec<_>>();

        // A repeated message stands at its last sending, and two pastes are two messages.
        let c = ask("", |r| r.session = Some("s3".into()));
        assert_eq!(texts(&c), ["go[2J ahead", "[Pasted text #1]", "[Pasted text #1]"]);
        assert_eq!(c.messages[0].time, "1970-01-01T00:06:40Z");
        // Word starts match.
        assert_eq!(texts(&ask("CLEAN command", |_| ())), ["ran the cleanup command!"]);
        let deleted = ask("delete", |_| ());
        assert_eq!((deleted.matched, deleted.messages[0].session.as_str()), (1, "s2"));
        // With no message holding every word, the closest ones are shown and say so.
        let part = ask("delete frozen cass", |_| ());
        assert_eq!((part.asked_words, part.messages[0].words), (3, 2));
        assert!(texts(&ask("\"cleanup ran\"", |_| ())).is_empty());
        assert_eq!(ask("\"the  cleanup\"", |_| ()).matched, 1);
        // No words: everything, newest first, with secrets taken out.
        let all = ask("", |_| ());
        assert_eq!(all.matched, 7);
        assert!(!all.messages[0].text.contains("Q7f"));
        assert!(!all.messages.iter().any(|m| m.text.contains("K3k")));
        assert_eq!(ask("", |r| r.workspace = Some("/w/a".into())).matched, 1);
        assert_eq!(ask("", |r| r.session = Some("s2".into())).matched, 1);
        assert_eq!(ask("", |r| (r.since, r.until) = (Some(2500), Some(3500))).matched, 1);
        assert_eq!(ask("", |r| r.limit = 1).messages.len(), 1);
        std::fs::write(&path, r#"{"text":"another format"}"#).unwrap();
        assert!(said(&path, &SaidRequest::default()).unwrap_err().contains("format"));
        let _ = std::fs::remove_file(&path);
    }
}
