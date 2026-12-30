//! Read-only SQLite access to `driver.sqlite3` (index metadata, file cards, seek checkpoints,
//! echo blocks) and `session-archive/state.sqlite3` (canonical archive paths & integrity).

use std::collections::{BTreeMap, HashMap, HashSet};
use std::env;
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct StreamMeta {
    pub file: String,
    pub agent: String,
    /// Normalized originating agent: separates legacy cassdb imports (`cursor`, `grok`,
    /// `opencode`, `antigravity`) from real `claude` sessions while keeping `parser_agent`
    /// for JSONL block decoding.
    pub origin_agent: String,
    pub parser_agent: String,
    pub key: String,
    pub version: i64,
    pub session: String,
    pub cwd: Option<String>,
    pub store_off: i64,
    pub content_off: i64,
    pub lines: i64,
    pub first_ts: i64,
    pub last_ts: i64,
    pub docs: i64,
}

#[derive(Debug, Clone, Copy)]
pub struct SeekCheckpoint {
    pub store_off: i64,
    pub content_off: i64,
    pub first_line: usize,
    pub skip_partial: bool,
}

impl Default for SeekCheckpoint {
    fn default() -> Self {
        Self {
            store_off: 0,
            content_off: 0,
            first_line: 1,
            skip_partial: false,
        }
    }
}

#[derive(Debug, Clone, Copy)]
pub struct StatusCounts {
    pub streams: i64,
    pub docs: i64,
    pub frame_offsets: i64,
    pub echo_blocks: i64,
    pub file_cards: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct IndexStats {
    pub streams: i64,
    pub docs: i64,
    pub content_bytes: i64,
    pub frame_offsets: i64,
    pub echo_blocks: i64,
    pub file_cards: i64,
    pub by_origin_agent: BTreeMap<String, AgentStat>,
    pub top_workspaces: Vec<WorkspaceStat>,
    pub recent_days: Vec<DayStat>,
}

#[derive(Debug, Clone, Serialize)]
pub struct AgentStat {
    pub streams: i64,
    pub docs: i64,
    pub raw_bytes: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct WorkspaceStat {
    pub workspace: String,
    pub sessions: i64,
    pub docs: i64,
    pub last_ts: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct DayStat {
    pub day: String,
    pub streams: i64,
    pub docs: i64,
}

#[derive(Debug, Clone, Serialize)]
pub struct SessionSummary {
    pub session: String,
    pub file: String,
    pub agent: String,
    pub origin_agent: String,
    pub cwd: Option<String>,
    pub first_ts: i64,
    pub last_ts: i64,
    pub docs: i64,
    pub lines: i64,
    pub title: Option<String>,
}

/// Separate the originating agent label from the JSONL parser shape.
/// E.g. `claude-cassdb-cursor` -> origin `"cursor"`, parser `"claude"`.
pub fn split_agent(agent: &str) -> (String, String) {
    if let Some(rest) = agent.strip_prefix("claude-cassdb-") {
        return (rest.to_string(), "claude".to_string());
    }
    if let Some(base) = agent.strip_suffix("-cassdb") {
        return (base.to_string(), base.to_string());
    }
    if let Some(base) = agent.strip_suffix("-runtime") {
        return (base.to_string(), base.to_string());
    }
    let parser = agent.split('-').next().unwrap_or(agent).to_string();
    (agent.to_string(), parser)
}

pub fn default_xdg_data_home() -> PathBuf {
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.trim().is_empty() {
            return PathBuf::from(xdg);
        }
    }
    let home = env::var("HOME").unwrap_or_else(|_| ".".to_string());
    PathBuf::from(home).join(".local").join("share")
}

pub fn default_index_dir() -> PathBuf {
    if let Ok(dir) = env::var("HOV_SEARCH_DIR").or_else(|_| env::var("SESSION_SEARCH_DIR")) {
        if !dir.trim().is_empty() {
            return PathBuf::from(dir);
        }
    }
    default_xdg_data_home().join("session-search-tantivy")
}

pub fn default_archive_dir() -> PathBuf {
    if let Ok(dir) = env::var("HOV_ARCHIVE_DIR").or_else(|_| env::var("SESSION_ARCHIVE_DIR")) {
        if !dir.trim().is_empty() {
            return PathBuf::from(dir);
        }
    }
    default_xdg_data_home().join("session-archive")
}

pub fn archive_path_for(store_dir: &Path, agent: &str, key: &str, version: i64) -> PathBuf {
    let prefix: String = key.chars().take(2).collect();
    let suffix = if version == 1 {
        ".zst".to_string()
    } else {
        format!(".v{version}.zst")
    };
    store_dir
        .join("data")
        .join(agent)
        .join(prefix)
        .join(format!("{key}{suffix}"))
}

pub fn open_readonly(path: &Path) -> rusqlite::Result<Connection> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_millis(2000))?;
    let _ = conn.pragma_update(None, "mmap_size", 268_435_456i64);
    Ok(conn)
}

#[derive(Debug, Clone)]
pub enum ResolvedFileFilter {
    /// Exclude-only filter: all files EXCEPT these are eligible.
    Deny(HashSet<String>),
    /// Positive allow-list of files matching the requested filters.
    Allow(HashSet<String>),
}

pub struct DriverDb {
    pub conn: Connection,
}

/// What `timeline` needs of one transcript.
pub struct StreamActivity {
    /// A helper's transcript, not the session's own.
    pub helper: bool,
    pub origin_agent: String,
    pub session: String,
    pub cwd: String,
    pub docs: i64,
    pub last_ts: i64,
}

impl DriverDb {
    pub fn open(index_dir: &Path) -> rusqlite::Result<Self> {
        let conn = open_readonly(&index_dir.join("driver.sqlite3"))?;
        Ok(Self { conn })
    }

    /// Resolve a narrowed search request's stream-level filters (`agents`, `workspaces`,
    /// `since`, `until`, `exclude_sessions`) into a file-level Allow/Deny set so Tantivy
    /// can evaluate filters inside its fast-field segment collectors instead of
    /// exponentially overfetching and decompressing unfiltered docstore hits.
    pub fn resolve_file_filter(
        &self,
        agents: &[String],
        workspaces: &[String],
        since: Option<i64>,
        until: Option<i64>,
        exclude_sessions: &[String],
    ) -> rusqlite::Result<Option<ResolvedFileFilter>> {
        let has_positive = !agents.is_empty()
            || !workspaces.is_empty()
            || since.is_some()
            || until.is_some();
        if !has_positive {
            if exclude_sessions.is_empty() {
                return Ok(None);
            }
            let mut denied = HashSet::new();
            for chunk in exclude_sessions.chunks(400) {
                let placeholders = vec!["?"; chunk.len()].join(",");
                let sql = format!("SELECT file FROM streams WHERE session IN ({placeholders})");
                let mut stmt = self.conn.prepare(&sql)?;
                let rows = stmt.query_map(rusqlite::params_from_iter(chunk.iter()), |r| {
                    r.get::<_, String>(0)
                })?;
                for row in rows {
                    denied.insert(row?);
                }
            }
            return Ok(if denied.is_empty() {
                None
            } else {
                Some(ResolvedFileFilter::Deny(denied))
            });
        }

        self.matching_files(agents, workspaces, since, until, exclude_sessions)
            .map(Some)
    }

    /// A positive set also excludes stale vectors whose stream is no longer present.
    pub fn matching_files(
        &self,
        agents: &[String],
        workspaces: &[String],
        since: Option<i64>,
        until: Option<i64>,
        exclude_sessions: &[String],
    ) -> rusqlite::Result<ResolvedFileFilter> {
        let mut clauses: Vec<String> = Vec::new();
        let mut params_vec: Vec<rusqlite::types::Value> = Vec::new();

        let wanted_agents_lower: Vec<String> = agents.iter().map(|a| a.to_lowercase()).collect();
        if !wanted_agents_lower.is_empty() {
            let mut raw_cands: Vec<String> = Vec::with_capacity(wanted_agents_lower.len() * 4);
            let mut seen_cands: HashSet<String> = HashSet::new();
            for al in &wanted_agents_lower {
                for cand in [
                    al.clone(),
                    format!("claude-cassdb-{al}"),
                    format!("{al}-cassdb"),
                    format!("{al}-runtime"),
                ] {
                    if seen_cands.insert(cand.clone()) {
                        raw_cands.push(cand);
                    }
                }
            }
            clauses.push("lower(agent) IN (SELECT value FROM json_each(?))".into());
            params_vec.push(serde_json::json!(raw_cands).to_string().into());
        }

        match workspaces {
            [] => {}
            [only] => {
                clauses.push("instr(COALESCE(cwd, ''), ?) > 0".into());
                params_vec.push(only.clone().into());
            }
            many => {
                // One parameter, not an OR tree that can exceed SQLite's depth limit.
                clauses.push(
                    "EXISTS (SELECT 1 FROM json_each(?) WHERE instr(COALESCE(cwd, ''), value) > 0)"
                        .into(),
                );
                params_vec.push(serde_json::json!(many).to_string().into());
            }
        }

        if let Some(s) = since {
            clauses.push("last_ts > 0 AND last_ts >= ?".to_string());
            params_vec.push(rusqlite::types::Value::Integer(s));
        }

        if let Some(u) = until {
            clauses.push("first_ts > 0 AND first_ts <= ?".to_string());
            params_vec.push(rusqlite::types::Value::Integer(u));
        }

        if !exclude_sessions.is_empty() {
            clauses.push("session NOT IN (SELECT value FROM json_each(?))".into());
            params_vec.push(serde_json::json!(exclude_sessions).to_string().into());
        }
        let mut sql = "SELECT file, agent FROM streams".to_string();
        if !clauses.is_empty() {
            sql.push_str(" WHERE ");
            sql.push_str(&clauses.join(" AND "));
        }
        let mut stmt = self.conn.prepare(&sql)?;
        let rows = stmt.query_map(rusqlite::params_from_iter(params_vec.iter()), |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        })?;
        let mut allowed = HashSet::new();
        for row in rows {
            let (file, agent) = row?;
            if !wanted_agents_lower.is_empty() {
                let (orig, _) = split_agent(&agent);
                let orig_l = orig.to_lowercase();
                let raw_l = agent.to_lowercase();
                if !wanted_agents_lower
                    .iter()
                    .any(|al| *al == orig_l || *al == raw_l)
                {
                    continue;
                }
            }
            allowed.insert(file);
        }
        Ok(ResolvedFileFilter::Allow(allowed))
    }

    pub fn get_streams(&self, files: &[String]) -> rusqlite::Result<HashMap<String, StreamMeta>> {
        let mut out = HashMap::with_capacity(files.len());
        if files.is_empty() {
            return Ok(out);
        }
        for chunk in files.chunks(400) {
            let placeholders = vec!["?"; chunk.len()].join(",");
            let sql = format!(
                "SELECT file, agent, key, version, session, cwd, store_off, content_off, lines, first_ts, last_ts, docs \
                 FROM streams WHERE file IN ({placeholders})"
            );
            let mut stmt = self.conn.prepare(&sql)?;
            let params_iter = rusqlite::params_from_iter(chunk.iter());
            let rows = stmt.query_map(params_iter, |r| {
                let agent: String = r.get(1)?;
                let (origin_agent, parser_agent) = split_agent(&agent);
                Ok(StreamMeta {
                    file: r.get(0)?,
                    agent,
                    origin_agent,
                    parser_agent,
                    key: r.get(2)?,
                    version: r.get(3)?,
                    session: r.get(4)?,
                    cwd: r.get(5)?,
                    store_off: r.get(6)?,
                    content_off: r.get(7)?,
                    lines: r.get(8)?,
                    first_ts: r.get(9)?,
                    last_ts: r.get(10)?,
                    docs: r.get(11)?,
                })
            })?;
            for row in rows {
                let m = row?;
                out.insert(m.file.clone(), m);
            }
        }
        Ok(out)
    }

    pub fn get_stream(&self, file: &str) -> rusqlite::Result<Option<StreamMeta>> {
        self.conn
            .query_row(
                "SELECT file, agent, key, version, session, cwd, store_off, content_off, lines, first_ts, last_ts, docs \
                 FROM streams WHERE file = ?",
                params![file],
                |r| {
                    let agent: String = r.get(1)?;
                    let (origin_agent, parser_agent) = split_agent(&agent);
                    Ok(StreamMeta {
                        file: r.get(0)?,
                        agent,
                        origin_agent,
                        parser_agent,
                        key: r.get(2)?,
                        version: r.get(3)?,
                        session: r.get(4)?,
                        cwd: r.get(5)?,
                        store_off: r.get(6)?,
                        content_off: r.get(7)?,
                        lines: r.get(8)?,
                        first_ts: r.get(9)?,
                        last_ts: r.get(10)?,
                        docs: r.get(11)?,
                    })
                },
            )
            .optional()
    }

    /// Resolve a session ID or file prefix to its main stream metadata.
    pub fn find_session_main_files(
        &self,
        sessions: &[String],
    ) -> rusqlite::Result<HashMap<String, Vec<String>>> {
        let mut out: HashMap<String, Vec<String>> = HashMap::new();
        if sessions.is_empty() {
            return Ok(out);
        }
        for chunk in sessions.chunks(400) {
            let placeholders = vec!["?"; chunk.len()].join(",");
            let sql = format!(
                "SELECT session, file FROM streams WHERE session IN ({placeholders}) ORDER BY last_ts DESC"
            );
            let mut stmt = self.conn.prepare(&sql)?;
            let rows = stmt.query_map(rusqlite::params_from_iter(chunk.iter()), |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
            })?;
            for row in rows {
                let (sess, file) = row?;
                if !is_helper_file(&file) {
                    out.entry(sess).or_default().push(file);
                }
            }
        }
        Ok(out)
    }

    pub fn seek_checkpoint(&self, file: &str, line: usize) -> SeekCheckpoint {
        let res = self.conn.query_row(
            "SELECT store_off, content_off, first_line, skip_partial \
             FROM frame_offsets WHERE file = ? AND first_line <= ? \
             ORDER BY first_line DESC LIMIT 1",
            params![file, line as i64],
            |r| {
                Ok(SeekCheckpoint {
                    store_off: r.get(0)?,
                    content_off: r.get(1)?,
                    first_line: r.get::<_, i64>(2)?.max(1) as usize,
                    skip_partial: r.get::<_, i64>(3)? != 0,
                })
            },
        );
        res.unwrap_or_default()
    }

    /// Load all index-time `echo_blocks` (~6k rows, ~300 KiB) in one sequential scan for
    /// O(1) zero-query lookup in resident mode or large overfetched candidate sets.
    pub fn all_echo_blocks(&self) -> HashSet<(String, u32, u32)> {
        let mut out = HashSet::new();
        let Ok(mut stmt) = self
            .conn
            .prepare("SELECT file, line, block FROM echo_blocks")
        else {
            return out;
        };
        let Ok(rows) = stmt.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, u32>(1)?,
                r.get::<_, u32>(2)?,
            ))
        }) else {
            return out;
        };
        for row in rows.flatten() {
            out.insert(row);
        }
        out
    }

    /// Fetch all index-time `echo_blocks` for a batch of candidate files in one query.
    /// Used both for own-session echo suppression and global cross-session search-echo suppression.
    pub fn echo_blocks_for_files(
        &self,
        files: &[String],
    ) -> HashSet<(String, u32, u32)> {
        let mut out = HashSet::new();
        if files.is_empty() {
            return out;
        }
        for chunk in files.chunks(400) {
            let placeholders = vec!["?"; chunk.len()].join(",");
            let sql = format!(
                "SELECT file, line, block FROM echo_blocks WHERE file IN ({placeholders})"
            );
            let Ok(mut stmt) = self.conn.prepare(&sql) else {
                return out;
            };
            let Ok(rows) = stmt.query_map(rusqlite::params_from_iter(chunk.iter()), |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, u32>(1)?,
                    r.get::<_, u32>(2)?,
                ))
            }) else {
                return out;
            };
            for row in rows.flatten() {
                out.insert(row);
            }
        }
        out
    }

    pub fn meta_value(&self, key: &str) -> Option<String> {
        self.conn
            .query_row("SELECT v FROM meta WHERE k = ?", params![key], |r| r.get(0))
            .ok()
    }

    /// Lightweight table counts needed by `status` and `doctor` (avoids the three
    /// full-table `GROUP BY` scans that `stats()` computes for workspaces/agents/days).
    pub fn status_counts(&self) -> rusqlite::Result<StatusCounts> {
        let (streams, docs): (i64, i64) = self.conn.query_row(
            "SELECT COUNT(*), COALESCE(SUM(docs), 0) FROM streams",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        let frame_offsets: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM frame_offsets", [], |r| r.get(0))
            .unwrap_or(0);
        let echo_blocks: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM echo_blocks", [], |r| r.get(0))
            .unwrap_or(0);
        let file_cards: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM file_cards", [], |r| r.get(0))
            .unwrap_or(0);
        Ok(StatusCounts {
            streams,
            docs,
            frame_offsets,
            echo_blocks,
            file_cards,
        })
    }

    pub fn stats(&self, top_workspaces_n: usize, recent_days_n: usize) -> rusqlite::Result<IndexStats> {
        let frame_offsets: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM frame_offsets", [], |r| r.get(0))
            .unwrap_or(0);
        let echo_blocks: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM echo_blocks", [], |r| r.get(0))
            .unwrap_or(0);
        let file_cards: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM file_cards", [], |r| r.get(0))
            .unwrap_or(0);

        // Single streaming pass over `streams` replaces four separate full-table SQL scans
        // (totals, GROUP BY agent, GROUP BY cwd with COUNT(DISTINCT), and strftime per row).
        let mut streams: i64 = 0;
        let mut docs: i64 = 0;
        let mut content_bytes: i64 = 0;
        let mut by_raw_agent: HashMap<String, AgentStat> = HashMap::new();
        let mut by_ws: HashMap<String, (HashSet<String>, i64, i64)> = HashMap::new();
        let mut by_day: BTreeMap<i64, (i64, i64)> = BTreeMap::new();
        {
            let mut stmt = self.conn.prepare(
                "SELECT agent, session, cwd, docs, content_off, last_ts FROM streams",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(r) = rows.next()? {
                let agent_s = r.get_ref(0)?.as_str().unwrap_or("");
                let sess_s = r.get_ref(1)?.as_str().unwrap_or("");
                let cwd_s = r.get_ref(2)?.as_str().unwrap_or("");
                let row_docs: i64 = r.get(3).unwrap_or(0);
                let row_bytes: i64 = r.get(4).unwrap_or(0);
                let last_ts: i64 = r.get(5).unwrap_or(0);

                streams += 1;
                docs += row_docs;
                content_bytes += row_bytes;

                if let Some(st) = by_raw_agent.get_mut(agent_s) {
                    st.streams += 1;
                    st.docs += row_docs;
                    st.raw_bytes += row_bytes;
                } else {
                    by_raw_agent.insert(
                        agent_s.to_string(),
                        AgentStat {
                            streams: 1,
                            docs: row_docs,
                            raw_bytes: row_bytes,
                        },
                    );
                }

                if top_workspaces_n > 0 && !cwd_s.is_empty() {
                    if let Some((sess_set, ws_docs, ws_last)) = by_ws.get_mut(cwd_s) {
                        if !sess_set.contains(sess_s) {
                            sess_set.insert(sess_s.to_string());
                        }
                        *ws_docs += row_docs;
                        if last_ts > *ws_last {
                            *ws_last = last_ts;
                        }
                    } else {
                        let mut sess_set = HashSet::with_capacity(4);
                        sess_set.insert(sess_s.to_string());
                        by_ws.insert(cwd_s.to_string(), (sess_set, row_docs, last_ts));
                    }
                }

                if recent_days_n > 0 && last_ts > 0 {
                    let day_num = last_ts.div_euclid(86_400);
                    let entry = by_day.entry(day_num).or_insert((0, 0));
                    entry.0 += 1;
                    entry.1 += row_docs;
                }
            }
        }

        let mut by_origin_agent: BTreeMap<String, AgentStat> = BTreeMap::new();
        for (raw_agent, st) in by_raw_agent {
            let (origin, _) = split_agent(&raw_agent);
            let entry = by_origin_agent.entry(origin).or_insert(AgentStat {
                streams: 0,
                docs: 0,
                raw_bytes: 0,
            });
            entry.streams += st.streams;
            entry.docs += st.docs;
            entry.raw_bytes += st.raw_bytes;
        }

        let mut ws_vec: Vec<WorkspaceStat> = by_ws
            .into_iter()
            .map(|(workspace, (sess_set, ws_docs, last_ts))| WorkspaceStat {
                workspace,
                sessions: sess_set.len() as i64,
                docs: ws_docs,
                last_ts,
            })
            .collect();
        if ws_vec.len() > top_workspaces_n && top_workspaces_n > 0 {
            ws_vec.select_nth_unstable_by(top_workspaces_n, |a, b| {
                b.sessions
                    .cmp(&a.sessions)
                    .then_with(|| b.docs.cmp(&a.docs))
                    .then_with(|| a.workspace.cmp(&b.workspace))
            });
            ws_vec.truncate(top_workspaces_n);
        }
        ws_vec.sort_unstable_by(|a, b| {
            b.sessions
                .cmp(&a.sessions)
                .then_with(|| b.docs.cmp(&a.docs))
                .then_with(|| a.workspace.cmp(&b.workspace))
        });
        let top_workspaces = ws_vec;

        let recent_days: Vec<DayStat> = by_day
            .into_iter()
            .rev()
            .take(recent_days_n)
            .map(|(day_num, (ds, dd))| {
                let ts_str = format_utc_ts(day_num * 86_400);
                DayStat {
                    day: ts_str[..10].to_string(),
                    streams: ds,
                    docs: dd,
                }
            })
            .collect();

        Ok(IndexStats {
            streams,
            docs,
            content_bytes,
            frame_offsets,
            echo_blocks,
            file_cards,
            by_origin_agent,
            top_workspaces,
            recent_days,
        })
    }

    /// One row for every transcript, helpers included, whose last line is at or after `since`.
    pub fn stream_activity(
        &self,
        agent: Option<&str>,
        workspace: Option<&str>,
        since: i64,
    ) -> rusqlite::Result<Vec<StreamActivity>> {
        let (where_sql, bind) = stream_filter_sql(agent, workspace, Some(since), None);
        let sql = format!("SELECT agent, session, cwd, docs, last_ts, file FROM streams {where_sql}");
        let mut stmt = self.conn.prepare(&sql)?;
        let mut rows = stmt.query(rusqlite::params_from_iter(bind.iter()))?;
        let mut out = Vec::new();
        while let Some(r) = rows.next()? {
            let raw_agent: String = r.get(0)?;
            if agent.is_some_and(|want| !agent_matches(&raw_agent, want)) {
                continue;
            }
            out.push(StreamActivity {
                helper: is_helper_file(r.get_ref(5)?.as_str().unwrap_or("")),
                origin_agent: split_agent(&raw_agent).0,
                session: r.get(1)?,
                cwd: r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                docs: r.get(3)?,
                last_ts: r.get(4)?,
            });
        }
        Ok(out)
    }

    pub fn list_sessions(
        &self,
        agent: Option<&str>,
        workspace: Option<&str>,
        since: Option<i64>,
        until: Option<i64>,
        limit: usize,
        offset: usize,
    ) -> rusqlite::Result<(usize, Vec<StreamMeta>)> {
        let (where_sql, bind) = stream_filter_sql(agent, workspace, since, until);
        // Sequential table scan without SQLite's O(N log N) temp B-tree sort:
        // deduplicate by `session` keeping `(max_last_ts, min_file)` and use O(N)
        // partial selection (`select_nth_unstable_by`) for the requested page.
        let sql = format!("SELECT file, agent, session, last_ts FROM streams {where_sql}");
        let mut stmt = self.conn.prepare(&sql)?;
        let mut rows = stmt.query(rusqlite::params_from_iter(bind.iter()))?;

        let mut best_by_session: HashMap<String, (i64, String)> = HashMap::new();
        while let Some(r) = rows.next()? {
            if agent.is_some_and(|want| !agent_matches(r.get_ref(1).ok().and_then(|v| v.as_str().ok()).unwrap_or(""), want)) {
                continue;
            }
            let file_s = r.get_ref(0)?.as_str().unwrap_or("");
            let sess_s = r.get_ref(2)?.as_str().unwrap_or("");
            let last_ts: i64 = r.get(3).unwrap_or(0);
            if let Some((cur_ts, cur_file)) = best_by_session.get_mut(sess_s) {
                if last_ts > *cur_ts || (last_ts == *cur_ts && file_s < cur_file.as_str()) {
                    *cur_ts = last_ts;
                    cur_file.clear();
                    cur_file.push_str(file_s);
                }
            } else {
                best_by_session.insert(sess_s.to_string(), (last_ts, file_s.to_string()));
            }
        }

        let total = best_by_session.len();
        if limit == 0 || offset >= total {
            return Ok((total, Vec::new()));
        }
        let mut entries: Vec<(i64, String)> = best_by_session.into_values().collect();
        let need = offset.saturating_add(limit).min(entries.len());
        let cmp = |a: &(i64, String), b: &(i64, String)| {
            b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1))
        };
        if need < entries.len() {
            entries.select_nth_unstable_by(need, cmp);
            entries.truncate(need);
        }
        entries.sort_unstable_by(cmp);
        let page_files: Vec<String> = entries
            .into_iter()
            .skip(offset)
            .take(limit)
            .map(|(_, f)| f)
            .collect();
        if page_files.is_empty() {
            return Ok((total, Vec::new()));
        }
        let mut metas = self.get_streams(&page_files)?;
        let page = page_files
            .into_iter()
            .filter_map(|f| metas.remove(&f))
            .collect();
        Ok((total, page))
    }
}

pub fn is_helper_file(file: &str) -> bool {
    file.contains("/subagents/")
        || file
            .rsplit('/')
            .next()
            .is_some_and(|name| name.starts_with("agent-"))
}

/// Format Unix epoch seconds as UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
pub fn format_utc_ts(ts: i64) -> String {
    if ts <= 0 {
        return "-".to_string();
    }
    // Civil date from days since 1970-01-01 (Howard Hinnant's exact algorithm).
    let days = ts.div_euclid(86_400);
    let secs = ts.rem_euclid(86_400);
    let h = secs / 3600;
    let m = (secs % 3600) / 60;
    let s = secs % 60;
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let mo = if mp < 10 { mp + 3 } else { mp - 9 };
    let yr = if mo <= 2 { y + 1 } else { y };
    format!("{yr:04}-{mo:02}-{d:02}T{h:02}:{m:02}:{s:02}Z")
}

/// Whether a stored agent label is `want`, by its own name or its origin's.
fn agent_matches(raw_agent: &str, want: &str) -> bool {
    let want = want.to_lowercase();
    raw_agent.to_lowercase() == want || split_agent(raw_agent).0.to_lowercase() == want
}

/// The `WHERE` clause and its values for a listing of transcripts. The agent part lets through
/// every label that could match; `agent_matches` decides.
fn stream_filter_sql(
    agent: Option<&str>,
    workspace: Option<&str>,
    since: Option<i64>,
    until: Option<i64>,
) -> (String, Vec<rusqlite::types::Value>) {
    let mut clauses: Vec<String> = Vec::new();
    let mut bind: Vec<rusqlite::types::Value> = Vec::new();
    if let Some(al) = agent.map(str::to_lowercase) {
        let mut raw_cands: Vec<String> = Vec::with_capacity(4);
        let mut seen_cands: HashSet<String> = HashSet::new();
        for cand in [
            al.clone(),
            format!("claude-cassdb-{al}"),
            format!("{al}-cassdb"),
            format!("{al}-runtime"),
        ] {
            if seen_cands.insert(cand.clone()) {
                raw_cands.push(cand);
            }
        }
        let ph = vec!["?"; raw_cands.len()].join(",");
        clauses.push(format!("lower(agent) IN ({ph})"));
        for c in raw_cands {
            bind.push(c.into());
        }
    }
    if let Some(ws) = workspace {
        // The same substring match `search` and `said` use, so a repo name works in every command.
        clauses.push("instr(COALESCE(cwd, ''), ?) > 0".to_string());
        bind.push(ws.to_string().into());
    }
    if let Some(s) = since {
        clauses.push("last_ts >= ?".to_string());
        bind.push(s.into());
    }
    if let Some(u) = until {
        clauses.push("first_ts > 0 AND first_ts <= ?".to_string());
        bind.push(u.into());
    }
    let where_sql = if clauses.is_empty() {
        String::new()
    } else {
        format!("WHERE {}", clauses.join(" AND "))
    };
    (where_sql, bind)
}

/// What an unreadable time argument's error offers instead.
pub const TIME_FORMS: &str =
    "use YYYY-MM-DD, YYYY-MM-DDTHH:MM, ISO-8601, 7d, 24h, now, today or yesterday";

/// The clock part of a time argument, as (hours, minutes, seconds) to add to midnight UTC: an offset
/// moves the hours and minutes, so they can leave 0..24 and 0..60. A clock with no seconds covers its
/// whole minute, as a date with no clock covers its whole day. Anything it cannot read is `None`, never
/// the whole day.
fn parse_clock(raw: &str, end: bool) -> Option<(i64, i64, i64)> {
    let two = |t: &str, max: i64| -> Option<i64> {
        if t.len() != 2 || !t.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        t.parse::<i64>().ok().filter(|n| *n <= max)
    };
    let rest = raw.strip_prefix(['T', 't', ' '])?;
    let zone_at = rest.find(['Z', 'z', '+', '-']).unwrap_or(rest.len());
    let (clock, zone) = rest.split_at(zone_at);
    let mut parts = clock.trim_end().split(':');
    let hh = two(parts.next()?, 23)?;
    let mm = two(parts.next()?, 59)?;
    let ss = match parts.next() {
        Some(sec) => {
            let (whole, frac) = sec.split_once('.').unwrap_or((sec, "0"));
            if frac.is_empty() || !frac.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            two(whole, 60)?
        }
        None if end => 59,
        None => 0,
    };
    if parts.next().is_some() {
        return None;
    }
    if zone.is_empty() || zone.eq_ignore_ascii_case("z") {
        return Some((hh, mm, ss));
    }
    let (sign, off) = zone.split_at(1);
    if !matches!(sign, "+" | "-") {
        return None;
    }
    let (oh, om) = match off.len() {
        2 => (two(off, 23)?, 0),
        4 => (two(&off[..2], 23)?, two(&off[2..], 59)?),
        5 if off.as_bytes()[2] == b':' => (two(&off[..2], 23)?, two(&off[3..], 59)?),
        _ => return None,
    };
    let sign = if sign == "+" { -1 } else { 1 };
    Some((hh + sign * oh, mm + sign * om, ss))
}

/// Parse ISO-8601 UTC timestamp, `YYYY-MM-DD`, or relative (`7d`, `24h`, `30m`, `today`, `yesterday`)
/// into Unix epoch seconds.
pub fn parse_time_arg(raw: &str, now_secs: i64, end_of_day: bool) -> Option<i64> {
    let s = raw.trim();
    if s.is_empty() || !s.is_ascii() {
        return None;
    }
    if let Ok(n) = s.parse::<i64>() {
        return Some(if n > 10_000_000_000 { n / 1000 } else { n });
    }
    let lower = s.to_lowercase();
    if lower == "now" {
        return Some(now_secs);
    }
    if lower == "today" {
        let day_start = now_secs - now_secs.rem_euclid(86_400);
        return Some(if end_of_day { day_start + 86_399 } else { day_start });
    }
    if lower == "yesterday" {
        let day_start = now_secs - now_secs.rem_euclid(86_400) - 86_400;
        return Some(if end_of_day { day_start + 86_399 } else { day_start });
    }
    // Relative: 7d, 24h, 30m, 2w
    if s.len() >= 2 {
        let (num_s, unit) = s.split_at(s.len() - 1);
        if let Ok(n) = num_s.parse::<i64>() {
            let mult = match unit.to_ascii_lowercase().as_str() {
                "s" => Some(1),
                "m" => Some(60),
                "h" => Some(3600),
                "d" => Some(86_400),
                "w" => Some(7 * 86_400),
                _ => None,
            };
            if let Some(m) = mult {
                return Some(now_secs.saturating_sub(n.saturating_mul(m)));
            }
        }
    }
    // ISO-8601: YYYY-MM-DD[(T| )HH:MM[:SS[.fff]][Z|+HH:MM|-HH:MM]]
    let bytes = s.as_bytes();
    if bytes.len() >= 10 && bytes[4] == b'-' && bytes[7] == b'-' {
        let yr: i64 = s[0..4].parse().ok()?;
        let mo: i64 = s[5..7].parse().ok()?;
        let dy: i64 = s[8..10].parse().ok()?;
        if !(1..=12).contains(&mo) || !(1..=31).contains(&dy) {
            return None;
        }
        let (hh, mm, ss) = if s.len() > 10 {
            parse_clock(&s[10..], end_of_day)?
        } else if end_of_day {
            (23, 59, 59)
        } else {
            (0, 0, 0)
        };
        let y = if mo <= 2 { yr - 1 } else { yr };
        let era = if y >= 0 { y } else { y - 399 } / 400;
        let yoe = (y - era * 400) as u64;
        let m_adj = if mo > 2 { mo - 3 } else { mo + 9 } as u64;
        let doy = (153 * m_adj + 2) / 5 + dy as u64 - 1;
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        let days = era * 146_097 + doe as i64 - 719_468;
        return Some(days * 86_400 + hh * 3600 + mm * 60 + ss);
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unreadable_times_are_none_and_never_a_panic() {
        for raw in ["é", "7é", "2026-12-1é", "x", ""] {
            assert_eq!(parse_time_arg(raw, 1_000_000, false), None, "{raw}");
        }
        assert!(parse_time_arg("9999999999999999d", 1_000_000, false).is_some());
        assert_eq!(parse_time_arg("2d", 1_000_000, false), Some(1_000_000 - 2 * 86_400));
    }

    #[test]
    fn a_clock_is_honoured_or_refused_and_never_read_as_the_whole_day() {
        let at = |raw: &str| parse_time_arg(raw, 0, false);
        let until = |raw: &str| parse_time_arg(raw, 0, true);
        let t = at("2026-12-24T02:49:00Z").unwrap();
        for raw in [
            "2026-12-24T02:49",
            "2026-12-24 02:49",
            "2026-12-24T02:49Z",
            "2026-12-24T02:49:00",
            "2026-12-24T02:49:00.123Z",
            "2026-12-24T02:49:00+00:00",
            "2026-12-23T21:49-05:00",
            "2026-12-23T21:49:00-0500",
            "2026-12-24T08:19+05:30",
        ] {
            assert_eq!(at(raw), Some(t), "{raw}");
        }
        assert_eq!(until("2026-12-24T02:49"), Some(t + 59));
        assert_eq!(until("2026-12-24T02:49:00Z"), Some(t));
        assert_eq!(until("2026-12-24"), at("2026-12-24").map(|d| d + 86_399));
        for raw in [
            "2026-12-24T", "2026-12-24T02", "2026-12-24T2:49", "2026-12-24T25:00", "2026-12-24T02:61",
            "2026-12-24T02:49:", "2026-12-24T02:49:00.", "2026-12-24T02:49:00:00", "2026-12-24T02:49 PM",
            "2026-12-24T02:49+5", "2026-12-24T02:49ZZ", "2026-12-24x", "2026-13-01", "2026-12-00",
        ] {
            assert_eq!(at(raw), None, "{raw}");
        }
    }

    #[test]
    fn split_agent_separates_cassdb_origin_from_parser() {
        assert_eq!(
            split_agent("claude-cassdb-cursor"),
            ("cursor".to_string(), "claude".to_string())
        );
        assert_eq!(
            split_agent("claude-cassdb"),
            ("claude".to_string(), "claude".to_string())
        );
        assert_eq!(
            split_agent("pi-runtime"),
            ("pi".to_string(), "pi".to_string())
        );
        assert_eq!(
            split_agent("omp"),
            ("omp".to_string(), "omp".to_string())
        );
        assert_eq!(
            split_agent("omp-runtime"),
            ("omp".to_string(), "omp".to_string())
        );
        assert_eq!(
            split_agent("antigravity"),
            ("antigravity".to_string(), "antigravity".to_string())
        );
    }

    #[test]
    fn utc_timestamp_roundtrip() {
        let ts = parse_time_arg("2026-12-10T05:41:13Z", 0, false).unwrap();
        assert_eq!(format_utc_ts(ts), "2026-12-10T05:41:13Z");
        let day = parse_time_arg("2026-09-02", 0, false).unwrap();
        assert_eq!(format_utc_ts(day), "2026-09-02T00:00:00Z");
    }

    #[test]
    fn resolve_file_filter_matches_stream_filter_semantics() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE streams (
                file TEXT PRIMARY KEY,
                agent TEXT NOT NULL,
                key TEXT NOT NULL,
                version INTEGER NOT NULL,
                session TEXT NOT NULL,
                cwd TEXT,
                store_off INTEGER NOT NULL,
                content_off INTEGER NOT NULL,
                lines INTEGER NOT NULL,
                first_ts INTEGER NOT NULL,
                last_ts INTEGER NOT NULL,
                docs INTEGER NOT NULL
            );",
        )
        .unwrap();
        let rows = [
            ("f_claude", "claude", "s_claude", Some("/work/hov-stack"), 1000, 2000),
            ("f_grok", "claude-cassdb-grok", "s_grok", Some("/work/Hov-Stack"), 1500, 2500),
            ("f_omp", "omp", "s_omp", Some("/work/hov-stack"), 0, 0),
            ("f_pi_rt", "pi-runtime", "s_pi", None, 3000, 4000),
            ("f_old", "codex", "s_old", Some("/work/hov-stack"), 100, 200),
        ];
        for (file, agent, sess, cwd, first_ts, last_ts) in rows {
            conn.execute(
                "INSERT INTO streams (file, agent, key, version, session, cwd, store_off, content_off, lines, first_ts, last_ts, docs)
                 VALUES (?1, ?2, 'k', 1, ?3, ?4, 0, 0, 1, ?5, ?6, 1)",
                params![file, agent, sess, cwd, first_ts, last_ts],
            )
            .unwrap();
        }
        let db = DriverDb { conn };

        // No filters -> None
        assert!(db.resolve_file_filter(&[], &[], None, None, &[]).unwrap().is_none());

        // Exclude-only -> Deny
        match db
            .resolve_file_filter(&[], &[], None, None, &["s_claude".to_string()])
            .unwrap()
        {
            Some(ResolvedFileFilter::Deny(denied)) => {
                assert_eq!(denied, HashSet::from(["f_claude".to_string()]));
            }
            other => panic!("expected Deny, got {other:?}"),
        }

        // Agent filter matches origin_agent (`claude-cassdb-grok` -> `grok`, `pi-runtime` -> `pi`) and raw agent
        match db
            .resolve_file_filter(&["GROK".to_string(), "pi".to_string()], &[], None, None, &[])
            .unwrap()
        {
            Some(ResolvedFileFilter::Allow(allowed)) => {
                assert_eq!(
                    allowed,
                    HashSet::from(["f_grok".to_string(), "f_pi_rt".to_string()])
                );
            }
            other => panic!("expected Allow, got {other:?}"),
        }

        // Workspace filter is case-sensitive substring (`instr`), NOT case-insensitive `LIKE`
        match db
            .resolve_file_filter(&[], &["hov-stack".to_string()], None, None, &[])
            .unwrap()
        {
            Some(ResolvedFileFilter::Allow(allowed)) => {
                assert_eq!(
                    allowed,
                    HashSet::from([
                        "f_claude".to_string(),
                        "f_omp".to_string(),
                        "f_old".to_string()
                    ])
                );
            }
            other => panic!("expected Allow, got {other:?}"),
        }

        // A date filter leaves out f_omp, which has no dates, and exclude_sessions leaves out f_claude
        match db
            .resolve_file_filter(
                &[],
                &["hov-stack".to_string()],
                Some(500),
                Some(2200),
                &["s_claude".to_string()],
            )
            .unwrap()
        {
            Some(ResolvedFileFilter::Allow(allowed)) => {
                assert_eq!(allowed, HashSet::new());
            }
            other => panic!("expected Allow, got {other:?}"),
        }
    }

    #[test]
    fn stats_status_counts_and_list_sessions_single_pass_parity() {
        let conn = Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE streams (
                file TEXT PRIMARY KEY, agent TEXT, key TEXT, version INTEGER,
                session TEXT, cwd TEXT, store_off INTEGER, content_off INTEGER,
                lines INTEGER, first_ts INTEGER, last_ts INTEGER, docs INTEGER
            );
            CREATE TABLE frame_offsets (file TEXT, first_line INTEGER);
            CREATE TABLE echo_blocks (file TEXT, line INTEGER, block INTEGER);
            CREATE TABLE file_cards (file TEXT PRIMARY KEY);
            INSERT INTO streams VALUES
                ('f1', 'claude-cassdb-grok', 'k1', 1, 's1', '/work/a', 0, 100, 10, 1700000000, 1700000100, 5),
                ('f2', 'claude-cassdb-grok', 'k2', 1, 's1', '/work/a', 0, 200, 20, 1700000000, 1700000050, 7),
                ('f3', 'omp-runtime',        'k3', 1, 's2', '/work/b', 0, 300, 30, 1700086400, 1700086500, 11),
                ('f4', 'omp',                'k4', 1, 's3', '/work/b/sub', 0, 400, 40, 1700172800, 1700172900, 13);
            INSERT INTO frame_offsets VALUES ('f1', 1), ('f3', 1);
            INSERT INTO echo_blocks VALUES ('f1', 2, 0);
            INSERT INTO file_cards VALUES ('f1'), ('f3'), ('f4');",
        )
        .unwrap();
        let db = DriverDb { conn };

        let sc = db.status_counts().unwrap();
        assert_eq!((sc.streams, sc.docs, sc.frame_offsets, sc.echo_blocks, sc.file_cards), (4, 36, 2, 1, 3));

        let st = db.stats(10, 10).unwrap();
        assert_eq!((st.streams, st.docs, st.content_bytes), (4, 36, 1000));
        assert_eq!(st.by_origin_agent["grok"].streams, 2);
        assert_eq!(st.by_origin_agent["grok"].docs, 12);
        assert_eq!(st.by_origin_agent["omp"].streams, 2);
        assert_eq!(st.by_origin_agent["omp"].docs, 24);
        assert_eq!(st.recent_days.len(), 3);
        assert_eq!(st.recent_days[0].day, "2023-11-16");
        assert_eq!(st.recent_days[0].docs, 13);

        // Deduplicates s1 (f1 wins over older f2) and paginates accurately.
        let (total_all, page) = db.list_sessions(None, None, None, None, 1, 1).unwrap();
        assert_eq!(total_all, 3);
        assert_eq!(page.len(), 1);
        assert_eq!(page[0].file, "f3");

        let (total_omp, omp_page) = db.list_sessions(Some("omp"), Some("/work/b"), None, None, 10, 0).unwrap();
        assert_eq!(total_omp, 2);
        assert_eq!(omp_page.iter().map(|m| m.file.as_str()).collect::<Vec<_>>(), vec!["f4", "f3"]);

        // A folder's name finds what its full path finds, in `sessions` and in `timeline`.
        assert_eq!(db.list_sessions(None, Some("sub"), None, None, 10, 0).unwrap().0, 1);
        assert_eq!(db.list_sessions(None, Some("nowhere"), None, None, 10, 0).unwrap().0, 0);
        assert_eq!(db.stream_activity(None, Some("sub"), 0).unwrap().len(), 1);
    }
}
