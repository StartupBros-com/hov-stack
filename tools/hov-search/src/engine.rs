//! High-level `hov-search` engine unifying Tantivy lexical+proximity search, `driver.sqlite3`
//! metadata & global cross-session echo suppression, `file_cards` BM25F rank fusion, optional
//! `cards.vec` int8 hybrid RRF search, and in-process parallel `libzstd` evidence extraction.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde::Serialize;

use crate::cards::{
    card_embedding_text, card_status, clean_ending, clean_title, fuse_indices, load_accumulators,
    score_cards, CardAccumulator,
};
use crate::db::{StreamActivity, 
    archive_path_for, format_utc_ts, is_helper_file, DriverDb, IndexStats, SessionSummary, StreamMeta,
};
use crate::evidence::{
    excerpt, extract_jobs_inproc, parse_record_blocks, query_words, ExtractJob, LINE_CAP, WIDTH,
};
use crate::index::{upper_ops_only, FileFilter, IndexHandle, RawHit, TimeWindow};
use crate::query_parser::{explain_query, ExplainOutput};
use crate::redact::redact;
use crate::vectors::{
    embed_batch, model_label, quantize_normalized, split_label, rrf_hybrid_fuse, CardVectorIndex, EmbedCall, EmbedProvider,
    EmbedTask, VectorInfo, DEFAULT_QUERY_INSTRUCT, GEMINI_BASE_URL,
};

const CARD_POOL: usize = 120;
/// Deepest hit a search will page to.
const MAX_DEPTH: usize = 100_000;
/// Longest vector a new `cards.vec` stores when no `--dim` is given. On 153 graded lookups over
/// 136k cards, F2LLM-v2-8B cut from 4096 to 1024 ranked as well, in a quarter of the space.
const DEFAULT_DIM: usize = 1024;
const ECHO_PAD: usize = 16;
const BIG_ASK: usize = 1 << 20;
pub const DEFAULT_RRF_K: f64 = 30.0;
pub const DEFAULT_SEM_WEIGHT: f64 = 0.35;
pub const AUTO_HYBRID_MIN_COVERAGE_PCT: usize = 80;
const CHECKPOINT_EVERY: usize = 1000;
/// A model on a laptop's processor needs seconds a card, so time counts too.
const CHECKPOINT_MAX_WAIT: Duration = Duration::from_secs(60);
const MIRROR_OVERLAP_SLACK_SECS: i64 = 300;
const MIRROR_MIN_TITLE_LEN: usize = 24;

#[derive(Debug, Clone)]
pub struct EmbedRequest<'a> {
    pub provider: Option<&'a str>,
    pub endpoint: Option<&'a str>,
    pub model: &'a str,
    pub api_key: Option<&'a str>,
    pub output_dim: Option<usize>,
    pub query_prefix: Option<&'a str>,
    pub batch_size: usize,
    pub pace_ms: u64,
    pub max_cards: Option<usize>,
    pub max_new: Option<usize>,
}

#[derive(Debug, Clone)]
pub struct SearchRequest {
    pub query: String,
    pub limit: usize,
    pub offset: usize,
    pub group_by: String,      // "session" | "file" | "doc"
    pub session_order: String, // "best-file" | "baseline"
    pub agents: Vec<String>,
    pub workspaces: Vec<String>,
    pub since: Option<i64>,
    pub until: Option<i64>,
    pub exclude_sessions: Vec<String>,
    pub keep_own_session: bool,
    pub include_echoes: bool,
    pub include_mirrors: bool,
    pub fields: Option<String>,
    pub no_redact: bool,
    pub no_cards: bool,
    pub hybrid: bool,
    pub lexical_only: bool,
    pub semantic_only: bool,
    pub or_retry: bool,
    pub embed_endpoint: Option<String>,
    pub embed_model: Option<String>,
    pub embed_api_key: Option<String>,
    pub embed_provider: Option<String>,
    pub rrf_k: Option<f64>,
    pub sem_weight: Option<f64>,
}

impl SearchRequest {
    fn has_filters(&self) -> bool {
        !self.agents.is_empty()
            || !self.workspaces.is_empty()
            || self.since.is_some()
            || self.until.is_some()
            || !self.exclude_sessions.is_empty()
    }
}

impl Default for SearchRequest {
    fn default() -> Self {
        Self {
            query: String::new(),
            limit: 10,
            offset: 0,
            group_by: "session".to_string(),
            session_order: "best-file".to_string(),
            agents: Vec::new(),
            workspaces: Vec::new(),
            since: None,
            until: None,
            exclude_sessions: Vec::new(),
            keep_own_session: false,
            include_echoes: false,
            include_mirrors: false,
            fields: None,
            no_redact: false,
            no_cards: false,
            hybrid: false,
            lexical_only: false,
            semantic_only: false,
            or_retry: true,
            embed_endpoint: None,
            embed_model: None,
            embed_api_key: None,
            embed_provider: None,
            rrf_k: None,
            sem_weight: None,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct SearchHit {
    pub rank: usize,
    pub session: String,
    pub agent: String,
    pub raw_agent: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub workspace: Option<String>,
    pub file: String,
    pub stream: String,
    pub version: i64,
    pub line: usize,
    pub block: usize,
    pub r#ref: String,
    /// When this message was written; absent for a hit on the whole transcript or an undated line.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub time: Option<String>,
    pub last_active: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub snippet: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub snippet_source: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub words: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ending: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub semantic_score: Option<f32>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SearchResponse {
    pub query: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub retried_as: Option<String>,
    pub mode: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mode_note: Option<String>,
    pub group_by: String,
    pub ranking: String,
    pub count: usize,
    pub offset: usize,
    pub limit: usize,
    pub echoes_suppressed: usize,
    pub mirrors_collapsed: usize,
    pub wildcard_truncated: bool,
    pub elapsed_ms: f64,
    pub hits: Vec<SearchHit>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ShowBlock {
    pub line: usize,
    pub block: usize,
    pub role: String,
    pub kind: String,
    pub text: String,
}

#[derive(Debug, Clone, Default)]
pub struct SessionsRequest<'a> {
    pub agent: Option<&'a str>,
    pub workspace: Option<&'a str>,
    pub since: Option<i64>,
    pub until: Option<i64>,
    pub limit: usize,
    pub offset: usize,
    pub no_redact: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct ShowResponse {
    pub file: String,
    pub session: String,
    pub agent: String,
    pub raw_agent: String,
    pub workspace: Option<String>,
    pub target_line: usize,
    pub from_line: usize,
    pub to_line: usize,
    pub total_lines: i64,
    pub last_active: String,
    pub redacted: bool,
    pub blocks: Vec<ShowBlock>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reply: Option<Vec<ShowBlock>>,
}

#[derive(Debug, Clone, Serialize)]
pub struct StatusReport {
    pub index_dir: String,
    pub archive_dir: String,
    pub backend_format: String,
    pub tantivy_docs: u64,
    pub tantivy_segments: usize,
    pub driver_streams: i64,
    pub driver_docs: i64,
    pub file_cards_usable: bool,
    pub file_cards_count: i64,
    pub frame_offsets: i64,
    pub echo_blocks: i64,
    pub vectors: VectorInfo,
    pub index_bytes: u64,
    pub archive_bytes: u64,
    pub last_run: Option<serde_json::Value>,
}

#[derive(Debug, Clone, Serialize)]
pub struct EmbedReport {
    pub provider: String,
    pub endpoint: String,
    pub model: String,
    pub query_prefix: String,
    pub dim: usize,
    pub total_cards: usize,
    pub reused: usize,
    pub newly_embedded: usize,
    pub skipped_empty: usize,
    pub output_path: String,
    pub output_bytes: u64,
    pub elapsed_secs: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct TimelineDay {
    pub day: String,
    pub sessions: usize,
    pub streams: usize,
    pub docs: i64,
    pub agents: BTreeMap<String, usize>,
    pub top_workspaces: Vec<String>,
}

struct VectorHits {
    ranked: Vec<(String, f32)>,
    metas: HashMap<String, StreamMeta>,
}

pub struct SearchEngine {
    pub index_dir: PathBuf,
    pub archive_dir: PathBuf,
    pub index: Option<IndexHandle>,
    index_loaded: bool,
    pub db: DriverDb,
    vectors: Option<CardVectorIndex>,
    vectors_mtime: Option<SystemTime>,
    echo_cache: Option<HashSet<(String, u32, u32)>>,
}

/// Fast read-only Tantivy `(num_docs, num_segments)` summary directly from `backend/meta.json`
/// without opening and mmapping every segment file.
fn read_tantivy_meta_summary(backend_dir: &Path) -> Option<(u64, usize)> {
    #[derive(serde::Deserialize)]
    struct SegDeletes {
        #[serde(default)]
        num_deleted_docs: u32,
    }
    #[derive(serde::Deserialize)]
    struct SegMeta {
        max_doc: u32,
        deletes: Option<SegDeletes>,
    }
    #[derive(serde::Deserialize)]
    struct MetaJson {
        segments: Vec<SegMeta>,
    }
    let raw = fs::read(backend_dir.join("meta.json")).ok()?;
    let meta: MetaJson = serde_json::from_slice(&raw).ok()?;
    let num_docs: u64 = meta
        .segments
        .iter()
        .map(|s| {
            let del = s.deletes.as_ref().map_or(0, |d| d.num_deleted_docs);
            u64::from(s.max_doc.saturating_sub(del))
        })
        .sum();
    Some((num_docs, meta.segments.len()))
}

impl SearchEngine {
    pub fn open(index_dir: PathBuf, archive_dir: PathBuf) -> Result<Self, String> {
        let db = DriverDb::open(&index_dir)
            .map_err(|e| format!("failed to open {}: {e}", index_dir.join("driver.sqlite3").display()))?;
        Ok(Self {
            index_dir,
            archive_dir,
            index: None,
            index_loaded: false,
            db,
            vectors: None,
            vectors_mtime: None,
            echo_cache: None,
        })
    }

    pub fn ensure_index(&mut self) -> Result<Option<&IndexHandle>, String> {
        if !self.index_loaded {
            let backend_dir = self.index_dir.join("backend");
            self.index = IndexHandle::open(&backend_dir)
                .map_err(|e| format!("failed to open Tantivy backend {}: {e}", backend_dir.display()))?;
            self.index_loaded = true;
        }
        Ok(self.index.as_ref())
    }

    /// Preload warm caches for resident `serve` mode (Tantivy index + echo blocks + optional `cards.vec`).
    pub fn warm_for_serve(&mut self) {
        let _ = self.ensure_index();
        self.echo_cache = Some(self.db.all_echo_blocks());
        let _ = self.ensure_vectors_loaded();
    }

    /// Reload Tantivy reader, echo cache, and `cards.vec` if their underlying files changed on disk.
    pub fn reload_if_needed(&mut self) {
        let mut reloaded = false;
        if let Some(ref mut idx) = self.index {
            if let Ok(true) = idx.reload_if_needed() {
                reloaded = true;
            }
        }
        if reloaded && self.echo_cache.is_some() {
            self.echo_cache = Some(self.db.all_echo_blocks());
        }
        let vec_path = self.index_dir.join("cards.vec");
        let cur_mtime = fs::metadata(&vec_path).and_then(|m| m.modified()).ok();
        if cur_mtime != self.vectors_mtime {
            self.vectors = CardVectorIndex::load(&vec_path).ok().flatten();
            self.vectors_mtime = cur_mtime;
        }
    }

    pub fn ensure_vectors_loaded(&mut self) -> Option<&CardVectorIndex> {
        let vec_path = self.index_dir.join("cards.vec");
        let cur_mtime = fs::metadata(&vec_path).and_then(|m| m.modified()).ok();
        if (cur_mtime != self.vectors_mtime || self.vectors.is_none()) && cur_mtime.is_some() {
            self.vectors = CardVectorIndex::load(&vec_path).ok().flatten();
            self.vectors_mtime = cur_mtime;
        }
        self.vectors.as_ref()
    }

    pub fn search(&mut self, req: &SearchRequest) -> Result<SearchResponse, String> {
        let t0 = Instant::now();
        let own_session = own_session_id(req.keep_own_session, &req.exclude_sessions);
        let group_by = req.group_by.as_str();
        let by_session = group_by == "session";
        let by_doc = group_by == "doc";
        let need_total = req.offset.saturating_add(req.limit);
        if req.query.trim().is_empty() {
            return Err("the query is empty; to list sessions without one, use `sessions`".into());
        }
        if need_total > MAX_DEPTH {
            return Err(format!("offset plus limit can be at most {MAX_DEPTH}"));
        }

        let expl = explain_query(&req.query, upper_ops_only());
        let status = card_status(&self.db.conn);
        let pending_exists = self.index_dir.join("pending.json").exists();
        let cards_usable = !req.no_cards && !pending_exists && status.usable;
        let best_file = by_session && req.session_order == "best-file" && cards_usable;
        let rank_files = group_by == "file" || best_file;

        let mut wildcard_truncated = false;
        let mut echoes_suppressed = 0usize;
        let mut retried_as: Option<String> = None;

        // Determine how many eligible hits we need before card fusion / session rollup.
        let files_wanted = if best_file || (rank_files && cards_usable) {
            CARD_POOL.max(need_total)
        } else if by_session && !req.include_mirrors {
            need_total.saturating_mul(2).max(need_total)
        } else {
            need_total
        };

        let mut collected: Vec<CandidateHit> = Vec::new();
        let mut backend_exhausted = true;
        let mut card_query = req.query.clone();

        // Auto-enable hybrid retrieval when cards.vec covers >= 80% of file_cards and an embed
        // provider is configured (unless --lexical or HOV_SEARCH_NO_HYBRID=1 is set).
        let auto_hybrid = !req.semantic_only
            && !req.hybrid
            && !req.lexical_only
            && env::var("HOV_SEARCH_NO_HYBRID").ok().as_deref() != Some("1")
            && self.can_auto_hybrid(req, status.n);
        let want_hybrid = req.hybrid || auto_hybrid;

        // Overlap the query embedding HTTP round-trip with local Tantivy + file_cards + cold cards.vec load.
        let mut pending_embed: Option<PendingEmbed> = if want_hybrid || req.semantic_only {
            Some(self.prepare_query_embed(req).map(|plan| {
                let top_k = plan.top_k;
                (top_k, spawn_query_embed(plan))
            }))
        } else {
            None
        };

        // Hybrid search shares one filter with lexical retries and session backfill.
        let filter = if req.semantic_only {
            None
        } else {
            self.file_filter(req)?
        };
        let file_filter = filter.as_ref();

        if !req.semantic_only {
            let _ = self.ensure_index()?;
            let query_group = if by_doc {
                "doc"
            } else if rank_files {
                "file"
            } else {
                "session"
            };
            let (mut cands, trunc, dropped, exhausted) = self.collect_filtered(
                &req.query,
                query_group,
                files_wanted,
                req,
                own_session.as_deref(),
                file_filter,
            )?;
            wildcard_truncated |= trunc;
            echoes_suppressed += dropped;
            backend_exhausted = exhausted;

            if cands.is_empty() && req.or_retry {
                if let Some(or_q) = build_or_query(&expl) {
                    let (or_cands, or_trunc, or_dropped, or_ex) = self.collect_filtered(
                        &or_q,
                        query_group,
                        files_wanted,
                        req,
                        own_session.as_deref(),
                        file_filter,
                    )?;
                    wildcard_truncated |= or_trunc;
                    echoes_suppressed += or_dropped;
                    if !or_cands.is_empty() {
                        cands = or_cands;
                        backend_exhausted = or_ex;
                        retried_as = Some(or_q.clone());
                        card_query = or_q;
                    }
                }
            }
            collected = cands;
        }

        // Phase 1: file_cards BM25F rank fusion on top CARD_POOL files.
        let mut ranking = "lexical".to_string();
        let mut acc_cache: HashMap<String, CardAccumulator> = HashMap::new();
        if rank_files && cards_usable && !collected.is_empty() {
            let pool_len = collected.len().min(CARD_POOL);
            let pool_files: Vec<String> =
                collected[..pool_len].iter().map(|c| c.meta.file.clone()).collect();
            let card_scores = score_cards(&self.db.conn, &status, &pool_files, &card_query);
            let order = fuse_indices(pool_len, &card_scores);
            let mut reordered: Vec<CandidateHit> = Vec::with_capacity(collected.len());
            let mut pool_opts: Vec<Option<CandidateHit>> =
                collected.drain(..pool_len).map(Some).collect();
            for idx in order {
                if let Some(item) = pool_opts[idx].take() {
                    reordered.push(item);
                }
            }
            reordered.extend(collected);
            collected = reordered;
            ranking = "lexical+cards".to_string();
        }

        // Phase 2: Optional compact int8 card-vector hybrid RRF fusion.
        let mut mode = "lexical".to_string();
        let mut mode_note: Option<String> = None;
        let mut sem_scores: HashMap<String, f32> = HashMap::new();
        if let Some(embed_job) = pending_embed.take() {
            let sem_res = match embed_job {
                Err(reason) => Err(reason),
                Ok((top_k, handle)) => {
                    // Load cards.vec while any remaining HTTP embedding time is still in flight.
                    let _ = self.ensure_vectors_loaded();
                    let qvec_res = handle
                        .join()
                        .map_err(|_| "query embedding worker panicked".to_string())
                        .and_then(|r| r);
                    match qvec_res {
                        Ok(qvec) => match self.vectors.as_ref() {
                            Some(vidx) => {
                                let lexical =
                                    collected.iter().map(|c| c.meta.file.as_str()).collect();
                                self.vector_hits(vidx, &qvec, top_k, req, file_filter, &lexical)
                            }
                            None => Err("vector index unloaded".to_string()),
                        },
                        Err(e) => Err(e),
                    }
                }
            };
            match sem_res {
                Ok(VectorHits {
                    ranked: sem_hits,
                    metas: sem_metas,
                }) => {
                    for (f, sc) in &sem_hits {
                        sem_scores.insert(f.clone(), *sc);
                    }
                    if req.semantic_only {
                        mode = "semantic".to_string();
                        ranking = "semantic-cards".to_string();
                        collected.clear();
                        for (f, sc) in sem_hits {
                            if let Some(meta) = sem_metas.get(&f) {
                                if card_passes_filters(meta, req) {
                                    collected.push(CandidateHit {
                                        raw: RawHit {
                                            file: meta.file.clone(),
                                            line: 1,
                                            block: 0,
                                            preview: String::new(),
                                            ts: 0,
                                        },
                                        meta: meta.clone(),
                                        semantic_only: true,
                                        semantic_score: Some(sc),
                                    });
                                }
                            }
                        }
                    } else {
                        mode = "hybrid".to_string();
                        ranking = format!("{ranking}+rrf-vec");
                        let lex_files: Vec<String> =
                            collected.iter().map(|c| c.meta.file.clone()).collect();
                        let mut by_file: HashMap<String, CandidateHit> = collected
                            .into_iter()
                            .map(|c| (c.meta.file.clone(), c))
                            .collect();
                        let filtered_sem: Vec<(String, f32)> = sem_hits
                            .into_iter()
                            .filter(|(f, _)| {
                                by_file.contains_key(f)
                                    || sem_metas.get(f).is_some_and(|m| card_passes_filters(m, req))
                            })
                            .take(200)
                            .collect();
                        let rrf_k = req
                            .rrf_k
                            .or_else(|| env::var("HOV_RRF_K").ok().and_then(|v| v.parse().ok()))
                            .unwrap_or(DEFAULT_RRF_K);
                        let sem_w = req
                            .sem_weight
                            .or_else(|| env::var("HOV_SEM_WEIGHT").ok().and_then(|v| v.parse().ok()))
                            .unwrap_or(DEFAULT_SEM_WEIGHT);
                        let fused = rrf_hybrid_fuse(&lex_files, &filtered_sem, rrf_k, sem_w);
                        let mut merged: Vec<CandidateHit> = Vec::with_capacity(fused.len());
                        for (f, _rrf) in fused {
                            let s_sc = sem_scores.get(&f).copied();
                            if let Some(mut existing) = by_file.remove(&f) {
                                existing.semantic_score = s_sc;
                                merged.push(existing);
                            } else if let Some(meta) = sem_metas.get(&f) {
                                merged.push(CandidateHit {
                                    raw: RawHit {
                                        file: meta.file.clone(),
                                        line: 1,
                                        block: 0,
                                        preview: String::new(),
                                        ts: 0,
                                    },
                                    meta: meta.clone(),
                                    semantic_only: true,
                                    semantic_score: s_sc,
                                });
                            }
                        }
                        collected = merged;
                    }
                }
                Err(reason) => {
                    if req.semantic_only {
                        return Err(format!("semantic search unavailable: {reason}"));
                    }
                    mode = "lexical".to_string();
                    mode_note = Some(format!("matched by words only, not by meaning: {reason}"));
                }
            }
        }

        // Phase 3: Session roll-up (best-file order).
        if best_file || (by_session && (want_hybrid || req.semantic_only)) {
            let mut seen_sessions: HashSet<String> = HashSet::new();
            let mut rolled: Vec<CandidateHit> = Vec::with_capacity(need_total);
            for c in collected {
                if seen_sessions.insert(c.meta.session.clone()) {
                    rolled.push(c);
                }
            }
            if !req.semantic_only
                && !backend_exhausted
                && rolled.len() < need_total
                && best_file
            {
                let active_q = retried_as.as_deref().unwrap_or(&req.query);
                let (tail, trunc, dropped, _) = self.collect_filtered(
                    active_q,
                    "session",
                    need_total,
                    req,
                    own_session.as_deref(),
                    file_filter,
                )?;
                wildcard_truncated |= trunc;
                echoes_suppressed += dropped;
                for c in tail {
                    if seen_sessions.insert(c.meta.session.clone()) {
                        rolled.push(c);
                    }
                }
            }
            collected = rolled;
        }

        // Phase 3b: Collapse cross-agent router mirror sessions (e.g. Claude <-> Antigravity
        // sessions sharing the same workspace, normalized clean title, and overlapping lifetimes).
        // Only active in session-grouped mode unless `--include-mirrors` is set; leaves
        // `group_by=file|doc` completely untouched for evaluation parity.
        // Prefilter in memory by (cwd, different origin_agent, overlapping lifetime) so queries
        // with no overlapping cross-agent candidates pay zero SQLite card-loading overhead.
        let mut helper_mains: HashMap<String, Vec<String>> = HashMap::new();
        let mut mirrors_collapsed = 0usize;
        if by_session && !req.include_mirrors && collected.len() > 1 {
            let inspect_n = need_total
                .saturating_mul(2)
                .saturating_add(16)
                .min(collected.len());
            let pair_idxs = mirror_candidate_indices(&collected[..inspect_n]);
            if !pair_idxs.is_empty() {
                let pair_refs: Vec<&CandidateHit> =
                    pair_idxs.iter().map(|&idx| &collected[idx]).collect();
                self.preload_cards_for_refs(&pair_refs, &mut acc_cache, &mut helper_mains);
                let (deduped, collapsed) =
                    collapse_cross_agent_mirrors(collected, &acc_cache, &helper_mains);
                collected = deduped;
                mirrors_collapsed = collapsed;
            }
        }

        // Slice requested page.
        let page: Vec<CandidateHit> = collected
            .into_iter()
            .skip(req.offset)
            .take(req.limit)
            .collect();

        // Phase 4: Decide which evidence fields are requested (skip archive I/O for minimal/summary!).
        let (want_cards, want_blocks, want_ending) = wanted_evidence(req.fields.as_deref());
        let do_redact = !req.no_redact;

        // Load any remaining file cards (including main session file cards for subagent helper hits).
        if want_cards && !page.is_empty() {
            let page_refs: Vec<&CandidateHit> = page.iter().collect();
            self.preload_cards_for_refs(&page_refs, &mut acc_cache, &mut helper_mains);
        }

        // Parallel in-process libzstd + memchr extraction for all lexical page hits.
        let mut extracted_lines: HashMap<(String, usize), Vec<u8>> = HashMap::new();
        if want_blocks && !page.is_empty() {
            let mut by_file_lines: HashMap<String, (StreamMeta, Vec<usize>)> = HashMap::new();
            for c in &page {
                if c.semantic_only {
                    continue;
                }
                by_file_lines
                    .entry(c.meta.file.clone())
                    .or_insert_with(|| (c.meta.clone(), Vec::new()))
                    .1
                    .push(c.raw.line);
            }
            let mut job_files: Vec<String> = Vec::with_capacity(by_file_lines.len());
            let mut jobs: Vec<ExtractJob> = Vec::with_capacity(by_file_lines.len());
            for (file, (meta, mut lines)) in by_file_lines {
                lines.sort_unstable();
                lines.dedup();
                let min_line = lines[0];
                let cp = self.db.seek_checkpoint(&file, min_line);
                let path = archive_path_for(
                    &self.archive_dir,
                    &meta.agent,
                    &meta.key,
                    meta.version,
                );
                job_files.push(file);
                jobs.push(ExtractJob {
                    path: path.to_string_lossy().into_owned(),
                    limit: meta.content_off,
                    wanted: lines,
                    store_off: cp.store_off,
                    content_off: cp.content_off,
                    first_line: cp.first_line,
                    skip_partial: cp.skip_partial,
                });
            }
            let deadline = Instant::now() + Duration::from_secs(5);
            let results = extract_jobs_inproc(&jobs, LINE_CAP, deadline, 8);
            for ((job_idx, ln), opt_bytes) in results {
                if let (Some(file), Some(bytes)) = (job_files.get(job_idx as usize), opt_bytes) {
                    extracted_lines.insert((file.clone(), ln as usize), bytes);
                }
            }
        }

        let qwords = query_words(&card_query, upper_ops_only());
        let mut hits: Vec<SearchHit> = Vec::with_capacity(page.len());
        for (i, c) in page.into_iter().enumerate() {
            let title = if want_cards {
                resolve_card_title(&c.meta, &acc_cache, &helper_mains, do_redact)
            } else {
                None
            };
            let ending = if want_ending {
                resolve_card_ending(&c.meta, &acc_cache, &helper_mains, do_redact)
            } else {
                None
            };

            let (snippet, snippet_source, kind, words) = if !want_blocks {
                (None, None, None, None)
            } else if c.semantic_only {
                let text = acc_cache
                    .get(&c.meta.file)
                    .and_then(|acc| clean_ending(acc, do_redact).or_else(|| clean_title(acc, do_redact)))
                    .unwrap_or_default();
                let (snip, wcnt) = excerpt(&text, &qwords, WIDTH);
                (
                    Some(snip),
                    Some("card".to_string()),
                    Some("card".to_string()),
                    Some(wcnt),
                )
            } else if let Some(raw_line) = extracted_lines.get(&(c.meta.file.clone(), c.raw.line)) {
                if let Some(blocks) = parse_record_blocks(&c.meta.parser_agent, raw_line) {
                    if let Some(blk) = blocks.get(c.raw.block) {
                        let safe = if do_redact {
                            redact(&blk.text).into_owned()
                        } else {
                            blk.text.clone()
                        };
                        let (snip, wcnt) = excerpt(&safe, &qwords, WIDTH);
                        (
                            Some(snip),
                            Some("archive".to_string()),
                            Some(blk.kind.to_string()),
                            Some(wcnt),
                        )
                    } else {
                        fallback_preview(&c.raw.preview, &qwords, do_redact)
                    }
                } else {
                    fallback_preview(&c.raw.preview, &qwords, do_redact)
                }
            } else {
                fallback_preview(&c.raw.preview, &qwords, do_redact)
            };

            hits.push(SearchHit {
                rank: req.offset + i + 1,
                session: c.meta.session.clone(),
                agent: c.meta.origin_agent.clone(),
                raw_agent: c.meta.agent.clone(),
                workspace: c.meta.cwd.clone(),
                file: c.meta.file.clone(),
                stream: c.meta.key.clone(),
                version: c.meta.version,
                line: c.raw.line,
                block: c.raw.block,
                r#ref: format!("{}:{}", c.meta.file, c.raw.line),
                time: (c.raw.ts > 0).then(|| format_utc_ts(c.raw.ts)),
                last_active: format_utc_ts(c.meta.last_ts),
                title,
                snippet,
                snippet_source,
                kind,
                words,
                ending,
                semantic_score: c.semantic_score,
            });
        }

        Ok(SearchResponse {
            query: req.query.clone(),
            retried_as,
            mode,
            mode_note,
            group_by: req.group_by.clone(),
            ranking,
            count: hits.len(),
            offset: req.offset,
            limit: req.limit,
            echoes_suppressed,
            mirrors_collapsed,
            wildcard_truncated,
            elapsed_ms: (t0.elapsed().as_secs_f64() * 1000.0 * 100.0).round() / 100.0,
            hits,
        })
    }

    fn preload_cards_for_refs(
        &self,
        candidates: &[&CandidateHit],
        acc_cache: &mut HashMap<String, CardAccumulator>,
        helper_mains: &mut HashMap<String, Vec<String>>,
    ) {
        let missing_helper_sessions: Vec<String> = candidates
            .iter()
            .filter(|c| {
                is_helper_file(&c.meta.file) && !helper_mains.contains_key(&c.meta.session)
            })
            .map(|c| c.meta.session.clone())
            .collect::<HashSet<_>>()
            .into_iter()
            .collect();
        if !missing_helper_sessions.is_empty() {
            if let Ok(found) = self.db.find_session_main_files(&missing_helper_sessions) {
                helper_mains.extend(found);
            }
        }
        let mut need_card_files: Vec<String> = Vec::new();
        for c in candidates {
            if !acc_cache.contains_key(&c.meta.file) {
                need_card_files.push(c.meta.file.clone());
            }
            if let Some(mains) = helper_mains.get(&c.meta.session) {
                for mf in mains {
                    if !acc_cache.contains_key(mf) {
                        need_card_files.push(mf.clone());
                    }
                }
            }
        }
        if !need_card_files.is_empty() {
            let extra = load_accumulators(&self.db.conn, &need_card_files);
            acc_cache.extend(extra);
        }
    }

    fn file_filter(&self, req: &SearchRequest) -> Result<Option<FileFilter>, String> {
        self.db
            .resolve_file_filter(
                &req.agents,
                &req.workspaces,
                req.since,
                req.until,
                &req.exclude_sessions,
            )
            .map_err(|e| format!("filter resolution failed: {e}"))
    }

    fn vector_hits(
        &self,
        index: &CardVectorIndex,
        query: &[f32],
        top_k: usize,
        req: &SearchRequest,
        filter: Option<&FileFilter>,
        lexical: &HashSet<&str>,
    ) -> Result<VectorHits, String> {
        let scan = |limit, filter: Option<&FileFilter>| -> Result<VectorHits, String> {
            let ranked = index.search(query, limit, filter);
            let files: Vec<_> = ranked
                .iter()
                .filter(|(f, _)| !lexical.contains(f.as_str()))
                .map(|(f, _)| f.clone())
                .collect();
            let metas = self.db.get_streams(&files).map_err(|e| e.to_string())?;
            Ok(VectorHits { ranked, metas })
        };
        if !req.has_filters() || matches!(filter, Some(FileFilter::Allow(_))) {
            return scan(top_k, filter);
        }
        // One extra slot per excluded session usually covers singleton sessions.
        // Refill against current streams if stale or ineligible rows still hide hits.
        let limit = top_k + req.exclude_sessions.len().min(top_k);
        let mut hits = scan(limit, filter)?;
        hits.ranked.retain(|(f, _)| {
            lexical.contains(f.as_str())
                || hits.metas.get(f).is_some_and(|m| card_passes_filters(m, req))
        });
        if hits.ranked.len() >= top_k || index.len() <= limit {
            hits.ranked.truncate(top_k);
            return Ok(hits);
        }
        let current = self
            .db
            .matching_files(
                &req.agents,
                &req.workspaces,
                req.since,
                req.until,
                &req.exclude_sessions,
            )
            .map_err(|e| format!("filter resolution failed: {e}"))?;
        scan(top_k, Some(&current))
    }

    fn collect_filtered(
        &self,
        query: &str,
        group_by: &str,
        need: usize,
        req: &SearchRequest,
        own_session: Option<&str>,
        file_filter: Option<&FileFilter>,
    ) -> Result<(Vec<CandidateHit>, bool, usize, bool), String> {
        let Some(ref idx) = self.index else {
            return Ok((Vec::new(), false, 0, true));
        };
        if need == 0 || matches!(file_filter, Some(FileFilter::Allow(files)) if files.is_empty()) {
            return Ok((Vec::new(), false, 0, true));
        }

        // Filters are pushed straight into Tantivy's fast-field segment collectors,
        // so only echo padding is needed on the initial fetch (no 10x..1024x overfetch).
        let mut ask = if !req.include_echoes || own_session.is_some() {
            need.saturating_add(ECHO_PAD).min(BIG_ASK)
        } else {
            need
        };
        let mut wildcard_truncated = false;

        loop {
            let (raw_hits, trunc) = idx
                .search_raw_filtered(
                    query,
                    ask,
                    group_by,
                    file_filter,
                    TimeWindow { since: req.since, until: req.until },
                )
                .map_err(|e| format!("Tantivy query failed: {e}"))?;
            wildcard_truncated |= trunc;
            let raw_count = raw_hits.len();
            if raw_hits.is_empty() {
                return Ok((Vec::new(), wildcard_truncated, 0, true));
            }

            let files: Vec<String> = raw_hits
                .iter()
                .map(|h| h.file.clone())
                .collect::<HashSet<_>>()
                .into_iter()
                .collect();
            let metas = self
                .db
                .get_streams(&files)
                .map_err(|e| format!("streams lookup failed: {e}"))?;
            let need_echo_check = !req.include_echoes || own_session.is_some();
            let batch_echoes = if need_echo_check && self.echo_cache.is_none() {
                Some(self.db.echo_blocks_for_files(&files))
            } else {
                None
            };
            let echoes_ref: Option<&HashSet<(String, u32, u32)>> = if need_echo_check {
                self.echo_cache.as_ref().or(batch_echoes.as_ref())
            } else {
                None
            };

            let mut out = Vec::with_capacity(need.min(raw_count));
            let mut dropped_echoes = 0usize;
            for raw in raw_hits {
                let Some(meta) = metas.get(&raw.file) else {
                    continue;
                };
                if !passes_filters(meta, req) {
                    continue;
                }
                let is_echo = echoes_ref.is_some_and(|e| {
                    e.contains(&(raw.file.clone(), raw.line as u32, raw.block as u32))
                });
                if is_echo
                    && (!req.include_echoes
                        || own_session.is_some_and(|own| own == meta.session))
                {
                    dropped_echoes += 1;
                    continue;
                }
                out.push(CandidateHit {
                    raw,
                    meta: meta.clone(),
                    semantic_only: false,
                    semantic_score: None,
                });
                if out.len() >= need {
                    return Ok((out, wildcard_truncated, dropped_echoes, false));
                }
            }

            if raw_count < ask || ask >= BIG_ASK {
                return Ok((out, wildcard_truncated, dropped_echoes, true));
            }
            ask = ask.saturating_mul(4).min(BIG_ASK);
        }
    }

    fn can_auto_hybrid(&self, req: &SearchRequest, file_cards_n: i64) -> bool {
        let (count, provider, model) = if let Some(vidx) = self.vectors.as_ref() {
            (vidx.len(), vidx.provider.clone(), vidx.model.clone())
        } else {
            let vec_path = self.index_dir.join("cards.vec");
            let Ok(Some(hdr)) = CardVectorIndex::read_header(&vec_path) else {
                return false;
            };
            (hdr.count, hdr.provider, hdr.model)
        };
        if !auto_hybrid_coverage_ok(count, file_cards_n) {
            return false;
        }
        let eff_model = req
            .embed_model
            .as_deref()
            .unwrap_or(model.as_str());
        let prov = EmbedProvider::detect(
            req.embed_provider.as_deref().or(Some(provider.as_str())),
            req.embed_endpoint.as_deref().unwrap_or(""),
            eff_model,
        );
        match prov {
            EmbedProvider::Gemini => resolve_embed_api_key(prov, req.embed_api_key.as_deref()).is_some(),
            EmbedProvider::OpenAi => resolve_embed_endpoint(req.embed_endpoint.as_deref()).is_some(),
        }
    }

    fn prepare_query_embed(&self, req: &SearchRequest) -> Result<QueryEmbedPlan, String> {
        let (vec_provider, vec_model, vec_dim, vec_prefix) = if let Some(vidx) = self.vectors.as_ref() {
            (
                vidx.provider.clone(),
                vidx.model.clone(),
                vidx.dim,
                vidx.query_prefix.clone(),
            )
        } else {
            let vec_path = self.index_dir.join("cards.vec");
            let hdr = CardVectorIndex::read_header(&vec_path)
                .map_err(|e| format!("failed to read {}: {e}", vec_path.display()))?
                .ok_or_else(|| {
                    format!(
                        "no vector index at {} (run `hov-search embed` first)",
                        vec_path.display()
                    )
                })?;
            (hdr.provider, hdr.model, hdr.dim, hdr.query_prefix)
        };
        // Not HOV_EMBED_MODEL, which names the model to build with: until that build is done, the
        // stored vectors are another model's, and comparing across models ranks at random.
        let (stored_name, served) = split_label(&vec_model);
        let model = req.embed_model.clone().unwrap_or_else(|| stored_name.to_string());
        let made_by = served.map(str::to_string);
        let provider = EmbedProvider::detect(
            req.embed_provider
                .as_deref()
                .or(Some(vec_provider.as_str())),
            req.embed_endpoint.as_deref().unwrap_or(""),
            &model,
        );
        let endpoint = match provider {
            // Never the configured local server: the request carries the Google key.
            EmbedProvider::Gemini => req
                .embed_endpoint
                .clone()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or_else(|| GEMINI_BASE_URL.to_string()),
            EmbedProvider::OpenAi => resolve_embed_endpoint(req.embed_endpoint.as_deref())
                .ok_or_else(|| "no embedding endpoint (set HOV_EMBED_ENDPOINT or ~/.config/hov-search/endpoint)".to_string())?,
        };
        let api_key = resolve_embed_api_key(provider, req.embed_api_key.as_deref());
        let query_text = if !vec_prefix.is_empty() && provider == EmbedProvider::OpenAi {
            format!("{vec_prefix}{}", req.query)
        } else {
            req.query.clone()
        };
        let top_k = if req.has_filters() { 1000 } else { 200 };
        Ok(QueryEmbedPlan {
            provider,
            endpoint,
            model,
            made_by,
            api_key,
            output_dim: if provider == EmbedProvider::Gemini && vec_dim > 0 {
                Some(vec_dim)
            } else {
                None
            },
            query_text,
            top_k,
        })
    }

    /// Open a transcript slice cleanly by `<file>:<line>`, `<file>`, or `<session_id>`.
    pub fn show(
        &self,
        target: &str,
        context: usize,
        no_redact: bool,
        include_reply: bool,
    ) -> Result<ShowResponse, String> {
        let (file_or_sess, line_opt) = parse_ref(target);
        let meta = self.resolve_stream(file_or_sess)?;
        let total_lines = meta.lines.max(1) as usize;
        let center = line_opt.unwrap_or(1).clamp(1, total_lines);
        let from_line = center.saturating_sub(context).max(1);
        let to_line = center.saturating_add(context).min(total_lines);
        let lines: Vec<usize> = (from_line..=to_line).collect();

        let cp = self.db.seek_checkpoint(&meta.file, from_line);
        let path = archive_path_for(&self.archive_dir, &meta.agent, &meta.key, meta.version);
        let job = ExtractJob {
            path: path.to_string_lossy().into_owned(),
            limit: meta.content_off,
            wanted: lines.clone(),
            store_off: cp.store_off,
            content_off: cp.content_off,
            first_line: cp.first_line,
            skip_partial: cp.skip_partial,
        };
        let deadline = Instant::now() + Duration::from_secs(10);
        let extracted = extract_jobs_inproc(std::slice::from_ref(&job), LINE_CAP, deadline, 1);
        let mut blocks = Vec::new();
        for ln in lines {
            if let Some(Some(raw)) = extracted.get(&(0, ln as u32)) {
                blocks.extend(show_blocks(&meta.parser_agent, ln, raw, no_redact));
            }
        }

        let reply = include_reply.then(|| {
            if meta.parser_agent != "claude" || line_opt != Some(center) {
                return Vec::new();
            }
            // Bound the extra read independently of the requested context window.
            let cp = self.db.seek_checkpoint(&meta.file, center);
            let scan = ExtractJob {
                wanted: (center..=total_lines.min(center.saturating_add(4095))).collect(),
                limit: job.limit.min(cp.content_off.saturating_add(16 << 20)),
                store_off: cp.store_off,
                content_off: cp.content_off,
                first_line: cp.first_line,
                skip_partial: cp.skip_partial,
                path: job.path,
            };
            let rows = extract_jobs_inproc(&[scan], LINE_CAP, deadline, 1);
            let raw = (center..=total_lines).map(|n| rows.get(&(0, n as u32))?.as_deref());
            claude_reply(center, raw, no_redact).unwrap_or_default()
        });

        Ok(ShowResponse {
            file: meta.file,
            session: meta.session,
            agent: meta.origin_agent,
            raw_agent: meta.agent,
            workspace: meta.cwd,
            target_line: center,
            from_line,
            to_line,
            total_lines: meta.lines,
            last_active: format_utc_ts(meta.last_ts),
            redacted: !no_redact,
            blocks,
            reply,
        })
    }

    pub fn sessions(&self, req: &SessionsRequest<'_>) -> Result<(usize, Vec<SessionSummary>), String> {
        let (total, streams) = self
            .db
            .list_sessions(
                req.agent,
                req.workspace,
                req.since,
                req.until,
                req.limit,
                req.offset,
            )
            .map_err(|e| format!("failed to list sessions: {e}"))?;
        let files: Vec<String> = streams.iter().map(|s| s.file.clone()).collect();
        let accs = load_accumulators(&self.db.conn, &files);
        let out = streams
            .into_iter()
            .map(|m| {
                let title = accs
                    .get(&m.file)
                    .and_then(|a| clean_title(a, !req.no_redact));
                SessionSummary {
                    session: m.session,
                    file: m.file,
                    agent: m.agent,
                    origin_agent: m.origin_agent,
                    cwd: m.cwd,
                    first_ts: m.first_ts,
                    last_ts: m.last_ts,
                    docs: m.docs,
                    lines: m.lines,
                    title,
                }
            })
            .collect();
        Ok((total, out))
    }

    pub fn timeline(
        &self,
        days: usize,
        agent: Option<&str>,
        workspace: Option<&str>,
    ) -> Result<Vec<TimelineDay>, String> {
        let now_secs = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs() as i64)
            .unwrap_or(0);
        let since = now_secs - (days as i64) * 86_400;
        let rows = self
            .db
            .stream_activity(agent, workspace, since)
            .map_err(|e| format!("timeline query failed: {e}"))?;

        let mut by_day: BTreeMap<i64, Vec<StreamActivity>> = BTreeMap::new();
        for row in rows {
            by_day.entry(row.last_ts.div_euclid(86_400)).or_default().push(row);
        }
        let mut out: Vec<TimelineDay> = Vec::with_capacity(by_day.len());
        for (day, mut items) in by_day.into_iter().rev() {
            // A session's own transcript names its workspace before a helper's can.
            items.sort_by_key(|m| m.helper);
            let mut sessions = HashSet::new();
            let mut agents: BTreeMap<String, usize> = BTreeMap::new();
            let mut ws_counts: HashMap<&str, usize> = HashMap::new();
            for m in &items {
                // Agents and workspaces count sessions; a session's helpers add no more.
                if !sessions.insert(m.session.as_str()) {
                    continue;
                }
                *agents.entry(m.origin_agent.clone()).or_insert(0) += 1;
                if !m.cwd.is_empty() {
                    *ws_counts.entry(&m.cwd).or_insert(0) += 1;
                }
            }
            let mut ws_sorted: Vec<(&str, usize)> = ws_counts.into_iter().collect();
            ws_sorted.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(b.0)));
            out.push(TimelineDay {
                day: format_utc_ts(day * 86_400)[..10].to_string(),
                sessions: sessions.len(),
                streams: items.len(),
                docs: items.iter().map(|m| m.docs).sum(),
                agents,
                top_workspaces: ws_sorted.into_iter().take(3).map(|(w, _)| w.to_string()).collect(),
            });
        }
        Ok(out)
    }

    pub fn stats(&self, top_workspaces: usize, recent_days: usize) -> Result<IndexStats, String> {
        self.db
            .stats(top_workspaces, recent_days)
            .map_err(|e| format!("stats query failed: {e}"))
    }

    pub fn export(
        &self,
        target: &str,
        no_redact: bool,
        max_lines: usize,
    ) -> Result<ShowResponse, String> {
        let (file_or_sess, _) = parse_ref(target);
        let meta = self.resolve_stream(file_or_sess)?;
        let total = (meta.lines.max(1) as usize).min(max_lines);
        let lines: Vec<usize> = (1..=total).collect();
        let path = archive_path_for(&self.archive_dir, &meta.agent, &meta.key, meta.version);
        let job = ExtractJob {
            path: path.to_string_lossy().into_owned(),
            limit: meta.content_off,
            wanted: lines.clone(),
            store_off: 0,
            content_off: 0,
            first_line: 1,
            skip_partial: false,
        };
        let extracted = extract_jobs_inproc(&[job], LINE_CAP, Instant::now() + Duration::from_secs(30), 1);
        let mut blocks = Vec::new();
        for ln in lines {
            if let Some(Some(raw)) = extracted.get(&(0, ln as u32)) {
                blocks.extend(show_blocks(&meta.parser_agent, ln, raw, no_redact));
            }
        }
        Ok(ShowResponse {
            file: meta.file,
            session: meta.session,
            agent: meta.origin_agent,
            raw_agent: meta.agent,
            workspace: meta.cwd,
            target_line: 1,
            from_line: 1,
            to_line: total,
            total_lines: meta.lines,
            last_active: format_utc_ts(meta.last_ts),
            redacted: !no_redact,
            blocks,
            reply: None,
        })
    }

    pub fn status(&self) -> Result<StatusReport, String> {
        let index_dir = &self.index_dir;
        let archive_dir = &self.archive_dir;
        let index_ref = self.index.as_ref();

        // Overlap the independent archive SQLite scan, directory size walk,
        // cards.vec header read, and meta.json read with driver.sqlite3 counts.
        let ((tantivy_docs, tantivy_segments), vec_info, index_bytes, archive_bytes, st, cs, last_run) =
            std::thread::scope(|s| -> Result<_, String> {
                let arch_handle = s.spawn(move || {
                    crate::db::open_readonly(&archive_dir.join("state.sqlite3"))
                        .ok()
                        .and_then(|c| {
                            c.query_row(
                                "SELECT COALESCE(SUM(store_bytes), 0) FROM streams",
                                [],
                                |r| r.get::<_, i64>(0),
                            )
                            .ok()
                        })
                        .map(|v| v.max(0) as u64)
                        .unwrap_or_else(|| dir_size_bytes(archive_dir))
                });
                let fs_handle = s.spawn(move || {
                    let tantivy = if let Some(h) = index_ref {
                        let sum = h.summary();
                        (sum.num_docs, sum.num_segments)
                    } else {
                        let backend_dir = index_dir.join("backend");
                        read_tantivy_meta_summary(&backend_dir).unwrap_or_else(|| {
                            IndexHandle::open(&backend_dir)
                                .ok()
                                .flatten()
                                .map(|h| {
                                    let sum = h.summary();
                                    (sum.num_docs, sum.num_segments)
                                })
                                .unwrap_or((0, 0))
                        })
                    };
                    let vinfo = CardVectorIndex::inspect(&index_dir.join("cards.vec"));
                    let ibytes = dir_size_bytes(index_dir);
                    (tantivy, vinfo, ibytes)
                });

                let st = self
                    .db
                    .status_counts()
                    .map_err(|e| format!("stats failed: {e}"))?;
                let cs = card_status(&self.db.conn);
                let last_run = self
                    .db
                    .meta_value("last_run")
                    .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok());

                let (tantivy, vec_info, index_bytes) = fs_handle
                    .join()
                    .map_err(|_| "status fs worker panicked".to_string())?;
                let archive_bytes = arch_handle
                    .join()
                    .map_err(|_| "status archive worker panicked".to_string())?;
                Ok((tantivy, vec_info, index_bytes, archive_bytes, st, cs, last_run))
            })?;
        Ok(StatusReport {
            index_dir: self.index_dir.display().to_string(),
            archive_dir: self.archive_dir.display().to_string(),
            backend_format: crate::index::FORMAT_TAG.to_string(),
            tantivy_docs,
            tantivy_segments,
            driver_streams: st.streams,
            driver_docs: st.docs,
            file_cards_usable: cs.usable,
            file_cards_count: st.file_cards,
            frame_offsets: st.frame_offsets,
            echo_blocks: st.echo_blocks,
            vectors: vec_info,
            index_bytes,
            archive_bytes,
            last_run,
        })
    }

    /// Incrementally build or update `<index_dir>/cards.vec` from `file_cards`, reusing any
    /// unchanged card digest and saving atomic checkpoints (every 1,000 cards or 60 s, and
    /// when the server fails) so large corpus builds are crash-safe and resume cleanly.
    pub fn embed_cards(&mut self, req: &EmbedRequest<'_>) -> Result<EmbedReport, String> {
        // Which model answers is known only from an answer, so start from what the files say.
        let mut served = ["cards.vec.next", "cards.vec"].iter().find_map(|name| {
            let hdr = CardVectorIndex::read_header(&self.index_dir.join(name)).ok().flatten()?;
            let (asked, served) = split_label(&hdr.model);
            served.filter(|_| asked == req.model).map(str::to_string)
        });
        for _ in 0..3 {
            match self.embed_pass(req, served.as_deref())? {
                EmbedPass::Done(report) => return Ok(*report),
                EmbedPass::ServedBy(model) => served = Some(model),
            }
        }
        Err(format!("the server keeps changing which model answers to {}", req.model))
    }

    /// One run on the belief that `served` answers to `req.model`; stops before it stores anything
    /// if the first answer comes from another model.
    fn embed_pass(&mut self, req: &EmbedRequest<'_>, served: Option<&str>) -> Result<EmbedPass, String> {
        let t0 = Instant::now();
        let label = model_label(req.model, served);
        let provider = EmbedProvider::detect(
            req.provider,
            req.endpoint.unwrap_or(""),
            req.model,
        );
        let endpoint = match provider {
            EmbedProvider::Gemini => req
                .endpoint
                .filter(|s| !s.trim().is_empty())
                .unwrap_or(GEMINI_BASE_URL)
                .to_string(),
            EmbedProvider::OpenAi => req
                .endpoint
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(|| {
                    "missing embedding endpoint: pass --endpoint or set HOV_EMBED_ENDPOINT"
                        .to_string()
                })?
                .to_string(),
        };
        let query_prefix = match req.query_prefix {
            Some(p) => p.to_string(),
            None if provider == EmbedProvider::OpenAi => DEFAULT_QUERY_INSTRUCT.to_string(),
            None => String::new(),
        };
        let output_dim = req.output_dim.or(if provider == EmbedProvider::Gemini {
            Some(1024)
        } else {
            None
        });

        let vec_path = self.index_dir.join("cards.vec");
        let _embed_lock = EmbedLock::acquire(&self.index_dir.join("cards.vec.lock"))?;
        // Longer stored vectors are cut to the wanted length; shorter ones are embedded again.
        let matches = |prev: &CardVectorIndex| {
            let dim_ok = output_dim.is_none_or(|want| want <= prev.dim);
            let (asked, made_by) = split_label(&prev.model);
            // A file from before the server's answer was kept says only what was asked for.
            let same_model = made_by.unwrap_or(asked) == served.unwrap_or(req.model) || prev.model == req.model;
            same_model && prev.provider == provider.as_str() && prev.dim > 0 && dim_ok
        };
        let live = CardVectorIndex::load(&vec_path).ok().flatten();
        // Another model's numbers cannot be reused, but searches keep using them until the new
        // file, built beside them over as many runs as it takes, has every card.
        let replacing = live.as_ref().is_some_and(|l| !l.is_empty() && !matches(l));
        let next_path = self.index_dir.join("cards.vec.next");
        let existing = if replacing {
            CardVectorIndex::load(&next_path).ok().flatten()
        } else {
            live
        };
        let build_path = if replacing { &next_path } else { &vec_path };
        let existing_matches = existing.as_ref().is_some_and(matches);
        let existing_count = existing.as_ref().map_or(0, |p| p.len());
        let mut prev_by_file: HashMap<&str, usize> = HashMap::new();
        let mut known_dim: Option<usize> = None;
        let prev_ref = if existing_matches {
            existing.as_ref()
        } else {
            None
        };
        if let Some(prev) = prev_ref {
            known_dim = output_dim.or(Some(prev.dim));
            prev_by_file.reserve(prev.len());
            for i in 0..prev.len() {
                prev_by_file.insert(prev.file_str(i), i);
            }
        }

        let EmbedCandidates {
            reused,
            skipped_empty,
            mut out_files,
            mut out_digests,
            mut out_scales,
            mut out_matrix,
            mut pending,
            stale,
            capped,
        } = collect_embed_candidates(
            &self.db.conn,
            prev_ref,
            &prev_by_file,
            known_dim.unwrap_or(0),
            req.max_cards,
            req.max_new,
        )?;

        // Length-sort pending cards so transformer batches have near-uniform sequence length
        // (eliminates GPU padding waste on local servers without changing card contents).
        pending.sort_by_key(|(_, _, t)| t.len());

        let effective_dim = output_dim.or(known_dim);
        let call = EmbedCall {
            provider,
            endpoint: &endpoint,
            model: req.model,
            api_key: req.api_key,
            task: EmbedTask::Document,
            output_dim: effective_dim,
            timeout_secs: 120,
            max_retries: 6,
        };

        // A changed card keeps its old numbers in every save until its new ones are in.
        let still_stale = |done: &[String]| -> Vec<usize> {
            let done: HashSet<&str> = done.iter().map(String::as_str).collect();
            let old = |i: &usize| prev_ref.is_some_and(|prev| !done.contains(prev.file_str(*i)));
            stale.iter().copied().filter(old).collect()
        };
        let mut newly_embedded = 0usize;
        let mut since_checkpoint = 0usize;
        let mut last_checkpoint = Instant::now();
        let mut failed: Option<String> = None;
        let bsz = req.batch_size.max(1);
        let total_pending = pending.len();
        // With no card to embed, only a question shows that a gateway has moved to another model.
        if served.is_some() && total_pending == 0 && req.output_dim.is_none() {
            let now = embed_batch(&EmbedCall { max_retries: 0, timeout_secs: 20, ..call }, &["model?".to_string()]);
            match now.map(|got| got.served) {
                Ok(Some(now)) if served != Some(now.as_str()) => return Ok(EmbedPass::ServedBy(now)),
                Ok(Some(_)) => {}
                Ok(None) => eprintln!("hov-search embed: the server does not say which model answers to {}", req.model),
                Err(e) => eprintln!("hov-search embed: could not check which model answers to {}: {e}", req.model),
            }
        }
        for chunk in pending.chunks(bsz) {
            let texts: Vec<String> = chunk.iter().map(|(_, _, t)| t.clone()).collect();
            // What a server that stops answering has done so far is saved below, not lost.
            let embs = match embed_batch(&call, &texts) {
                Ok(got) => match got.served {
                    Some(now) if served != Some(now.as_str()) => {
                        if newly_embedded == 0 {
                            return Ok(EmbedPass::ServedBy(now));
                        }
                        failed = Some(format!("{} became {now} during this run", req.model));
                        break;
                    }
                    None if served.is_some_and(|made_by| made_by != req.model) => {
                        failed = Some(unnamed_model(req.model, served.unwrap_or_default()));
                        break;
                    }
                    _ => got.vectors,
                },
                Err(e) => {
                    failed = Some(e);
                    break;
                }
            };
            for ((file, dig, _), emb) in chunk.iter().zip(embs) {
                let emb_slice = if let Some(target_dim) = effective_dim {
                    if emb.len() < target_dim {
                        return Err(format!(
                            "embedding dimension {} smaller than target dim {target_dim}",
                            emb.len()
                        ));
                    }
                    &emb[..target_dim]
                } else {
                    &emb[..emb.len().min(DEFAULT_DIM)]
                };
                let dim = emb_slice.len();
                if dim == 0 {
                    continue;
                }
                if let Some(d) = known_dim {
                    if d != dim {
                        return Err(format!(
                            "embedding dimension mismatch: expected {d}, got {dim}"
                        ));
                    }
                } else {
                    known_dim = Some(dim);
                }
                let (sc, q) = quantize_normalized(emb_slice);
                out_files.push(file.clone());
                out_digests.push(*dig);
                out_scales.push(sc);
                out_matrix.extend_from_slice(&q);
                newly_embedded += 1;
                since_checkpoint += 1;
            }
            let due = since_checkpoint >= CHECKPOINT_EVERY || last_checkpoint.elapsed() >= CHECKPOINT_MAX_WAIT;
            if due && newly_embedded < total_pending {
                if let Some(dim) = known_dim {
                    let done = out_files.len();
                    if let Some(prev) = prev_ref {
                        for i in still_stale(&out_files[reused..]) {
                            let (scale, row) = prev.cut_row(i, dim);
                            out_files.push(prev.file_str(i).to_string());
                            out_digests.push(prev.digest(i));
                            out_scales.push(scale);
                            out_matrix.extend_from_slice(row);
                        }
                    }
                    let _ = CardVectorIndex::save_parts_atomic(
                        build_path,
                        provider.as_str(),
                        &label,
                        &query_prefix,
                        dim,
                        &out_files,
                        &out_digests,
                        &out_scales,
                        &out_matrix,
                    );
                    out_files.truncate(done);
                    out_digests.truncate(done);
                    out_scales.truncate(done);
                    out_matrix.truncate(done * dim);
                    let rate = newly_embedded as f64 / t0.elapsed().as_secs_f64().max(0.01);
                    eprintln!(
                        "hov-search embed: checkpoint {newly_embedded}/{total_pending} new (+{reused} reused, {rate:.1} cards/s)"
                    );
                }
                since_checkpoint = 0;
                last_checkpoint = Instant::now();
            }
            if req.pace_ms > 0 && newly_embedded < total_pending {
                std::thread::sleep(Duration::from_millis(req.pace_ms));
            }
        }

        if let (Some(e), 0) = (&failed, newly_embedded) {
            return Err(e.clone());
        }
        let dim = known_dim.unwrap_or(0);
        let mut kept_old = 0usize;
        if let Some(prev) = prev_ref {
            for i in still_stale(&out_files[reused..]) {
                let (scale, row) = prev.cut_row(i, dim);
                out_files.push(prev.file_str(i).to_string());
                out_digests.push(prev.digest(i));
                out_scales.push(scale);
                out_matrix.extend_from_slice(row);
                kept_old += 1;
            }
        }
        let unfinished = replacing && (capped || failed.is_some());
        let output_path = if unfinished { &next_path } else { &vec_path };
        let unchanged = prev_ref.is_some_and(|prev| prev.dim == dim && prev.model == label)
            && newly_embedded == 0
            && reused + kept_old == existing_count
            && output_path == build_path
            && output_path.exists();
        if !unchanged {
            let idx = CardVectorIndex::from_owned(
                provider.as_str().to_string(),
                label.clone(),
                query_prefix.clone(),
                dim,
                out_files,
                out_digests,
                out_scales,
                out_matrix,
            );
            idx.save_atomic(output_path)
                .map_err(|e| format!("failed to write {}: {e}", output_path.display()))?;
            if !unfinished {
                self.vectors = Some(idx);
                self.vectors_mtime = fs::metadata(&vec_path).and_then(|m| m.modified()).ok();
            }
        }
        if unfinished {
            eprintln!(
                "hov-search embed: searches keep using the old model's numbers until every card has new ones; run this again"
            );
        } else if replacing {
            let _ = fs::remove_file(&next_path);
        }
        if let Some(e) = failed {
            return Err(format!(
                "{e}; saved the {newly_embedded} of {total_pending} new cards done before that, run it again for the rest"
            ));
        }
        let output_bytes = fs::metadata(output_path).map(|m| m.len()).unwrap_or(0);

        Ok(EmbedPass::Done(Box::new(EmbedReport {
            provider: provider.as_str().to_string(),
            endpoint,
            model: label,
            query_prefix,
            dim,
            total_cards: reused + kept_old + newly_embedded,
            reused,
            newly_embedded,
            skipped_empty,
            output_path: output_path.display().to_string(),
            output_bytes,
            elapsed_secs: (t0.elapsed().as_secs_f64() * 100.0).round() / 100.0,
        })))
    }

    fn resolve_stream(&self, target: &str) -> Result<StreamMeta, String> {
        if let Some(m) = self
            .db
            .get_stream(target)
            .map_err(|e| format!("db lookup failed: {e}"))?
        {
            return Ok(m);
        }
        let mains = self
            .db
            .find_session_main_files(&[target.to_string()])
            .map_err(|e| format!("session lookup failed: {e}"))?;
        if let Some(files) = mains.get(target) {
            if let Some(first) = files.first() {
                if let Some(m) = self
                    .db
                    .get_stream(first)
                    .map_err(|e| format!("db lookup failed: {e}"))?
                {
                    return Ok(m);
                }
            }
        }
        // Fallback: the start of a session id, when only one session starts that way.
        if target.len() >= 4 {
            let found: Vec<(String, String)> = self
                .db
                .conn
                .prepare(
                    "SELECT session, file, MAX(last_ts) FROM streams \
                     WHERE substr(session, 1, ?2) = ?1 GROUP BY session ORDER BY 3 DESC LIMIT 6",
                )
                .and_then(|mut stmt| {
                    stmt.query_map((target, target.chars().count() as i64), |r| {
                        Ok((r.get(0)?, r.get(1)?))
                    })?
                    .collect()
                })
                .map_err(|e| format!("session prefix lookup failed: {e}"))?;
            if let [(session, newest)] = found.as_slice() {
                let mains = self
                    .db
                    .find_session_main_files(std::slice::from_ref(session))
                    .map_err(|e| format!("session lookup failed: {e}"))?;
                let file = mains.get(session).and_then(|f| f.first()).unwrap_or(newest);
                if let Some(m) = self
                    .db
                    .get_stream(file)
                    .map_err(|e| format!("db lookup failed: {e}"))?
                {
                    return Ok(m);
                }
            } else if !found.is_empty() {
                let names: Vec<&str> = found.iter().take(5).map(|(s, _)| s.as_str()).collect();
                return Err(format!(
                    "{target:?} is the start of more than one session id: {}{}",
                    names.join(", "),
                    if found.len() > 5 { ", ..." } else { "" }
                ));
            }
        }
        Err(format!("no indexed stream or session matching {target:?}"))
    }
}

struct CandidateHit {
    raw: RawHit,
    meta: StreamMeta,
    semantic_only: bool,
    semantic_score: Option<f32>,
}

fn normalize_mirror_title(raw: &str) -> String {
    raw.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

fn lifetimes_overlap(
    first_a: i64,
    last_a: i64,
    first_b: i64,
    last_b: i64,
    slack_secs: i64,
) -> bool {
    if first_a <= 0 || last_a <= 0 || first_b <= 0 || last_b <= 0 {
        return false;
    }
    let (a0, a1) = if first_a <= last_a {
        (first_a, last_a)
    } else {
        (last_a, first_a)
    };
    let (b0, b1) = if first_b <= last_b {
        (first_b, last_b)
    } else {
        (last_b, first_b)
    };
    a0.max(b0) <= a1.min(b1).saturating_add(slack_secs)
}

/// In-memory prefilter returning indices in `candidates` that participate in at least one
/// same-workspace, different-agent, overlapping-lifetime pair. Avoids loading `file_cards`
/// from SQLite when no mirror pair is possible.
fn mirror_candidate_indices(candidates: &[CandidateHit]) -> Vec<usize> {
    let mut by_cwd: HashMap<&str, Vec<usize>> = HashMap::new();
    for (idx, c) in candidates.iter().enumerate() {
        if c.meta.first_ts <= 0 || c.meta.last_ts <= 0 {
            continue;
        }
        let cwd = c.meta.cwd.as_deref().unwrap_or("").trim_end_matches('/');
        by_cwd.entry(cwd).or_default().push(idx);
    }
    let mut flagged = vec![false; candidates.len()];
    for group in by_cwd.values() {
        if group.len() < 2 {
            continue;
        }
        for i in 0..group.len() {
            let a = &candidates[group[i]];
            for &j_idx in &group[(i + 1)..] {
                let b = &candidates[j_idx];
                if a.meta.origin_agent != b.meta.origin_agent
                    && lifetimes_overlap(
                        a.meta.first_ts,
                        a.meta.last_ts,
                        b.meta.first_ts,
                        b.meta.last_ts,
                        MIRROR_OVERLAP_SLACK_SECS,
                    )
                {
                    flagged[group[i]] = true;
                    flagged[j_idx] = true;
                }
            }
        }
    }
    flagged
        .into_iter()
        .enumerate()
        .filter_map(|(i, f)| f.then_some(i))
        .collect()
}

struct MirrorSpan {
    agent: String,
    first_ts: i64,
    last_ts: i64,
}

fn collapse_cross_agent_mirrors(
    candidates: Vec<CandidateHit>,
    acc_cache: &HashMap<String, CardAccumulator>,
    helper_mains: &HashMap<String, Vec<String>>,
) -> (Vec<CandidateHit>, usize) {
    let mut kept_by_key: HashMap<(String, String), Vec<MirrorSpan>> = HashMap::new();
    let mut out = Vec::with_capacity(candidates.len());
    let mut collapsed = 0usize;

    for c in candidates {
        let title_opt = resolve_card_title(&c.meta, acc_cache, helper_mains, false)
            .map(|t| normalize_mirror_title(&t))
            .filter(|t| t.len() >= MIRROR_MIN_TITLE_LEN);

        if let Some(norm_title) = title_opt {
            if c.meta.first_ts > 0 && c.meta.last_ts > 0 {
                let cwd = c
                    .meta
                    .cwd
                    .as_deref()
                    .unwrap_or("")
                    .trim_end_matches('/')
                    .to_string();
                let key = (cwd, norm_title);
                let is_mirror = kept_by_key.get(&key).is_some_and(|seen| {
                    seen.iter().any(|span| {
                        span.agent != c.meta.origin_agent
                            && lifetimes_overlap(
                                span.first_ts,
                                span.last_ts,
                                c.meta.first_ts,
                                c.meta.last_ts,
                                MIRROR_OVERLAP_SLACK_SECS,
                            )
                    })
                });
                if is_mirror {
                    collapsed += 1;
                    continue;
                }
                kept_by_key.entry(key).or_default().push(MirrorSpan {
                    agent: c.meta.origin_agent.clone(),
                    first_ts: c.meta.first_ts,
                    last_ts: c.meta.last_ts,
                });
            }
        }
        out.push(c);
    }
    (out, collapsed)
}

fn own_session_id(keep_own: bool, exclude: &[String]) -> Option<String> {
    if keep_own {
        return None;
    }
    let own = env::var("CLAUDE_CODE_SESSION_ID")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            env::var("ANTIGRAVITY_CONVERSATION_ID")
                .ok()
                .filter(|s| !s.trim().is_empty())
        })?;
    let trimmed = own.trim().to_string();
    if exclude.iter().any(|e| e == &trimmed) {
        None
    } else {
        Some(trimmed)
    }
}

/// The filters for a hit on a transcript's summary, which names no message: under a date filter the
/// whole transcript has to be inside the window, or the match may come from a message outside it.
fn card_passes_filters(meta: &StreamMeta, req: &SearchRequest) -> bool {
    passes_filters(meta, req)
        && req.since.is_none_or(|since| meta.first_ts >= since)
        && req.until.is_none_or(|until| meta.last_ts <= until)
}

/// Whether a transcript can hold a hit. Its dates only have to overlap the window; the index then
/// keeps the messages that are inside it.
fn passes_filters(meta: &StreamMeta, req: &SearchRequest) -> bool {
    if !req.agents.is_empty() {
        let orig = meta.origin_agent.to_lowercase();
        let raw = meta.agent.to_lowercase();
        let ok = req.agents.iter().any(|a| {
            let al = a.to_lowercase();
            al == orig || al == raw
        });
        if !ok {
            return false;
        }
    }
    if !req.workspaces.is_empty() {
        let cwd = meta.cwd.as_deref().unwrap_or("");
        if !req.workspaces.iter().any(|w| cwd.contains(w.as_str())) {
            return false;
        }
    }
    if let Some(since) = req.since {
        if meta.last_ts <= 0 || meta.last_ts < since {
            return false;
        }
    }
    if let Some(until) = req.until {
        if meta.first_ts <= 0 || meta.first_ts > until {
            return false;
        }
    }
    !req.exclude_sessions.iter().any(|ex| ex == &meta.session)
}

fn build_or_query(expl: &ExplainOutput) -> Option<String> {
    if expl.parsed.operators.iter().any(|op| *op != "AND") {
        return None;
    }
    let mut parts: Vec<String> = expl
        .parsed
        .terms
        .iter()
        .map(|t| t.text.clone())
        .collect();
    for ph in &expl.parsed.phrases {
        parts.push(format!("\"{ph}\""));
    }
    if parts.len() > 1 {
        Some(parts.join(" OR "))
    } else {
        None
    }
}

fn wanted_evidence(fields_opt: Option<&str>) -> (bool, bool, bool) {
    let Some(raw) = fields_opt else {
        return (true, true, false);
    };
    let expanded = match raw.trim() {
        "minimal" => "source_path,line_number,agent,source_id,conversation_id",
        "summary" => "source_path,line_number,agent,title,score,source_id,conversation_id",
        other => other,
    };
    let mut want_cards = false;
    let mut want_blocks = false;
    let mut want_ending = false;
    for part in expanded.split(',') {
        match part.trim() {
            "title" => want_cards = true,
            "ending" => {
                want_cards = true;
                want_ending = true;
            }
            "snippet" | "snippet_source" | "kind" | "words" | "content" | "preview" => {
                want_blocks = true;
            }
            _ => {}
        }
    }
    (want_cards, want_blocks, want_ending)
}

fn resolve_card_title(
    meta: &StreamMeta,
    accs: &HashMap<String, CardAccumulator>,
    helper_mains: &HashMap<String, Vec<String>>,
    do_redact: bool,
) -> Option<String> {
    if is_helper_file(&meta.file) {
        if let Some(mains) = helper_mains.get(&meta.session) {
            for mf in mains {
                if let Some(acc) = accs.get(mf) {
                    if let Some(t) = clean_title(acc, do_redact) {
                        return Some(t);
                    }
                }
            }
        }
    }
    accs.get(&meta.file)
        .and_then(|acc| clean_title(acc, do_redact))
}

fn resolve_card_ending(
    meta: &StreamMeta,
    accs: &HashMap<String, CardAccumulator>,
    helper_mains: &HashMap<String, Vec<String>>,
    do_redact: bool,
) -> Option<String> {
    if is_helper_file(&meta.file) {
        if let Some(mains) = helper_mains.get(&meta.session) {
            for mf in mains {
                if let Some(acc) = accs.get(mf) {
                    if let Some(e) = clean_ending(acc, do_redact) {
                        return Some(e);
                    }
                }
            }
        }
    }
    accs.get(&meta.file)
        .and_then(|acc| clean_ending(acc, do_redact))
}

fn fallback_preview(
    preview: &str,
    qwords: &[String],
    do_redact: bool,
) -> (Option<String>, Option<String>, Option<String>, Option<usize>) {
    let safe = if do_redact {
        redact(preview).into_owned()
    } else {
        preview.to_string()
    };
    let (snip, wcnt) = excerpt(&safe, qwords, WIDTH);
    (
        Some(snip),
        Some("preview".to_string()),
        None,
        Some(wcnt),
    )
}

fn parse_ref(target: &str) -> (&str, Option<usize>) {
    if let Some((prefix, tail)) = target.rsplit_once(':') {
        if let Ok(line) = tail.parse::<usize>() {
            return (prefix, Some(line));
        }
    }
    (target, None)
}

type PendingEmbed = Result<(usize, std::thread::JoinHandle<Result<Vec<f32>, String>>), String>;

/// The vectors name their model, and the server that answered does not: it could be any other one,
/// such as the same name on another server.
fn unnamed_model(asked: &str, made_by: &str) -> String {
    format!("the server does not say which model answers to {asked}, and the stored vectors are {made_by}'s")
}

enum EmbedPass {
    Done(Box<EmbedReport>),
    /// Another model than the one the pass was told answered.
    ServedBy(String),
}

struct QueryEmbedPlan {
    provider: EmbedProvider,
    endpoint: String,
    model: String,
    /// The model that made the stored vectors, when the server named it.
    made_by: Option<String>,
    api_key: Option<String>,
    output_dim: Option<usize>,
    query_text: String,
    top_k: usize,
}

fn spawn_query_embed(plan: QueryEmbedPlan) -> std::thread::JoinHandle<Result<Vec<f32>, String>> {
    std::thread::spawn(move || {
        let call = EmbedCall {
            provider: plan.provider,
            endpoint: &plan.endpoint,
            model: &plan.model,
            api_key: plan.api_key.as_deref(),
            task: EmbedTask::Query,
            output_dim: plan.output_dim,
            timeout_secs: 4,
            max_retries: 0,
        };
        let got = embed_batch(&call, std::slice::from_ref(&plan.query_text))?;
        if let Some(made_by) = &plan.made_by {
            let asked_directly = Some(&plan.model).filter(|asked| *asked == made_by);
            match got.served.as_ref().or(asked_directly) {
                Some(now) if now == made_by => {}
                Some(now) => {
                    return Err(format!(
                        "{} is now {now}, and the stored vectors are {made_by}'s; `hov-search embed` makes new ones",
                        plan.model
                    ))
                }
                None => return Err(unnamed_model(&plan.model, made_by)),
            }
        }
        got.vectors
            .into_iter()
            .next()
            .ok_or_else(|| "empty embedding vector returned".to_string())
    })
}

pub fn auto_hybrid_coverage_ok(vec_count: usize, file_cards_n: i64) -> bool {
    if vec_count == 0 {
        return false;
    }
    if file_cards_n <= 0 {
        return true;
    }
    vec_count.saturating_mul(100) >= (file_cards_n as usize).saturating_mul(AUTO_HYBRID_MIN_COVERAGE_PCT)
}

struct EmbedLock(PathBuf);

impl EmbedLock {
    fn acquire(path: &Path) -> Result<Self, String> {
        use std::io::Write;
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        for attempt in 0..2 {
            match fs::OpenOptions::new().write(true).create_new(true).open(path) {
                Ok(mut f) => {
                    let _ = writeln!(f, "{}", std::process::id());
                    return Ok(Self(path.to_path_buf()));
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    let existing_pid = fs::read_to_string(path)
                        .ok()
                        .and_then(|s| s.trim().parse::<u32>().ok());
                    let stale = match existing_pid {
                        Some(pid) if cfg!(target_os = "linux") => !Path::new(&format!("/proc/{pid}")).exists(),
                        _ => fs::metadata(path)
                            .and_then(|m| m.modified())
                            .ok()
                            .and_then(|mt| SystemTime::now().duration_since(mt).ok())
                            .is_some_and(|age| age > Duration::from_secs(7200)),
                    };
                    if stale && attempt == 0 {
                        let _ = fs::remove_file(path);
                        continue;
                    }
                    let who = existing_pid.map_or_else(|| "unknown pid".to_string(), |p| format!("pid {p}"));
                    return Err(format!(
                        "another hov-search embed is already running ({who}, lock {})",
                        path.display()
                    ));
                }
                Err(e) => return Err(format!("failed to acquire embed lock {}: {e}", path.display())),
            }
        }
        Err(format!("failed to acquire embed lock {}", path.display()))
    }
}

impl Drop for EmbedLock {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

fn first_config_line(raw: &str) -> Option<String> {
    raw.lines()
        .map(str::trim)
        .find(|l| !l.is_empty() && !l.starts_with('#'))
        .map(str::to_string)
}

pub fn resolve_embed_endpoint(explicit: Option<&str>) -> Option<String> {
    if let Some(ep) = explicit
        .map(str::to_string)
        .or_else(|| env::var("HOV_EMBED_ENDPOINT").ok())
        .filter(|s| !s.trim().is_empty())
    {
        return Some(ep.trim().to_string());
    }
    if let Ok(home) = env::var("HOME") {
        let h = PathBuf::from(home);
        for rel in [".config/hov-search/endpoint", ".config/hov-stack/hov-search-endpoint"] {
            if let Ok(raw) = fs::read_to_string(h.join(rel)) {
                if let Some(ep) = first_config_line(&raw) {
                    return Some(ep);
                }
            }
        }
    }
    None
}

/// The Google key a person saved for hov-search (`~/.config/hov-search/gemini-key`). The file is the
/// opt-in: with no local server configured, `embed` uses Google when it exists. A `GEMINI_API_KEY` set
/// for something else never starts that.
pub fn gemini_key_file() -> Option<String> {
    let path = PathBuf::from(env::var("HOME").ok()?).join(".config/hov-search/gemini-key");
    first_config_line(&fs::read_to_string(path).ok()?)
}

/// The provider and model `embed` uses when no model is named: those of `cards.vec`, or else of a half-built
/// `cards.vec.next` (`stored`: provider and model, in that order), unless it belongs to the other
/// side. A configured local server means Google is out, whatever made the stored vectors.
pub fn default_embed_model(
    provider: Option<&str>,
    endpoint: Option<&str>,
    stored: &[(String, String)],
    has_gemini_key_file: bool,
) -> (EmbedProvider, String) {
    let is_google = |s: &(String, String)| s.0 == EmbedProvider::Gemini.as_str();
    let google = match (provider, endpoint) {
        (None, None) => has_gemini_key_file || stored.first().is_some_and(is_google),
        (p, ep) => EmbedProvider::detect(p, ep.unwrap_or(""), "") == EmbedProvider::Gemini,
    };
    let (provider, fallback) = if google {
        (EmbedProvider::Gemini, "gemini-embedding-2")
    } else {
        (EmbedProvider::OpenAi, "local-embed")
    };
    let kept = stored.iter().find(|s| is_google(s) == google);
    (provider, kept.map_or_else(|| fallback.to_string(), |(_, model)| model.clone()))
}

pub fn resolve_embed_api_key(provider: EmbedProvider, explicit: Option<&str>) -> Option<String> {
    if let Some(k) = explicit {
        if !k.is_empty() {
            return Some(k.to_string());
        }
    }
    if provider == EmbedProvider::Gemini {
        // The key saved for hov-search comes before one that may be set for something else.
        return gemini_key_file().or_else(|| {
            ["GEMINI_API_KEY", "GOOGLE_API_KEY", "HOV_EMBED_API_KEY"]
                .iter()
                .filter_map(|name| env::var(name).ok())
                .map(|k| k.trim().to_string())
                .find(|k| !k.is_empty())
        });
    }
    if let Ok(k) = env::var("HOV_EMBED_API_KEY") {
        if !k.trim().is_empty() {
            return Some(k.trim().to_string());
        }
    }
    if let Ok(home) = env::var("HOME") {
        let key_path = PathBuf::from(home).join(".config/hov-search/key");
        if let Ok(raw) = fs::read_to_string(key_path) {
            let trimmed = raw.trim();
            if !trimmed.is_empty() {
                return Some(trimmed.to_string());
            }
        }
    }
    None
}

struct EmbedCandidates {
    reused: usize,
    skipped_empty: usize,
    out_files: Vec<String>,
    out_digests: Vec<[u8; 32]>,
    out_scales: Vec<f32>,
    out_matrix: Vec<i8>,
    pending: Vec<(String, [u8; 32], String)>,
    /// Rows of the previous file whose card has changed since.
    stale: Vec<usize>,
    /// Whether `max_cards` or `max_new` left cards for a later run.
    capped: bool,
}

/// Phase 1: read every digest, then walk the streams newest first. The digests come from a
/// query of their own because the indexer's `file_cards_digest` index then answers it without
/// reading the gigabyte of card bodies beside them; joined to `streams`, SQLite does not use it.
/// Phase 2: fetch `accumulator` BLOBs in bounded chunks ONLY for cards that are not reused
/// from `prev_ref`, preserving exact `max_cards` / `max_new` / `skipped_empty` semantics.
fn collect_embed_candidates(
    conn: &rusqlite::Connection,
    prev_ref: Option<&CardVectorIndex>,
    prev_by_file: &HashMap<&str, usize>,
    dim: usize,
    max_cards: Option<usize>,
    max_new: Option<usize>,
) -> Result<EmbedCandidates, String> {
    let mut digests: HashMap<String, [u8; 32]> = conn
        .prepare("SELECT file, digest FROM file_cards")
        .and_then(|mut stmt| {
            let rows = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?;
            Ok(rows.flatten().collect()) // a card with an unreadable digest is left out
        })
        .map_err(|e| format!("failed to read file_cards: {e}"))?;
    let mut stmt = conn
        .prepare("SELECT file, agent, cwd FROM streams ORDER BY last_ts DESC")
        .map_err(|e| format!("failed to query streams: {e}"))?;
    let rows = stmt
        .query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, Option<String>>(2)?,
            ))
        })
        .map_err(|e| format!("query_map failed: {e}"))?;

    let mut reused = 0usize;
    let mut skipped_empty = 0usize;
    let mut out_files: Vec<String> = Vec::new();
    let mut out_digests: Vec<[u8; 32]> = Vec::new();
    let mut out_scales: Vec<f32> = Vec::new();
    let mut out_matrix: Vec<i8> = Vec::new();
    let mut pending: Vec<(String, [u8; 32], String)> = Vec::new();
    let mut need_batch: Vec<(String, [u8; 32], String, Option<String>)> = Vec::new();

    const ACC_BATCH: usize = 200;
    let flush_need_batch = |batch: &mut Vec<(String, [u8; 32], String, Option<String>)>,
                            out_len: usize,
                            pending: &mut Vec<(String, [u8; 32], String)>,
                            skipped_empty: &mut usize|
     -> bool {
        if batch.is_empty() {
            return false;
        }
        let files: Vec<String> = batch.iter().map(|(f, _, _, _)| f.clone()).collect();
        let accs = load_accumulators(conn, &files);
        let mut hit_cap = false;
        for (file, dig, agent, cwd) in batch.drain(..) {
            if let Some(cap) = max_cards {
                if out_len + pending.len() >= cap {
                    hit_cap = true;
                    break;
                }
            }
            if let Some(cap_new) = max_new {
                if pending.len() >= cap_new {
                    break;
                }
            }
            let Some(acc) = accs.get(&file) else {
                continue;
            };
            let (origin, _) = crate::db::split_agent(&agent);
            let text = card_embedding_text(acc, cwd.as_deref(), &origin);
            if text.trim().is_empty() {
                *skipped_empty += 1;
                continue;
            }
            pending.push((file, dig, text));
        }
        hit_cap
    };

    let mut stale: Vec<usize> = Vec::new();
    let mut capped = false;
    let mut stopped_by_max_cards = false;
    for row in rows.flatten() {
        if let Some(cap) = max_cards {
            if out_files.len() + pending.len() >= cap {
                stopped_by_max_cards = true;
                break;
            }
        }
        let (file, agent, cwd) = row;
        let Some(dig) = digests.remove(&file) else {
            continue;
        };
        if let (Some(prev), Some(&prev_idx)) = (prev_ref, prev_by_file.get(file.as_str())) {
            if prev.digest(prev_idx) == dig {
                if max_cards.is_some() && !need_batch.is_empty() {
                    if flush_need_batch(
                        &mut need_batch,
                        out_files.len(),
                        &mut pending,
                        &mut skipped_empty,
                    ) {
                        stopped_by_max_cards = true;
                        break;
                    }
                    if let Some(cap) = max_cards {
                        if out_files.len() + pending.len() >= cap {
                            stopped_by_max_cards = true;
                            break;
                        }
                    }
                }
                out_files.push(file);
                out_digests.push(dig);
                let (scale, row) = prev.cut_row(prev_idx, dim);
                out_scales.push(scale);
                out_matrix.extend_from_slice(row);
                reused += 1;
                continue;
            }
            stale.push(prev_idx);
        }
        if let Some(cap_new) = max_new {
            if pending.len() >= cap_new {
                capped = true;
                continue;
            }
        }
        need_batch.push((file, dig, agent, cwd));
        let batch_limit = max_new
            .map(|c| c.saturating_sub(pending.len()).clamp(1, ACC_BATCH))
            .unwrap_or(ACC_BATCH);
        if need_batch.len() >= batch_limit
            && flush_need_batch(
                &mut need_batch,
                out_files.len(),
                &mut pending,
                &mut skipped_empty,
            )
        {
            stopped_by_max_cards = true;
            break;
        }
    }
    if !stopped_by_max_cards {
        stopped_by_max_cards = flush_need_batch(
            &mut need_batch,
            out_files.len(),
            &mut pending,
            &mut skipped_empty,
        );
    }

    Ok(EmbedCandidates {
        reused,
        skipped_empty,
        out_files,
        out_digests,
        out_scales,
        out_matrix,
        pending,
        stale,
        capped: capped || stopped_by_max_cards,
    })
}

pub fn dir_size_bytes(path: &Path) -> u64 {
    fn walk(p: &Path, acc: &mut u64) {
        let Ok(rd) = fs::read_dir(p) else {
            return;
        };
        for entry in rd.flatten() {
            let Ok(md) = entry.metadata() else {
                continue;
            };
            if md.is_file() {
                *acc = acc.saturating_add(md.len());
            } else if md.is_dir() {
                walk(&entry.path(), acc);
            }
        }
    }
    let mut total = 0u64;
    if path.is_file() {
        return fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    }
    walk(path, &mut total);
    total
}

fn show_blocks(agent: &str, line: usize, raw: &[u8], no_redact: bool) -> impl Iterator<Item = ShowBlock> {
    parse_record_blocks(agent, raw)
        .unwrap_or_default()
        .into_iter()
        .enumerate()
        .map(move |(block, b)| ShowBlock {
            line,
            block,
            role: b.role,
            kind: b.kind,
            text: if no_redact { b.text } else { redact(&b.text).into_owned() },
        })
}

// Only a closed turn with a path back to the exact hit is evidence. A gap (including
// the scan limit) is not EOF, and an unavailable last message must not revive a draft.
fn claude_reply<'a>(
    center: usize,
    rows: impl Iterator<Item = Option<&'a [u8]>>,
    no_redact: bool,
) -> Option<Vec<ShowBlock>> {
    let mut reachable = HashSet::new();
    let mut message = String::new();
    let mut reply = Vec::new();
    let mut complete = false;
    for (line, raw) in (center..).zip(rows) {
        let raw = raw?;
        let row: serde_json::Value = serde_json::from_slice(raw).ok()?;
        let kind = row["type"].as_str()?;
        let msg = &row["message"];
        if line == center
            && (!matches!(kind, "user" | "assistant")
                || row["isMeta"] == true
                || !show_blocks("claude", line, raw, true)
                    .any(|b| matches!(b.kind.as_str(), "user_prompt" | "assistant_text")))
        {
            return None;
        }
        if row["isSidechain"] == true {
            return None;
        }
        if row["isCompactSummary"] == true {
            break; // Compaction resets ancestry; never follow the replacement transcript.
        }
        if line != center && !row["parentUuid"].as_str().is_some_and(|id| reachable.contains(id)) {
            if kind == "assistant" || kind == "user" {
                return None;
            }
            continue;
        }
        let id = row["uuid"].as_str()?;
        if id.is_empty() || !reachable.insert(id.to_owned()) {
            return None;
        }
        if line != center && kind == "user" {
            let tools = msg["content"].as_array().is_some_and(|parts| {
                !parts.is_empty() && parts.iter().all(|p| p["type"] == "tool_result")
            });
            // A rejected draft isn't final, even if the correction hasn't arrived.
            if row["isMeta"] == true && msg["content"].as_str()
                .is_some_and(|s| s.starts_with("Stop hook feedback:"))
            {
                complete = false;
                reply.clear();
            } else if !tools && (complete || row["isMeta"] != true) {
                // Metadata can be injected during tool use, but after completion
                // a notification can start a separate turn.
                break;
            }
        }
        if kind == "assistant" {
            let current = msg["id"].as_str()?;
            if current.is_empty() || msg["role"] != "assistant" {
                return None;
            }
            if message != current {
                message = current.to_owned();
                reply.clear();
            }
            complete = msg["stop_reason"] == "end_turn";
            if msg["stop_reason"] == "tool_use" {
                reply.clear();
                continue;
            }
            reply.extend(show_blocks("claude", line, raw, no_redact)
                .filter(|b| b.kind == "assistant_text"));
            if complete || !reply.is_empty() {
                // More text must descend from this part, not a parallel retry.
                reachable.retain(|key| key == id);
            }
        }
    }
    complete.then_some(reply)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reply_requires_an_attributable_completed_turn() {
        let prompt = r#"{"type":"user","uuid":"q","message":{"role":"user","content":"Ship?"}}"#;
        let draft = r#"{"type":"assistant","uuid":"a","parentUuid":"q","message":{"role":"assistant","id":"m1","stop_reason":"tool_use","content":"Yes"}}"#;
        let tool = r#"{"type":"user","uuid":"t","parentUuid":"a","message":{"role":"user","content":[{"type":"tool_result","content":"ok"}]}}"#;
        let answer = r#"{"type":"assistant","uuid":"b","parentUuid":"t","message":{"role":"assistant","id":"m2","stop_reason":"end_turn","content":[{"type":"thinking","thinking":"no"},{"type":"text","text":"Withdrawn"}]}}"#;
        let run = |rows: &[&str]| claude_reply(4, rows.iter().map(|r| Some(r.as_bytes())), false);
        let next = r#"{"type":"user","uuid":"next","parentUuid":"b","message":{"role":"user","content":"Next question"}}"#;
        let result = run(&[prompt, draft, tool, answer, next, draft]).unwrap();
        assert_eq!(result.len(), 1);
        assert_eq!((result[0].line, result[0].block, result[0].text.as_str()), (7, 1, "Withdrawn"));
        let meta = r#"{"type":"user","isMeta":true,"uuid":"t","parentUuid":"a","message":{"role":"user","content":"Reminder"}}"#;
        assert_eq!(run(&[prompt, draft, meta, answer]).unwrap()[0].text, "Withdrawn");
        assert!(run(&[prompt, draft, prompt, answer]).is_none());
        assert!(run(&[prompt, draft, tool]).is_none());
        assert!(run(&[prompt, draft, tool, answer, "torn"]).is_none());
        assert!(run(&[prompt, draft, tool, answer, draft]).is_none());
        let unrelated = r#"{"type":"user","uuid":"u","parentUuid":"elsewhere","isSidechain":true,"message":{"role":"user","content":"Other question"}}"#;
        let sibling = r#"{"type":"assistant","uuid":"s","parentUuid":"t","message":{"role":"assistant","id":"m2","content":"Wrong branch"}}"#;
        assert!(run(&[prompt, draft, tool, answer, unrelated, answer]).is_none());
        assert!(run(&[prompt, draft, tool, sibling, answer]).is_none());
        assert!(run(&[prompt, answer]).is_none());
        let gap = [Some(prompt.as_bytes()), Some(draft.as_bytes()), Some(tool.as_bytes()), Some(answer.as_bytes()), None];
        assert!(claude_reply(4, gap.into_iter(), false).is_none());
    }

    #[test]
    fn a_notification_after_completion_starts_a_new_turn() {
        let answer = r#"{"type":"assistant","uuid":"a","message":{"role":"assistant","id":"m1","stop_reason":"end_turn","content":"Original"}}"#;
        let notice = r#"{"type":"user","uuid":"t","parentUuid":"a","isMeta":true,"message":{"role":"user","content":"Notification"}}"#;
        let later = r#"{"type":"assistant","uuid":"b","parentUuid":"t","message":{"role":"assistant","id":"m2","stop_reason":"end_turn","content":"Revised"}}"#;
        let run = |rows: &[&str]| claude_reply(1, rows.iter().map(|r| Some(r.as_bytes())), false);
        assert_eq!(run(&[answer, notice, later]).unwrap()[0].text, "Original");
        let rejected = notice.replace("Notification", "Stop hook feedback: try again");
        assert!(run(&[answer, &rejected]).is_none());
        assert_eq!(run(&[answer, &rejected, later]).unwrap()[0].text, "Revised");
        let summary = r#"{"type":"user","isCompactSummary":true,"uuid":"c"}"#;
        assert_eq!(run(&[answer, summary]).unwrap()[0].text, "Original");
        assert!(run(&[summary, answer]).is_none());
    }

    #[test]
    fn vector_refill_only_counts_matching_current_streams() {
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE streams (file TEXT PRIMARY KEY, agent, key, version, session, cwd,
                store_off, content_off, lines, first_ts, last_ts, docs);
             INSERT INTO streams VALUES ('a','claude','a',1,'skip','/other',0,0,1,0,0,1),
                                         ('b','claude','b',1,'keep','/wanted',0,0,1,0,0,1);",
        )
        .unwrap();
        let engine = SearchEngine {
            index_dir: Default::default(),
            archive_dir: Default::default(),
            index: None,
            index_loaded: true,
            db: DriverDb { conn },
            vectors: None,
            vectors_mtime: None,
            echo_cache: None,
        };
        let index = CardVectorIndex::from_owned(
            "test".into(),
            "test".into(),
            String::new(),
            2,
            vec!["gone".into(), "a".into(), "b".into()],
            vec![[0; 32]; 3],
            vec![1.0; 3],
            vec![100, 0, 80, 60, 0, 100],
        );
        let check = |req: SearchRequest, expected: &str| {
            let filter = engine.file_filter(&req).unwrap();
            for prefilter in [None, filter.as_ref()] {
                let hits = engine
                    .vector_hits(&index, &[1.0, 0.0], 1, &req, prefilter, &HashSet::new())
                    .unwrap();
                assert_eq!(hits.ranked[0].0, expected);
                assert!(passes_filters(&hits.metas[expected], &req));
            }
        };
        for (session, expected) in [("skip", "b"), ("absent", "a")] {
            check(
                SearchRequest {
                    exclude_sessions: vec![session.into()],
                    ..Default::default()
                },
                expected,
            );
        }
        // The lexical leg already supplied metadata for this hybrid hit.
        let req = SearchRequest {
            workspaces: vec!["wanted".into()],
            ..Default::default()
        };
        let filter = engine.file_filter(&req).unwrap();
        let hits = engine
            .vector_hits(
                &index,
                &[1.0, 0.0],
                1,
                &req,
                filter.as_ref(),
                &HashSet::from(["b"]),
            )
            .unwrap();
        assert_eq!(hits.ranked[0].0, "b");
        assert!(hits.metas.is_empty());

        let mut workspaces = vec!["absent".to_string(); 1000];
        workspaces.push("wanted".into());
        check(
            SearchRequest {
                workspaces,
                ..Default::default()
            },
            "b",
        );
    }

    #[test]
    fn wanted_evidence_skips_blocks_for_minimal_and_summary() {
        assert_eq!(wanted_evidence(None), (true, true, false));
        assert_eq!(wanted_evidence(Some("minimal")), (false, false, false));
        assert_eq!(wanted_evidence(Some("summary")), (true, false, false));
        assert_eq!(wanted_evidence(Some("title,ending")), (true, false, true));
        assert_eq!(wanted_evidence(Some("snippet")), (false, true, false));
    }

    #[test]
    fn parse_ref_splits_trailing_line_only() {
        assert_eq!(parse_ref("codex/abc.jsonl:42"), ("codex/abc.jsonl", Some(42)));
        assert_eq!(parse_ref("codex/abc.jsonl"), ("codex/abc.jsonl", None));
        assert_eq!(parse_ref("sess-1234"), ("sess-1234", None));
    }

    #[test]
    fn build_or_query_skips_not_and_single_term() {
        let e1 = explain_query("alpha beta", true);
        assert_eq!(build_or_query(&e1).as_deref(), Some("alpha OR beta"));
        let e2 = explain_query("alpha NOT beta", true);
        assert_eq!(build_or_query(&e2), None);
        let e3 = explain_query("alpha", true);
        assert_eq!(build_or_query(&e3), None);
    }

    #[test]
    fn auto_hybrid_requires_80_pct_vector_coverage() {
        assert!(!auto_hybrid_coverage_ok(0, 1000));
        assert!(!auto_hybrid_coverage_ok(799, 1000));
        assert!(auto_hybrid_coverage_ok(800, 1000));
        assert!(auto_hybrid_coverage_ok(1000, 1000));
        assert!(auto_hybrid_coverage_ok(5, 0));
    }

    #[test]
    fn first_config_line_skips_comments_and_blanks() {
        let raw = "\n  # comment\n  http://127.0.0.1:8080/v1/embeddings  \nhttp://ignored\n";
        assert_eq!(
            first_config_line(raw).as_deref(),
            Some("http://127.0.0.1:8080/v1/embeddings")
        );
        assert_eq!(first_config_line("# only comment\n  \n"), None);
    }

    #[test]
    fn google_is_used_only_when_asked_for_or_its_key_file_is_the_only_setup() {
        let gem = "gemini-embedding-2";
        let (local, google) = (Some("http://127.0.0.1:1/v1/embeddings"), Some("https://generativelanguage.googleapis.com/v1beta"));
        let of = |m: &str| (EmbedProvider::detect(None, "", m), m.to_string());
        let made = |m: &str| (of(m).0.as_str().to_string(), m.to_string());
        // (provider flag, configured server, stored model, key file) -> model
        for (prov, ep, stored, key, want) in [
            (None, None, None, true, gem),
            (None, None, Some(gem), true, gem),
            (None, None, Some("gemini-embedding-001"), true, "gemini-embedding-001"),
            (None, None, Some("qwen"), true, gem),
            (None, None, None, false, "local-embed"),
            (None, None, Some("qwen"), false, "qwen"),
            (None, None, Some(gem), false, gem),
            (None, local, None, true, "local-embed"),
            (None, local, Some("qwen"), true, "qwen"),
            (None, local, Some(gem), true, "local-embed"),
            (None, google, None, false, gem),
            (Some("gemini"), local, Some("qwen"), false, gem),
            (Some("gemini"), None, Some(gem), false, gem),
            (Some("openai"), None, Some("qwen"), true, "qwen"),
            (Some("openai"), None, Some(gem), true, "local-embed"),
        ] {
            let stored: Vec<_> = stored.iter().map(|m: &&str| made(m)).collect();
            assert_eq!(default_embed_model(prov, ep, &stored, key), of(want), "{prov:?} {ep:?} {stored:?} {key}");
        }
        // A change from Google to a local model that is half built goes on with that model.
        let half = [made(gem), made("qwen")];
        assert_eq!(default_embed_model(None, local, &half, true), of("qwen"));
        assert_eq!(default_embed_model(None, None, &half, true), of(gem));
        // A local server may serve a model under Google's name: it stays local.
        let named = [("openai".to_string(), gem.to_string())];
        for ep in [local, None] {
            assert_eq!(default_embed_model(None, ep, &named, false), (EmbedProvider::OpenAi, gem.to_string()));
        }
        assert_eq!(default_embed_model(None, None, &named, true), of(gem)); // the key file asks for Google
    }

    #[test]
    fn collapse_cross_agent_mirrors_dedups_router_pairs_only() {
        let mk_hit = |file: &str, session: &str, agent: &str, cwd: &str, fts: i64, lts: i64| {
            CandidateHit {
                raw: RawHit {
                    file: file.to_string(),
                    line: 1,
                    block: 0,
                    preview: String::new(),
                    ts: 0,
                },
                meta: StreamMeta {
                    file: file.to_string(),
                    agent: agent.to_string(),
                    origin_agent: agent.to_string(),
                    parser_agent: agent.to_string(),
                    key: file.to_string(),
                    version: 1,
                    session: session.to_string(),
                    cwd: Some(cwd.to_string()),
                    store_off: 0,
                    content_off: 0,
                    lines: 10,
                    docs: 10,
                    first_ts: fts,
                    last_ts: lts,
                },
                semantic_only: false,
                semantic_score: None,
            }
        };
        let mk_acc = |first: &str| CardAccumulator {
            first: Some(first.to_string()),
            users: vec![],
            last: String::new(),
            assistant: None,
        };
        let prompt = "we were working on building a better version of cass for retrieval";
        let mut accs = HashMap::new();
        accs.insert("agy/1.jsonl".to_string(), mk_acc(prompt));
        accs.insert("cc/1.jsonl".to_string(), mk_acc(prompt));
        accs.insert("cc/later.jsonl".to_string(), mk_acc(prompt));
        accs.insert("agy/short.jsonl".to_string(), mk_acc("continue"));
        accs.insert("cc/short.jsonl".to_string(), mk_acc("continue"));

        let cands = vec![
            // Active pair: overlapping lifetimes across antigravity and claude -> collapse 2nd.
            mk_hit("agy/1.jsonl", "s1", "antigravity", "/repo", 1_000_000, 1_005_000),
            mk_hit("cc/1.jsonl", "s2", "claude", "/repo/", 999_963, 1_080_000),
            // Separate conversation days later with same prompt -> non-overlapping, keep!
            mk_hit("cc/later.jsonl", "s3", "claude", "/repo", 2_000_000, 2_001_000),
            // Short generic prompt (< 24 chars) -> never collapse!
            mk_hit("agy/short.jsonl", "s4", "antigravity", "/repo", 1_000_000, 1_001_000),
            mk_hit("cc/short.jsonl", "s5", "claude", "/repo", 1_000_005, 1_001_000),
        ];
        let helper_mains = HashMap::new();
        let (kept, collapsed) = collapse_cross_agent_mirrors(cands, &accs, &helper_mains);
        assert_eq!(collapsed, 1);
        let kept_files: Vec<&str> = kept.iter().map(|c| c.meta.file.as_str()).collect();
        assert_eq!(
            kept_files,
            vec!["agy/1.jsonl", "cc/later.jsonl", "agy/short.jsonl", "cc/short.jsonl"]
        );
    }

    #[test]
    fn embed_lock_blocks_concurrent_and_recovers_stale() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let lp = std::env::temp_dir().join(format!("hov-embed-lock-test-{nanos}.lock"));
        {
            let _guard = EmbedLock::acquire(&lp).unwrap();
            assert!(EmbedLock::acquire(&lp).is_err());
        }
        assert!(!lp.exists());
        // Write a dead PID (u32::MAX / 2) and confirm stale lock recovery on Linux.
        fs::write(&lp, "999999999\n").unwrap();
        let _guard2 = EmbedLock::acquire(&lp).unwrap();
        drop(_guard2);
        assert!(!lp.exists());
    }

    fn engine_over(rows: &str) -> SearchEngine {
        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(&format!(
            "CREATE TABLE streams (file TEXT PRIMARY KEY, agent, key, version, session, cwd,
                store_off, content_off, lines, first_ts, last_ts, docs);
             INSERT INTO streams VALUES {rows};"
        ))
        .unwrap();
        SearchEngine {
            index_dir: Default::default(),
            archive_dir: Default::default(),
            index: None,
            index_loaded: true,
            db: DriverDb { conn },
            vectors: None,
            vectors_mtime: None,
            echo_cache: None,
        }
    }

    #[test]
    fn a_session_prefix_opens_only_the_one_session_it_names() {
        let engine = engine_over(
            "('m1','claude','m1',1,'abcd-1111','/w',0,0,1,5,5,1),
             ('x/subagents/agent-1.jsonl','claude','h',1,'abcd-1111','/w',0,0,1,9,9,1),
             ('m2','claude','m2',1,'abcd-2222','/w',0,0,1,7,7,1)",
        );
        assert_eq!(engine.resolve_stream("abcd-1").unwrap().file, "m1");
        assert_eq!(engine.resolve_stream("abcd-2222").unwrap().file, "m2");
        let two = engine.resolve_stream("abcd").unwrap_err();
        assert!(two.contains("abcd-1111") && two.contains("abcd-2222"), "{two}");
        for wild in ["", "%", "_", "%%%%", "____", "abc"] {
            assert!(engine.resolve_stream(wild).is_err(), "{wild:?} opened a session");
        }
    }

    #[test]
    fn timeline_counts_helpers_once_as_sessions_and_fully_as_docs() {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_secs() as i64;
        let engine = engine_over(&format!(
            "('s/subagents/agent-1.jsonl','claude','h',1,'s','/helper',0,0,1,{now},{now},40),
             ('m','claude','m',1,'s','/w',0,0,1,{now},{now},3),
             ('undated','claude','u',1,'u','/w',0,0,1,0,0,500)"
        ));
        let days = engine.timeline(2, Some("claude"), None).unwrap();
        assert_eq!(days.len(), 1);
        assert_eq!((days[0].sessions, days[0].streams, days[0].docs), (1, 2, 43));
        assert_eq!(days[0].agents["claude"], 1);
        assert_eq!(days[0].top_workspaces, ["/w"]);
    }

    #[test]
    fn undated_sessions_do_not_pass_a_date_filter() {
        let engine = engine_over("('u','claude','u',1,'u','/w',0,0,1,0,0,1)");
        let meta = engine.resolve_stream("u").unwrap();
        assert!(passes_filters(&meta, &SearchRequest::default()));
        for (since, until) in [(Some(1), None), (None, Some(i64::MAX))] {
            let req = SearchRequest { since, until, ..Default::default() };
            assert!(!passes_filters(&meta, &req));
        }
    }

    #[test]
    fn a_summary_hit_needs_its_whole_transcript_inside_the_window() {
        let engine = engine_over("('s','claude','s',1,'s','/w',0,0,1,100,900,1)");
        let meta = engine.resolve_stream("s").unwrap();
        let passes = |since, until| {
            let req = SearchRequest { since, until, ..Default::default() };
            (passes_filters(&meta, &req), card_passes_filters(&meta, &req))
        };
        assert_eq!(passes(None, None), (true, true));
        assert_eq!(passes(Some(100), Some(900)), (true, true));
        assert_eq!(passes(Some(101), None), (true, false));
        assert_eq!(passes(None, Some(899)), (true, false));
        assert_eq!(passes(Some(901), None), (false, false));
    }

    #[test]
    fn empty_and_bottomless_searches_are_refused() {
        let mut engine = engine_over("('u','claude','u',1,'u','/w',0,0,1,0,0,1)");
        for (query, offset) in [(" ", 0), ("words", usize::MAX)] {
            let req = SearchRequest { query: query.into(), offset, ..Default::default() };
            assert!(engine.search(&req).is_err());
        }
    }

    /// An index folder with two session cards.
    fn two_card_index() -> PathBuf {
        use flate2::{write::ZlibEncoder, Compression};
        use std::io::Write;

        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let dir = std::env::temp_dir().join(format!("hov-embed-cards-{nanos}-{:?}", std::thread::current().id()));
        fs::create_dir_all(&dir).unwrap();
        let conn = rusqlite::Connection::open(dir.join("driver.sqlite3")).unwrap();
        conn.execute_batch(
            "CREATE TABLE streams (file TEXT PRIMARY KEY, agent TEXT, session TEXT, cwd TEXT, last_ts INTEGER);
             CREATE TABLE file_cards (file TEXT PRIMARY KEY, digest BLOB, accumulator BLOB);",
        )
        .unwrap();
        for (i, file) in ["codex/a.jsonl", "codex/b.jsonl"].iter().enumerate() {
            let mut enc = ZlibEncoder::new(Vec::new(), Compression::default());
            let card = serde_json::json!({"title": file, "user": [file], "files": [], "cmds": [], "tools": [], "tail": []});
            enc.write_all(card.to_string().as_bytes()).unwrap();
            conn.execute("INSERT INTO streams VALUES (?1, 'claude', ?1, '/w', ?2)", rusqlite::params![file, i as i64])
                .unwrap();
            conn.execute(
                "INSERT INTO file_cards VALUES (?1, ?2, ?3)",
                rusqlite::params![file, [i as u8 + 1; 32].as_slice(), enc.finish().unwrap()],
            )
            .unwrap();
        }
        dir
    }

    /// An embedding server that answers one request with 1500 numbers a card, then goes away.
    fn one_answer_server() -> (String, std::thread::JoinHandle<()>) {
        answering_server(1, "")
    }

    /// Answers `answers` requests; `served` is the model a gateway names in its reply, if any.
    fn answering_server(answers: usize, served: &str) -> (String, std::thread::JoinHandle<()>) {
        use std::io::{BufRead, BufReader, Read, Write};
        let header = if served.is_empty() { String::new() } else { format!("x-litellm-model-name: openai/{served}\r\n") };

        let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let endpoint = format!("http://{}/v1/embeddings", server.local_addr().unwrap());
        let answered = std::thread::spawn(move || {
            for _ in 0..answers {
                let (mut socket, _) = server.accept().unwrap();
                let mut reader = BufReader::new(socket.try_clone().unwrap());
                let (mut line, mut length) = (String::new(), 0usize);
                while reader.read_line(&mut line).unwrap() > 2 {
                    if let Some(n) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                        length = n.trim().parse().unwrap();
                    }
                    line.clear();
                }
                let mut body = vec![0; length];
                reader.read_exact(&mut body).unwrap();
                let asked: serde_json::Value = serde_json::from_slice(&body).unwrap();
                let cards = asked["input"].as_array().map_or(1, Vec::len);
                let rows: Vec<_> = (0..cards)
                    .map(|i| serde_json::json!({"index": i, "embedding": vec![0.5; 1500]}))
                    .collect();
                let reply = serde_json::json!({ "data": rows }).to_string();
                write!(socket, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n{header}Content-Length: {}\r\nConnection: close\r\n\r\n{reply}", reply.len())
                    .unwrap();
            }
        });
        (endpoint, answered)
    }

    #[test]
    fn embed_cards_saves_what_was_done_when_the_server_stops_answering() {
        let dir = two_card_index();
        let run = |endpoint: &str| {
            SearchEngine::open(dir.clone(), dir.clone()).unwrap().embed_cards(&EmbedRequest {
                provider: Some("openai"),
                endpoint: Some(endpoint),
                model: "m",
                api_key: None,
                output_dim: None,
                query_prefix: None,
                batch_size: 1,
                pace_ms: 0,
                max_cards: None,
                max_new: None,
            })
        };
        let stored = || CardVectorIndex::load(&dir.join("cards.vec")).unwrap().map(|v| v.len());
        let (endpoint, answered) = one_answer_server();
        let err = run(&endpoint).unwrap_err();
        answered.join().unwrap();
        assert!(err.contains("saved the 1 of 2 new cards"), "{err}");
        assert_eq!(stored(), Some(1));
        // The next run does only the other one.
        let (endpoint, answered) = one_answer_server();
        let report = run(&endpoint).unwrap();
        answered.join().unwrap();
        assert_eq!((report.reused, report.newly_embedded), (1, 1));
        // A server that never answers leaves no file where there was none.
        fs::remove_file(dir.join("cards.vec")).unwrap();
        assert!(!run(&endpoint).unwrap_err().contains("saved"));
        assert!(!dir.join("cards.vec").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_gateway_that_serves_another_model_under_the_same_name_is_noticed() {
        let dir = two_card_index();
        let run = |name: &str, served: &str, answers: usize, max_new: Option<usize>| {
            let (endpoint, answered) = answering_server(answers, served);
            let report = SearchEngine::open(dir.clone(), dir.clone()).unwrap().embed_cards(&EmbedRequest {
                provider: Some("openai"),
                endpoint: Some(&endpoint),
                model: name,
                api_key: None,
                output_dim: None,
                query_prefix: None,
                batch_size: 1,
                pace_ms: 0,
                max_cards: None,
                max_new,
            });
            drop(answered);
            report.map(|r| (r.reused, r.newly_embedded))
        };
        let stored = |name: &str| {
            CardVectorIndex::load(&dir.join(name)).unwrap().map(|v| (v.model.clone(), v.len()))
        };
        let is = |model: &str, n: usize| Some((model.to_string(), n));
        let search = |served: &str| {
            let (endpoint, _) = answering_server(1, served);
            let req = SearchRequest { query: "words".into(), embed_endpoint: Some(endpoint), ..Default::default() };
            let plan = SearchEngine::open(dir.clone(), dir.clone()).unwrap().prepare_query_embed(&req).unwrap();
            assert_eq!(plan.model, "lane");
            spawn_query_embed(plan).join().unwrap()
        };
        let change_card = |file: &str, digest: u8| {
            let conn = rusqlite::Connection::open(dir.join("driver.sqlite3")).unwrap();
            conn.execute("UPDATE file_cards SET digest = ?1 WHERE file = ?2", rusqlite::params![[digest; 32].as_slice(), file])
                .unwrap()
        };

        // Made by asking the server for the model itself, then moved behind a gateway's name:
        // the same model, so the card that did not change keeps its numbers.
        assert_eq!(run("a", "", 2, None).unwrap().1, 2);
        let changed = CardVectorIndex::load(&dir.join("cards.vec")).unwrap().unwrap().file_str(0).to_string();
        assert_eq!(change_card(&changed, 7), 1);
        let (reused, new) = run("lane", "a", 2, None).unwrap();
        assert_eq!((reused, new), (1, 1));
        assert_eq!(stored("cards.vec"), is("lane (a)", 2));
        assert!(search("a").is_ok());
        // The same name on a server that does not say what is behind it could be any model.
        assert!(search("").unwrap_err().contains("does not say"));
        assert_eq!(change_card(&changed, 6), 1);
        assert!(run("lane", "", 1, None).unwrap_err().contains("does not say"));
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("lane (a)", 2), None));
        // Asked for by its own name, the model needs no gateway to say so.
        assert_eq!(run("a", "", 1, None).unwrap(), (1, 1));
        assert_eq!(stored("cards.vec"), is("a", 2));
        assert_eq!(change_card(&changed, 5), 1);
        assert_eq!(run("lane", "a", 2, None).unwrap(), (1, 1));

        // The gateway moves on to another model: a search says so instead of comparing the two.
        let err = search("b").unwrap_err();
        assert!(err.contains("lane is now b") && err.contains("a's"), "{err}");
        // No card has changed, and the new model's file starts all the same.
        assert_eq!(run("lane", "b", 2, Some(1)).unwrap().1, 1);
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("lane (a)", 2), is("lane (b)", 1)));
        // From then on each run carries on with the new file without asking twice.
        let (reused, new) = run("lane", "b", 1, None).unwrap();
        assert_eq!((reused, new), (1, 1));
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("lane (b)", 2), None));
        assert!(search("b").is_ok());
        assert!(search("a").is_err());
        // Cutting the stored numbers shorter, or a server that is away, needs no answer.
        assert_eq!(run("lane", "b", 0, None).unwrap(), (2, 0));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_change_of_model_or_card_never_costs_the_vectors_already_there() {
        let dir = two_card_index();
        let run = |model: &str, batch_size: usize, max_new: Option<usize>| {
            let (endpoint, _) = one_answer_server();
            SearchEngine::open(dir.clone(), dir.clone()).unwrap().embed_cards(&EmbedRequest {
                provider: Some("openai"),
                endpoint: Some(&endpoint),
                model,
                api_key: None,
                output_dim: None,
                query_prefix: None,
                batch_size,
                pace_ms: 0,
                max_cards: None,
                max_new,
            })
        };
        let stored = |name: &str| {
            CardVectorIndex::load(&dir.join(name)).unwrap().map(|v| (v.model.clone(), v.len()))
        };
        let is = |model: &str, n: usize| Some((model.to_string(), n));
        // A search asks the model its vectors came from, whatever the setting names by then.
        std::env::set_var("HOV_EMBED_MODEL", "new");
        let asked = || {
            let endpoint = Some("http://127.0.0.1:9/v1/embeddings".to_string());
            let req = SearchRequest { query: "words".into(), embed_endpoint: endpoint, ..Default::default() };
            SearchEngine::open(dir.clone(), dir.clone()).unwrap().prepare_query_embed(&req).unwrap().model
        };
        assert_eq!(run("old", 2, None).unwrap().newly_embedded, 2);

        // The new model's server fails halfway: the old file is whole, and so is the half done.
        assert!(run("new", 1, None).is_err());
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("old", 2), is("new", 1)));
        assert_eq!(asked(), "old");
        // A scheduled run of the old model in between touches neither.
        assert_eq!(run("old", 1, None).unwrap().reused, 2);
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("old", 2), is("new", 1)));
        // The next run of the new one finishes it, and only then does it take over.
        let report = run("new", 1, None).unwrap();
        assert_eq!((report.reused, report.newly_embedded), (1, 1));
        assert_eq!(stored("cards.vec"), is("new", 2));
        assert!(!dir.join("cards.vec.next").exists());
        assert_eq!(asked(), "new");
        std::env::remove_var("HOV_EMBED_MODEL");

        // A cap leaves cards for later, so the old file stays too.
        assert_eq!(run("third", 1, Some(1)).unwrap().newly_embedded, 1);
        assert_eq!((stored("cards.vec"), stored("cards.vec.next")), (is("new", 2), is("third", 1)));

        // Both cards change and one gets new numbers: the other keeps its old ones.
        let conn = rusqlite::Connection::open(dir.join("driver.sqlite3")).unwrap();
        conn.execute("UPDATE file_cards SET digest = ?1", [[9u8; 32].as_slice()]).unwrap();
        drop(conn);
        assert!(run("new", 1, None).is_err());
        assert_eq!(stored("cards.vec"), is("new", 2));
        let report = run("new", 1, None).unwrap();
        assert_eq!((report.reused, report.newly_embedded, report.total_cards), (1, 1, 2));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn embed_cards_caps_new_vectors_cuts_stored_ones_and_leaves_an_unchanged_file_alone() {
        let dir = two_card_index();
        let (endpoint, answered) = one_answer_server();

        let embed = |output_dim: Option<usize>, max_new: Option<usize>| {
            let mut engine = SearchEngine::open(dir.clone(), dir.clone()).unwrap();
            let report = engine
                .embed_cards(&EmbedRequest {
                    provider: Some("openai"),
                    endpoint: Some(&endpoint),
                    model: "m",
                    api_key: None,
                    output_dim,
                    query_prefix: None,
                    batch_size: 8,
                    pace_ms: 0,
                    max_cards: None,
                    max_new,
                })
                .unwrap();
            let written = fs::metadata(dir.join("cards.vec")).unwrap().modified().unwrap();
            ((report.dim, report.reused, report.newly_embedded), written)
        };
        assert_eq!(embed(None, None).0, (1024, 0, 2));
        answered.join().unwrap();
        // The server is gone: every run from here must do without it.
        let (cut, written) = embed(Some(512), Some(0));
        assert_eq!(cut, (512, 2, 0));
        assert_eq!(embed(None, None), ((512, 2, 0), written));
        let stored = CardVectorIndex::load(&dir.join("cards.vec")).unwrap().unwrap();
        assert_eq!((stored.dim, stored.len()), (512, 2));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn collect_embed_candidates_two_phase_skips_reused_blobs_and_honors_caps() {
        use flate2::{write::ZlibEncoder, Compression};
        use std::io::Write;

        let conn = rusqlite::Connection::open_in_memory().unwrap();
        conn.execute_batch(
            "CREATE TABLE streams (
                 file TEXT PRIMARY KEY,
                 agent TEXT NOT NULL,
                 session TEXT NOT NULL,
                 cwd TEXT,
                 lines INTEGER NOT NULL,
                 last_ts INTEGER
             );
             CREATE TABLE file_cards (
                 file TEXT PRIMARY KEY,
                 digest BLOB NOT NULL,
                 accumulator BLOB NOT NULL
             );",
        )
        .unwrap();

        let make_blob = |title: &str| -> Vec<u8> {
            let payload = serde_json::json!({
                "title": title,
                "user": [title],
                "files": [],
                "cmds": [],
                "tools": [],
                "tail": []
            });
            let mut enc = ZlibEncoder::new(Vec::new(), Compression::default());
            enc.write_all(payload.to_string().as_bytes()).unwrap();
            enc.finish().unwrap()
        };

        let d_reused = [1u8; 32];
        let d_new1 = [2u8; 32];
        let d_empty = [3u8; 32];
        let d_new2 = [4u8; 32];
        let d_reused2 = [5u8; 32];

        // Reused cards intentionally store invalid zlib bytes in `accumulator` so
        // decoding them would fail; two-phase collection must never read them.
        let rows = [
            ("codex/r1.jsonl", "codex", Some("/work/app"), 500, d_reused, b"NOT_ZLIB".to_vec()),
            ("codex/n1.jsonl", "codex", Some("/work/app"), 400, d_new1, make_blob("first new card")),
            ("codex/em.jsonl", "codex", None, 300, d_empty, make_blob("")),
            ("codex/n2.jsonl", "codex", Some("/work/app"), 200, d_new2, make_blob("second new card")),
            ("codex/r2.jsonl", "codex", Some("/work/app"), 100, d_reused2, b"NOT_ZLIB".to_vec()),
        ];
        conn.execute_batch(
            "INSERT INTO streams VALUES ('codex/bad.jsonl', 'codex', 'bad', NULL, 1, 600);
             INSERT INTO file_cards VALUES ('codex/bad.jsonl', x'01', x'00');",
        )
        .unwrap();
        for (file, agent, cwd, ts, dig, blob) in &rows {
            conn.execute(
                "INSERT INTO streams (file, agent, session, cwd, lines, last_ts) VALUES (?1, ?2, ?3, ?4, 1, ?5)",
                rusqlite::params![file, agent, file, cwd, ts],
            )
            .unwrap();
            conn.execute(
                "INSERT INTO file_cards (file, digest, accumulator) VALUES (?1, ?2, ?3)",
                rusqlite::params![file, dig.as_slice(), blob.as_slice()],
            )
            .unwrap();
        }

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let vec_path = std::env::temp_dir().join(format!("hov-embed-cand-{nanos}.vec"));
        let (s1, q1) = quantize_normalized(&[1.0, 0.0, 0.0, 0.0]);
        let (s2, q2) = quantize_normalized(&[0.0, 1.0, 0.0, 0.0]);
        let mut matrix = Vec::new();
        matrix.extend_from_slice(&q1);
        matrix.extend_from_slice(&q2);
        CardVectorIndex::save_parts_atomic(
            &vec_path,
            "gemini",
            "test-model",
            "",
            4,
            &["codex/r1.jsonl".to_string(), "codex/r2.jsonl".to_string()],
            &[d_reused, d_reused2],
            &[s1, s2],
            &matrix,
        )
        .unwrap();
        let prev = CardVectorIndex::load(&vec_path).unwrap().unwrap();
        let _ = fs::remove_file(&vec_path);

        let mut prev_by_file: HashMap<&str, usize> = HashMap::new();
        for i in 0..prev.len() {
            prev_by_file.insert(prev.file_str(i), i);
        }

        // Full scan: 2 reused (never decoded), 1 skipped_empty, 2 new pending.
        let all = collect_embed_candidates(&conn, Some(&prev), &prev_by_file, 4, None, None).unwrap();
        assert_eq!(all.reused, 2);
        assert_eq!(all.skipped_empty, 1);
        assert_eq!(all.out_files, vec!["codex/r1.jsonl", "codex/r2.jsonl"]);
        assert_eq!(
            all.pending.iter().map(|(f, _, _)| f.as_str()).collect::<Vec<_>>(),
            vec!["codex/n1.jsonl", "codex/n2.jsonl"]
        );

        // A shorter target cuts the reused rows and keeps them unit length.
        let cut = collect_embed_candidates(&conn, Some(&prev), &prev_by_file, 2, None, None).unwrap();
        assert_eq!(cut.out_matrix, vec![127, 0, 0, 127]);
        assert!(cut.out_scales.iter().all(|s| (s * 127.0 - 1.0).abs() < 1e-6));

        // max_new=1 caps new cards while still reusing all existing vectors.
        let capped_new =
            collect_embed_candidates(&conn, Some(&prev), &prev_by_file, 4, None, Some(1)).unwrap();
        assert_eq!(capped_new.reused, 2);
        assert_eq!(capped_new.pending.len(), 1);
        assert_eq!(capped_new.pending[0].0, "codex/n1.jsonl");

        // max_cards=2 preserves exact last_ts DESC order across reused + new (r1 then n1).
        let capped_total =
            collect_embed_candidates(&conn, Some(&prev), &prev_by_file, 4, Some(2), None).unwrap();
        assert_eq!(capped_total.reused, 1);
        assert_eq!(capped_total.out_files, vec!["codex/r1.jsonl"]);
        assert_eq!(capped_total.pending.len(), 1);
        assert_eq!(capped_total.pending[0].0, "codex/n1.jsonl");
    }
}
