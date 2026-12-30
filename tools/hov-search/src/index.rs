//! Tantivy lexical index engine (`tantivy-2`), exact `fmt3` word-order proximity reranker
//! over native `WithFreqsAndPositions` postings, fast-field session/file grouping collectors,
//! retained `IndexHandle` for sub-20ms resident search, and drop-in backend CLI compatibility.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap, HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::ops::Bound;
use std::path::{Path, PathBuf};
use std::process;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::SystemTime;

use serde::{Deserialize, Serialize};
use tantivy::collector::{Collector, SegmentCollector, TopDocs};
use tantivy::directory::{Directory, MmapDirectory};
use tantivy::postings::Postings;
use tantivy::query::{
    AllQuery, BooleanQuery, ConstScoreQuery, DisjunctionMaxQuery, EmptyQuery, Occur, PhraseQuery,
    Query, RangeQuery, TermQuery, TermSetQuery,
};
use tantivy::schema::{
    Field, IndexRecordOption, Schema, TextFieldIndexing, TextOptions, Value, FAST, STORED, STRING,
};
use tantivy::store::{Compressor, ZstdCompressor};
use tantivy::tokenizer::{Token as TantivyToken, TokenStream, Tokenizer};
use tantivy::{
    DocAddress, DocId, DocSet, Index, IndexReader, IndexSettings, ReloadPolicy, Score, Searcher,
    SegmentOrdinal, SegmentReader, TantivyDocument, Term,
};

use crate::query_parser::{lex_query, parse_query, CompiledGlob, Expr};

/// Bumped when stored documents change shape: an index of another format is built again.
/// `tantivy-2` added each message's own time (`ts`).
pub const FORMAT_TAG: &str = "tantivy-2";
pub const STALE_EXIT: i32 = 4;
const PREV_CHARS: usize = 200;
const MAX_TOKEN_BYTES: usize = 256;
const TOKENIZER_NAME: &str = "alnum_lower";

#[derive(Clone)]
pub struct AlnumLowerTokenizer;

pub struct AlnumTokenStream {
    tokens: Vec<TantivyToken>,
    index: usize,
}

impl TokenStream for AlnumTokenStream {
    fn advance(&mut self) -> bool {
        if self.index < self.tokens.len() {
            self.index += 1;
            true
        } else {
            false
        }
    }

    fn token(&self) -> &TantivyToken {
        &self.tokens[self.index - 1]
    }

    fn token_mut(&mut self) -> &mut TantivyToken {
        &mut self.tokens[self.index - 1]
    }
}

impl Tokenizer for AlnumLowerTokenizer {
    type TokenStream<'a> = AlnumTokenStream;

    fn token_stream<'a>(&'a mut self, text: &'a str) -> Self::TokenStream<'a> {
        let mut tokens = Vec::new();
        let mut position = 0usize;
        let mut start: Option<usize> = None;

        for (idx, ch) in text.char_indices() {
            if ch.is_alphanumeric() {
                if start.is_none() {
                    start = Some(idx);
                }
            } else if let Some(st) = start.take() {
                let slice = &text[st..idx];
                if slice.len() <= MAX_TOKEN_BYTES {
                    let lowered = slice.to_lowercase();
                    if lowered.len() <= MAX_TOKEN_BYTES {
                        tokens.push(TantivyToken {
                            offset_from: st,
                            offset_to: idx,
                            position,
                            text: lowered,
                            position_length: 1,
                        });
                    }
                }
                position += 1;
            }
        }
        if let Some(st) = start {
            let slice = &text[st..];
            if slice.len() <= MAX_TOKEN_BYTES {
                let lowered = slice.to_lowercase();
                if lowered.len() <= MAX_TOKEN_BYTES {
                    tokens.push(TantivyToken {
                        offset_from: st,
                        offset_to: text.len(),
                        position,
                        text: lowered,
                        position_length: 1,
                    });
                }
            }
        }

        AlnumTokenStream { tokens, index: 0 }
    }
}

#[derive(Clone, Copy)]
pub struct Fields {
    pub text: Field,
    pub id: Field,
    pub file: Field,
    pub prefix: Field,
    pub session: Field,
    pub preview: Field,
    pub ts: Field,
}

fn build_schema() -> (Schema, Fields) {
    let mut sb = Schema::builder();
    let text_indexing = TextFieldIndexing::default()
        .set_tokenizer(TOKENIZER_NAME)
        .set_index_option(IndexRecordOption::WithFreqsAndPositions);
    let text_opts = TextOptions::default().set_indexing_options(text_indexing);

    let text = sb.add_text_field("text", text_opts);
    let id = sb.add_text_field("id", STORED);
    let file = sb.add_text_field("file", STRING | FAST);
    let prefix = sb.add_text_field("prefix", FAST);
    let session = sb.add_text_field("session", FAST | STORED);
    let preview = sb.add_text_field("preview", STORED);
    let ts = sb.add_i64_field("ts", FAST);
    (
        sb.build(),
        Fields {
            text,
            id,
            file,
            prefix,
            session,
            preview,
            ts,
        },
    )
}

fn fields_from_schema(schema: &Schema) -> tantivy::Result<Fields> {
    Ok(Fields {
        text: schema.get_field("text")?,
        id: schema.get_field("id")?,
        file: schema.get_field("file")?,
        prefix: schema.get_field("prefix")?,
        session: schema.get_field("session")?,
        preview: schema.get_field("preview")?,
        ts: schema.get_field("ts")?,
    })
}

fn register_tokenizers(index: &Index) {
    index
        .tokenizers()
        .register(TOKENIZER_NAME, AlnumLowerTokenizer);
}

#[derive(Serialize, Deserialize)]
struct FormatManifest {
    fmt: serde_json::Value,
}

fn dir_is_empty(dir: &Path) -> io::Result<bool> {
    if !dir.exists() {
        return Ok(true);
    }
    let mut it = fs::read_dir(dir)?;
    Ok(it.next().is_none())
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FormatCheck {
    Empty,
    Valid,
    Stale(String),
}

/// Non-exiting format inspection for `doctor`, `status`, and library callers.
pub fn inspect_format(dir: &Path) -> io::Result<FormatCheck> {
    if dir_is_empty(dir)? {
        return Ok(FormatCheck::Empty);
    }
    let manifest_path = dir.join("manifest.json");
    let meta_path = dir.join("meta.json");
    if !manifest_path.exists() || !meta_path.exists() {
        return Ok(FormatCheck::Stale(format!(
            "index in {} is not format {:?}: missing manifest.json or meta.json",
            dir.display(),
            FORMAT_TAG
        )));
    }
    let raw = fs::read_to_string(&manifest_path)?;
    let parsed: Result<FormatManifest, _> = serde_json::from_str(&raw);
    match parsed {
        Ok(m) if m.fmt.as_str() == Some(FORMAT_TAG) => Ok(FormatCheck::Valid),
        Ok(m) => Ok(FormatCheck::Stale(format!(
            "index format {} is not {:?}",
            m.fmt, FORMAT_TAG
        ))),
        Err(_) => Ok(FormatCheck::Stale(format!(
            "index manifest in {} is unreadable for {:?}",
            dir.display(),
            FORMAT_TAG
        ))),
    }
}

/// Drop-in compatibility check matching `session-index-tantivy`: exits with `STALE_EXIT` (4)
/// when the directory contains another format than `FORMAT_TAG`.
pub fn check_format_or_exit(dir: &Path) -> io::Result<bool> {
    match inspect_format(dir)? {
        FormatCheck::Empty => Ok(false),
        FormatCheck::Valid => Ok(true),
        FormatCheck::Stale(msg) => {
            eprintln!("{msg}: the index has to be built again");
            process::exit(STALE_EXIT);
        }
    }
}

fn write_format_manifest(dir: &Path) -> io::Result<()> {
    let tmp = dir.join("manifest.json.tmp");
    let dst = dir.join("manifest.json");
    let body = serde_json::to_string(&FormatManifest {
        fmt: serde_json::Value::String(FORMAT_TAG.to_string()),
    })
    .unwrap();
    {
        let mut f = File::create(&tmp)?;
        f.write_all(body.as_bytes())?;
        f.sync_all()?;
    }
    fs::rename(&tmp, &dst)?;
    Ok(())
}

pub fn open_or_create_index(dir: &Path) -> tantivy::Result<(Index, Fields)> {
    fs::create_dir_all(dir)?;
    let exists = check_format_or_exit(dir)?;
    if exists {
        let mdir = MmapDirectory::open(dir)?;
        let index = Index::open(mdir)?;
        register_tokenizers(&index);
        let fields = fields_from_schema(&index.schema())?;
        Ok((index, fields))
    } else {
        let (schema, fields) = build_schema();
        let settings = IndexSettings {
            docstore_compression: Compressor::Zstd(ZstdCompressor {
                compression_level: Some(3),
            }),
            ..IndexSettings::default()
        };
        let index = Index::builder()
            .schema(schema)
            .settings(settings)
            .create_in_dir(dir)?;
        register_tokenizers(&index);
        write_format_manifest(dir)?;
        Ok((index, fields))
    }
}

pub fn open_existing_index(dir: &Path) -> tantivy::Result<Option<(Index, Fields)>> {
    if !check_format_or_exit(dir)? {
        return Ok(None);
    }
    let mdir = MmapDirectory::open(dir)?;
    let index = Index::open(mdir)?;
    register_tokenizers(&index);
    let fields = fields_from_schema(&index.schema())?;
    Ok(Some((index, fields)))
}

pub use crate::db::ResolvedFileFilter as FileFilter;

#[derive(Debug, Clone)]
pub struct RawHit {
    pub file: String,
    pub line: usize,
    pub block: usize,
    pub preview: String,
    /// When the message was written, in Unix seconds; 0 when its transcript does not say.
    pub ts: i64,
}

/// Unix seconds, both ends included; `None` leaves that end open.
#[derive(Debug, Clone, Copy, Default)]
pub struct TimeWindow {
    pub since: Option<i64>,
    pub until: Option<i64>,
}

#[derive(Debug, Clone)]
pub struct IndexSummary {
    pub num_docs: u64,
    pub num_segments: usize,
}

/// Map the index with kernel read-ahead off. A search looks up terms, stored previews and column
/// values all over files of up to gigabytes, and with read-ahead (8 MB on our hosts) each cold
/// look-up reads megabytes to use a few bytes: 1.1 to 1.9 GB for one search.
#[cfg(unix)]
fn open_for_search(dir: &Path) -> tantivy::Result<MmapDirectory> {
    Ok(MmapDirectory::open_with_madvice(dir, tantivy::directory::Advice::Random)?)
}

/// Turn read-ahead back on for postings and positions, which a search reads in long runs: without
/// it a cold search for very common words took 15 to 20 s, not 2. Best effort, as it only changes
/// speed.
#[cfg(unix)]
fn read_ahead_in_postings(mdir: &MmapDirectory, dir: &Path) {
    for entry in fs::read_dir(dir).into_iter().flatten().flatten() {
        let name = PathBuf::from(entry.file_name());
        if !name.extension().is_some_and(|ext| ext == "idx" || ext == "pos") {
            continue;
        }
        // The directory hands out the mapping the reader already holds.
        let Ok(handle) = mdir.get_file_handle(&name) else {
            continue;
        };
        if let Ok(bytes) = handle.read_bytes(0..handle.len()) {
            // SAFETY: the range is a whole live file mapping, and MADV_NORMAL changes no contents.
            unsafe {
                libc::madvise(bytes.as_ptr() as *mut _, bytes.len(), libc::MADV_NORMAL);
            }
        }
    }
}

#[cfg(not(unix))]
fn open_for_search(dir: &Path) -> tantivy::Result<MmapDirectory> {
    Ok(MmapDirectory::open(dir)?)
}

#[cfg(not(unix))]
fn read_ahead_in_postings(_mdir: &MmapDirectory, _dir: &Path) {}

/// Retained Tantivy index handle supporting zero-overhead repeated searches and automatic
/// reload when `meta.json` changes on disk (e.g., after background indexer commits).
pub struct IndexHandle {
    dir: PathBuf,
    mdir: MmapDirectory,
    _index: Index,
    reader: IndexReader,
    fields: Fields,
    meta_mtime: Option<SystemTime>,
}

impl IndexHandle {
    pub fn open(backend_dir: &Path) -> tantivy::Result<Option<Self>> {
        match inspect_format(backend_dir)? {
            FormatCheck::Empty => return Ok(None),
            FormatCheck::Stale(msg) => {
                return Err(tantivy::TantivyError::InvalidArgument(msg));
            }
            FormatCheck::Valid => {}
        }
        let mdir = open_for_search(backend_dir)?;
        let mut index = Index::open(mdir.clone())?;
        register_tokenizers(&index);
        let search_threads = env::var("HOV_SEARCH_THREADS")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .unwrap_or_else(|| {
                std::thread::available_parallelism()
                    .map(|n| n.get())
                    .unwrap_or(1)
                    .min(8)
            });
        if search_threads > 1 {
            let _ = index.set_multithread_executor(search_threads);
        }
        let fields = fields_from_schema(&index.schema())?;
        let reader = index
            .reader_builder()
            .reload_policy(ReloadPolicy::Manual)
            .try_into()?;
        read_ahead_in_postings(&mdir, backend_dir);
        let meta_mtime = fs::metadata(backend_dir.join("meta.json"))
            .and_then(|m| m.modified())
            .ok();
        Ok(Some(Self {
            dir: backend_dir.to_path_buf(),
            mdir,
            _index: index,
            reader,
            fields,
            meta_mtime,
        }))
    }

    /// Reload reader only when `meta.json` modification time changed on disk.
    pub fn reload_if_needed(&mut self) -> tantivy::Result<bool> {
        let cur_mtime = fs::metadata(self.dir.join("meta.json"))
            .and_then(|m| m.modified())
            .ok();
        if cur_mtime != self.meta_mtime {
            self.reader.reload()?;
            read_ahead_in_postings(&self.mdir, &self.dir);
            self.meta_mtime = cur_mtime;
            return Ok(true);
        }
        Ok(false)
    }

    pub fn summary(&self) -> IndexSummary {
        let searcher = self.reader.searcher();
        IndexSummary {
            num_docs: searcher.num_docs(),
            num_segments: searcher.segment_readers().len(),
        }
    }

    /// Execute a lexical (+ proximity-first) query directly in-process, returning `RawHit`s
    /// and a boolean indicating whether any wildcard expansion hit `SESSION_WILD_MAX`.
    #[allow(dead_code)]
    pub fn search_raw(
        &self,
        query: &str,
        limit: usize,
        group_by: &str,
    ) -> tantivy::Result<(Vec<RawHit>, bool)> {
        self.search_raw_filtered(query, limit, group_by, None, TimeWindow::default())
    }

    /// Execute a lexical (+ proximity-first) query with an optional fast-field `file`
    /// allow/deny filter pushed directly into Tantivy (via inverted-index `TermSetQuery`
    /// intersection for selective allow-lists `<= 512` files, or per-segment fast-field
    /// ordinal bitsets for broad allow-lists and deny-lists). `window` keeps only messages
    /// written inside it, so a group's best hit is its best one inside the window.
    pub fn search_raw_filtered(
        &self,
        query: &str,
        limit: usize,
        group_by: &str,
        file_filter: Option<&FileFilter>,
        window: TimeWindow,
    ) -> tantivy::Result<(Vec<RawHit>, bool)> {
        const TERM_SET_FILTER_MAX: usize = 512;
        if limit == 0 {
            return Ok((Vec::new(), false));
        }
        if let Some(FileFilter::Allow(allowed)) = file_filter {
            if allowed.is_empty() {
                return Ok((Vec::new(), false));
            }
        }
        let (toks, _syntax) = lex_query(query, upper_ops_only());
        let (tree, _info) = parse_query(&toks);
        let Some(expr) = tree else {
            return Ok((Vec::new(), false));
        };

        let searcher = self.reader.searcher();
        let cap = wild_max();
        let mut ctx = CompileCtx {
            searcher: &searcher,
            text_field: self.fields.text,
            wild_cap: cap,
            truncated: false,
        };
        let compiled = ctx.compile(&expr)?;
        let truncated = ctx.truncated;

        let (effective, collector_filter): (Box<dyn Query>, Option<&FileFilter>) = match file_filter
        {
            Some(FileFilter::Allow(allowed)) if allowed.len() <= TERM_SET_FILTER_MAX => {
                let file_terms: Vec<Term> = allowed
                    .iter()
                    .map(|f| Term::from_field_text(self.fields.file, f))
                    .collect();
                let filter_q: Box<dyn Query> = Box::new(ConstScoreQuery::new(
                    Box::new(TermSetQuery::new(file_terms)),
                    0.0,
                ));
                (
                    Box::new(BooleanQuery::new(vec![
                        (Occur::Must, compiled),
                        (Occur::Must, filter_q),
                    ])),
                    None,
                )
            }
            other => (compiled, other),
        };
        let effective: Box<dyn Query> = if window.since.is_none() && window.until.is_none() {
            effective
        } else {
            // From 1, not 0: a message without a time is in no window.
            let from = Term::from_field_i64(self.fields.ts, window.since.unwrap_or(1).max(1));
            let to = window.until.map(|t| Term::from_field_i64(self.fields.ts, t));
            let in_window = RangeQuery::new(
                Bound::Included(from),
                to.map_or(Bound::Unbounded, Bound::Included),
            );
            Box::new(BooleanQuery::new(vec![
                (Occur::Must, effective),
                (Occur::Must, Box::new(ConstScoreQuery::new(Box::new(in_window), 0.0))),
            ]))
        };

        let prox_cfg = ProxConfig::from_env();
        let prox_words = if prox_cfg.enabled {
            plain_shape_words(&expr)
        } else {
            None
        };

        let (addrs, dedup_ids): (Vec<DocAddress>, bool) = match group_by {
            "doc" => {
                if let Some(ref words) = prox_words {
                    (
                        rerank_proximity(
                            &searcher,
                            ProxRequest {
                                compiled: effective.as_ref(),
                                text_field: self.fields.text,
                                words,
                                limit,
                                group_by: "doc",
                                cfg: prox_cfg,
                                file_filter: collector_filter,
                            },
                        )?,
                        true,
                    )
                } else if let Some(ff) = collector_filter {
                    let top = searcher.search(
                        &effective,
                        &FilteredTopDocsCollector {
                            limit,
                            file_filter: ff,
                        },
                    )?;
                    (top.into_iter().map(|(_, a)| a).collect(), true)
                } else {
                    let top = searcher
                        .search(&effective, &TopDocs::with_limit(limit).order_by_score())?;
                    (top.into_iter().map(|(_, a)| a).collect(), true)
                }
            }
            "file" | "session" => {
                if let Some(ref words) = prox_words {
                    (
                        rerank_proximity(
                            &searcher,
                            ProxRequest {
                                compiled: effective.as_ref(),
                                text_field: self.fields.text,
                                words,
                                limit,
                                group_by,
                                cfg: prox_cfg,
                                file_filter: collector_filter,
                            },
                        )?,
                        false,
                    )
                } else {
                    let field_name = if group_by == "file" { "file" } else { "session" };
                    let winners = searcher.search(
                        &effective,
                        &GroupTopCollector {
                            field: field_name,
                            limit,
                            file_filter: collector_filter,
                        },
                    )?;
                    (winners.into_iter().map(|(_, a)| a).collect(), false)
                }
            }
            other => {
                return Err(tantivy::TantivyError::InvalidArgument(format!(
                    "unknown group_by value: {other}"
                )));
            }
        };

        let hits = materialize_hits(&searcher, self.fields, addrs, dedup_ids)?;
        Ok((hits, truncated))
    }

    #[cfg(test)]
    pub fn count_by_prefix(&self, query: &str) -> tantivy::Result<BTreeMap<String, u64>> {
        let (toks, _syntax) = lex_query(query, upper_ops_only());
        let (tree, _info) = parse_query(&toks);
        let Some(expr) = tree else {
            return Ok(BTreeMap::new());
        };
        let searcher = self.reader.searcher();
        let mut ctx = CompileCtx {
            searcher: &searcher,
            text_field: self.fields.text,
            wild_cap: wild_max(),
            truncated: false,
        };
        let compiled = ctx.compile(&expr)?;
        searcher.search(&compiled, &GroupCountCollector { field: "prefix" })
    }
}

fn parse_doc_id(id: &str) -> Option<(String, usize, usize)> {
    let mut parts = id.rsplitn(3, ':');
    let block: usize = parts.next()?.parse().ok()?;
    let line: usize = parts.next()?.parse().ok()?;
    let file = parts.next()?.to_string();
    Some((file, line, block))
}

fn materialize_hits(
    searcher: &Searcher,
    fields: Fields,
    addrs: impl IntoIterator<Item = DocAddress>,
    dedup_ids: bool,
) -> tantivy::Result<Vec<RawHit>> {
    let mut seen_ids = HashSet::new();
    let mut out = Vec::new();
    for addr in addrs {
        let doc: TantivyDocument = searcher.doc(addr)?;
        let id = doc
            .get_first(fields.id)
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if dedup_ids && !seen_ids.insert(id.to_string()) {
            continue;
        }
        let Some((file, line, block)) = parse_doc_id(id) else {
            continue;
        };
        let preview = doc
            .get_first(fields.preview)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        let ts = searcher
            .segment_reader(addr.segment_ord)
            .fast_fields()
            .i64("ts")?
            .first(addr.doc_id)
            .unwrap_or(0);
        out.push(RawHit {
            file,
            line,
            block,
            preview,
            ts,
        });
    }
    Ok(out)
}

#[derive(Deserialize)]
struct InputDoc {
    id: String,
    session: String,
    #[serde(default)]
    file: Option<String>,
    #[serde(default)]
    ts: i64,
    text: String,
}

fn split_id_prefix(id: &str) -> &str {
    let mut r = id.rsplitn(3, ':');
    let _block = r.next();
    let _line = r.next();
    r.next().unwrap_or(id)
}

fn writer_budget() -> (usize, usize) {
    let heap_mb: usize = env::var("SESSION_TANTIVY_HEAP_MB")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(128)
        .max(15);
    let max_threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(2)
        .min(4);
    let threads: usize = env::var("SESSION_TANTIVY_THREADS")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(max_threads)
        .clamp(1, 16);
    let heap_bytes = (heap_mb * 1024 * 1024).max(threads * 15 * 1024 * 1024);
    (threads, heap_bytes)
}

pub fn cmd_ingest(docs_path: &Path, index_dir: &Path) -> tantivy::Result<()> {
    let (index, fields) = open_or_create_index(index_dir)?;
    let (threads, heap_bytes) = writer_budget();
    let mut writer = index.writer_with_num_threads(threads, heap_bytes)?;

    let file = File::open(docs_path)?;
    let reader = BufReader::with_capacity(1 << 20, file);
    for line_res in reader.lines() {
        let line = line_res?;
        if line.trim().is_empty() {
            continue;
        }
        let rec: InputDoc = serde_json::from_str(&line)
            .map_err(|e| tantivy::TantivyError::InvalidArgument(format!("bad jsonl doc: {e}")))?;
        let prefix = split_id_prefix(&rec.id);
        let file_val = rec.file.as_deref().unwrap_or(prefix);
        let preview: String = rec.text.chars().take(PREV_CHARS).collect();

        let mut doc = TantivyDocument::new();
        doc.add_text(fields.text, &rec.text);
        doc.add_text(fields.id, &rec.id);
        doc.add_text(fields.file, file_val);
        doc.add_text(fields.prefix, prefix);
        doc.add_text(fields.session, &rec.session);
        doc.add_text(fields.preview, &preview);
        doc.add_i64(fields.ts, rec.ts);
        writer.add_document(doc)?;
    }
    writer.commit()?;
    writer.wait_merging_threads()?;
    write_format_manifest(index_dir)?;
    Ok(())
}

pub fn cmd_remove(index_dir: &Path, files_path: &Path) -> tantivy::Result<()> {
    let Some((index, fields)) = open_existing_index(index_dir)? else {
        return Ok(());
    };
    let raw = fs::read_to_string(files_path)?;
    let names: Vec<&str> = raw.lines().filter(|l| !l.trim().is_empty()).collect();
    if names.is_empty() {
        return Ok(());
    }
    let mut writer: tantivy::IndexWriter<TantivyDocument> =
        index.writer_with_num_threads(1, 32 * 1024 * 1024)?;
    for name in names {
        writer.delete_term(Term::from_field_text(fields.file, name));
    }
    writer.commit()?;
    writer.wait_merging_threads()?;
    Ok(())
}

pub fn upper_ops_only() -> bool {
    env::var("SESSION_OPS_UPPERCASE_ONLY")
        .map(|v| v != "0")
        .unwrap_or(true)
}

fn wild_max() -> usize {
    env::var("SESSION_WILD_MAX")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(20_000)
}

fn env_f64(name: &str, default: f64) -> f64 {
    env::var(name)
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(default)
}

fn env_usize(name: &str, default: usize) -> usize {
    env::var(name)
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(default)
}

#[derive(Clone, Copy)]
pub struct ProxConfig {
    pub enabled: bool,
    pub topn: usize,
    pub win: u32,
    pub decay: f64,
    pub wp: f64,
    pub wc: f64,
    pub first: bool,
    pub bonus: f64,
    pub batch0: usize,
    pub batch_max: usize,
    pub stats: bool,
}

impl ProxConfig {
    pub fn from_env() -> Self {
        let batch0 = env_usize("SESSION_PROX_BATCH0", 64).max(1);
        let batch_max = env_usize("SESSION_PROX_BATCH_MAX", 512).max(batch0);
        Self {
            enabled: env::var("SESSION_RANK").map(|v| v != "bm25").unwrap_or(true),
            topn: env_usize("SESSION_PROX_TOPN", 20_000),
            win: env_f64("SESSION_PROX_W", 32.0).max(1.0) as u32,
            decay: env_f64("SESSION_PROX_DECAY", 0.15),
            wp: env_f64("SESSION_PROX_PAIR", 1.0),
            wc: env_f64("SESSION_PROX_CHAIN", 1.0),
            first: env::var("SESSION_PROX_MODE")
                .map(|v| v == "first")
                .unwrap_or(true),
            bonus: env_f64("SESSION_PROX_BONUS", 1.0),
            batch0,
            batch_max,
            stats: env::var("SESSION_PROX_STATS")
                .map(|v| v == "1")
                .unwrap_or(false),
        }
    }
}

/// Exact port of `session-index-backend.py:plain_shape`.
pub fn plain_shape_words(expr: &Expr) -> Option<Vec<String>> {
    if matches!(expr, Expr::Phrase(_)) {
        return None;
    }
    let items: &[Expr] = match expr {
        Expr::And(v) => v.as_slice(),
        other => std::slice::from_ref(other),
    };
    let mut words: Vec<String> = Vec::new();
    for item in items {
        match item {
            Expr::Term(w) => {
                if !words.contains(w) {
                    words.push(w.clone());
                }
            }
            Expr::Phrase(ws) => {
                for w in ws {
                    if !words.contains(w) {
                        words.push(w.clone());
                    }
                }
            }
            Expr::Not(inner) if matches!(inner.as_ref(), Expr::Term(_) | Expr::Phrase(_)) => {}
            _ => return None,
        }
    }
    if words.len() > 1 {
        Some(words)
    } else {
        None
    }
}

/// Exact port of `session-index-backend.py:evidence()`: word-order proximity in [0.0, 1.0].
pub fn compute_evidence(oc: &[Vec<u32>], win: u32, decay: f64, wp: f64, wc: f64) -> f64 {
    let n = oc.len();
    if n < 2 {
        return 0.0;
    }
    let mut pe = 0.0f64;
    for k in 0..(n - 1) {
        let a = &oc[k];
        let nx = &oc[k + 1];
        let mut best: Option<u32> = None;
        let mut j = 0usize;
        for &p in a {
            while j < nx.len() && nx[j] <= p {
                j += 1;
            }
            if j == nx.len() {
                break;
            }
            let g = nx[j] - p;
            if g <= win && best.is_none_or(|b| g < b) {
                best = Some(g);
                if g == 1 {
                    break;
                }
            }
        }
        if let Some(g) = best {
            pe += 1.0 / (1.0 + decay * f64::from(g - 1));
        }
    }
    let mut ce = 0.0f64;
    if n > 2 {
        let min_span = (n - 1) as u32;
        let mut best: Option<u32> = None;
        for &p0 in &oc[0] {
            let mut cur = p0;
            let mut ok = true;
            for occ in &oc[1..] {
                let idx = occ.partition_point(|&pos| pos <= cur);
                if idx == occ.len() || occ[idx] - cur > win {
                    ok = false;
                    break;
                }
                cur = occ[idx];
            }
            if ok {
                let span = cur - p0;
                if best.is_none_or(|b| span < b) {
                    best = Some(span);
                    if span == min_span {
                        break;
                    }
                }
            }
        }
        if let Some(span) = best {
            ce = 1.0 / (1.0 + decay * f64::from(span - min_span));
        }
    }
    let den = wp * (n - 1) as f64 + if n > 2 { wc } else { 0.0 };
    if den > 0.0 {
        (wp * pe + wc * ce) / den
    } else {
        0.0
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct ShardBound {
    buf: [u8; 2],
    len: u8,
}

impl ShardBound {
    const fn one(b: u8) -> Self {
        Self {
            buf: [b, 0],
            len: 1,
        }
    }

    const fn two(b0: u8, b1: u8) -> Self {
        Self {
            buf: [b0, b1],
            len: 2,
        }
    }

    fn as_slice(&self) -> &[u8] {
        &self.buf[..self.len as usize]
    }
}

#[derive(Clone, Copy, Debug)]
struct DictShard {
    lo: Option<ShardBound>,
    hi: Option<ShardBound>,
}

/// Strictly sorted byte boundaries partitioning the entire UTF-8 term space into
/// balanced disjoint sub-ranges (finer splits on `0-9`/`a-f` hex-heavy buckets) so
/// large Tantivy segments scan cleanly across all CPU cores without straggler buckets.
fn build_dict_bounds() -> Vec<ShardBound> {
    let mut bounds = Vec::with_capacity(200);
    for c in b'0'..=b'9' {
        bounds.push(ShardBound::one(c));
        for s in *b"48adg" {
            bounds.push(ShardBound::two(c, s));
        }
    }
    bounds.push(ShardBound::one(b':'));
    for c in b'a'..=b'f' {
        bounds.push(ShardBound::one(c));
        for s in *b"48adgms" {
            bounds.push(ShardBound::two(c, s));
        }
    }
    for c in b'g'..=b'z' {
        bounds.push(ShardBound::one(c));
        for s in *b"ems" {
            bounds.push(ShardBound::two(c, s));
        }
    }
    bounds.push(ShardBound::one(b'{'));
    for b in [0xC2u8, 0xE0, 0xE4, 0xE8] {
        bounds.push(ShardBound::one(b));
    }
    bounds
}

fn build_dict_shards() -> Vec<DictShard> {
    let bounds = build_dict_bounds();
    let mut shards = Vec::with_capacity(bounds.len() + 1);
    let mut prev: Option<ShardBound> = None;
    for b in bounds {
        shards.push(DictShard {
            lo: prev,
            hi: Some(b),
        });
        prev = Some(b);
    }
    shards.push(DictShard { lo: prev, hi: None });
    shards
}

const SHARD_SEGMENT_THRESHOLD: usize = 50_000;

fn scan_segment_wildcard(
    seg: &SegmentReader,
    text_field: Field,
    glob: &CompiledGlob<'_>,
    cap: usize,
    shard: Option<DictShard>,
    per_seg_found: Option<&AtomicUsize>,
    any_exceeded: Option<&AtomicBool>,
) -> tantivy::Result<(Vec<String>, bool)> {
    if any_exceeded.is_some_and(|flag| flag.load(Ordering::Relaxed)) {
        return Ok((Vec::new(), true));
    }
    let inv = seg.inverted_index(text_field)?;
    let dict = inv.terms();
    let pref = glob.prefix();
    let mut local = Vec::new();
    let mut truncated = false;
    if !pref.is_empty() {
        let pure_prefix = glob.is_pure_prefix();
        let mut stream = dict.range().ge(pref).into_stream()?;
        while stream.advance() {
            let k = stream.key();
            if !k.starts_with(pref) {
                break;
            }
            if pure_prefix || glob.matches_bytes(k) {
                if let Ok(s) = std::str::from_utf8(k) {
                    local.push(s.to_string());
                    if local.len() > cap {
                        truncated = true;
                        break;
                    }
                }
            }
        }
    } else {
        let mut stream = if let Some(sh) = shard {
            let mut range = dict.range();
            if let Some(lo_b) = sh.lo.as_ref() {
                range = range.ge(lo_b.as_slice());
            }
            if let Some(hi_b) = sh.hi.as_ref() {
                range = range.lt(hi_b.as_slice());
            }
            range.into_stream()?
        } else {
            dict.stream()?
        };
        let flush_step = 64usize.min(cap.saturating_add(1).max(1));
        let mut pending_found = 0usize;
        let mut scanned = 0usize;
        while stream.advance() {
            scanned += 1;
            if (scanned & 63) == 0 && any_exceeded.is_some_and(|flag| flag.load(Ordering::Relaxed))
            {
                truncated = true;
                break;
            }
            let k = stream.key();
            if glob.matches_bytes(k) {
                if let Ok(s) = std::str::from_utf8(k) {
                    local.push(s.to_string());
                    pending_found += 1;
                    if let Some(seg_cnt) = per_seg_found {
                        if pending_found >= flush_step {
                            let delta = pending_found;
                            pending_found = 0;
                            let prev = seg_cnt.fetch_add(delta, Ordering::Relaxed);
                            if prev + delta > cap {
                                if let Some(flag) = any_exceeded {
                                    flag.store(true, Ordering::Relaxed);
                                }
                                truncated = true;
                                break;
                            }
                        }
                    } else if local.len() > cap {
                        truncated = true;
                        break;
                    }
                }
            }
        }
        if pending_found > 0 {
            if let Some(seg_cnt) = per_seg_found {
                let prev = seg_cnt.fetch_add(pending_found, Ordering::Relaxed);
                if prev + pending_found > cap {
                    if let Some(flag) = any_exceeded {
                        flag.store(true, Ordering::Relaxed);
                    }
                    truncated = true;
                }
            }
        }
    }
    Ok((local, truncated))
}

fn expand_wildcard(
    searcher: &Searcher,
    text_field: Field,
    pattern: &str,
    cap: usize,
) -> tantivy::Result<(Vec<String>, bool)> {
    let glob = CompiledGlob::new(pattern);
    let segs = searcher.segment_readers();
    let mut terms = BTreeSet::new();
    let mut truncated = false;

    if glob.prefix().is_empty() && !segs.is_empty() {
        let mut seg_sizes: Vec<(usize, usize)> = Vec::with_capacity(segs.len());
        for (seg_idx, seg) in segs.iter().enumerate() {
            let num_terms = seg.inverted_index(text_field)?.terms().num_terms();
            if num_terms > 0 {
                seg_sizes.push((seg_idx, num_terms));
            }
        }
        // Largest segments first so any truncated wildcard (`> cap`) trips early stop immediately.
        seg_sizes.sort_by_key(|a| Reverse(a.1));

        let shards = build_dict_shards();
        let mut tasks: Vec<(usize, Option<DictShard>)> = Vec::new();
        for (seg_idx, num_terms) in seg_sizes {
            if num_terms >= SHARD_SEGMENT_THRESHOLD {
                for &shard in &shards {
                    tasks.push((seg_idx, Some(shard)));
                }
            } else {
                tasks.push((seg_idx, None));
            }
        }
        if tasks.len() > 1 {
            let max_workers = std::thread::available_parallelism()
                .map(|n| n.get())
                .unwrap_or(1)
                .min(tasks.len());
            let next_task = AtomicUsize::new(0);
            let per_seg_found: Vec<AtomicUsize> =
                (0..segs.len()).map(|_| AtomicUsize::new(0)).collect();
            let any_exceeded = AtomicBool::new(false);
            let tasks_ref = &tasks;
            let glob_ref = &glob;
            let next_ref = &next_task;
            let per_seg_ref = &per_seg_found;
            let exceeded_ref = &any_exceeded;
            let worker_results: Vec<tantivy::Result<(Vec<String>, bool)>> =
                std::thread::scope(|s| {
                    let mut handles = Vec::with_capacity(max_workers);
                    for _ in 0..max_workers {
                        handles.push(s.spawn(move || -> tantivy::Result<(Vec<String>, bool)> {
                            let mut combined = Vec::new();
                            let mut local_trunc = false;
                            loop {
                                if exceeded_ref.load(Ordering::Relaxed) {
                                    local_trunc = true;
                                    break;
                                }
                                let idx = next_ref.fetch_add(1, Ordering::Relaxed);
                                if idx >= tasks_ref.len() {
                                    break;
                                }
                                let (seg_idx, shard) = tasks_ref[idx];
                                let (v, t) = scan_segment_wildcard(
                                    &segs[seg_idx],
                                    text_field,
                                    glob_ref,
                                    cap,
                                    shard,
                                    Some(&per_seg_ref[seg_idx]),
                                    Some(exceeded_ref),
                                )?;
                                combined.extend(v);
                                local_trunc |= t;
                            }
                            Ok((combined, local_trunc))
                        }));
                    }
                    handles
                        .into_iter()
                        .map(|h| {
                            h.join().unwrap_or_else(|_| {
                                Err(tantivy::TantivyError::InvalidArgument(
                                    "wildcard worker panicked".to_string(),
                                ))
                            })
                        })
                        .collect()
                });
            for res in worker_results {
                let (local, t) = res?;
                truncated |= t;
                for term in local {
                    terms.insert(term);
                }
            }
        } else if let Some(&(seg_idx, shard)) = tasks.first() {
            let (local, t) =
                scan_segment_wildcard(&segs[seg_idx], text_field, &glob, cap, shard, None, None)?;
            truncated |= t;
            for term in local {
                terms.insert(term);
            }
        }
    } else {
        for seg in segs {
            let (local, t) = scan_segment_wildcard(seg, text_field, &glob, cap, None, None, None)?;
            truncated |= t;
            for term in local {
                terms.insert(term);
            }
            if terms.len() > cap {
                truncated = true;
                break;
            }
        }
    }

    let mut out: Vec<String> = terms.into_iter().collect();
    if out.len() > cap {
        out.truncate(cap);
        truncated = true;
    }
    Ok((out, truncated))
}

struct CompileCtx<'a> {
    searcher: &'a Searcher,
    text_field: Field,
    wild_cap: usize,
    truncated: bool,
}

impl<'a> CompileCtx<'a> {
    fn compile(&mut self, expr: &Expr) -> tantivy::Result<Box<dyn Query>> {
        match expr {
            Expr::Term(w) => Ok(Box::new(TermQuery::new(
                Term::from_field_text(self.text_field, w),
                IndexRecordOption::WithFreqs,
            ))),
            Expr::Phrase(words) => {
                if words.is_empty() {
                    return Ok(Box::new(EmptyQuery));
                }
                if words.len() == 1 {
                    return Ok(Box::new(TermQuery::new(
                        Term::from_field_text(self.text_field, &words[0]),
                        IndexRecordOption::WithFreqs,
                    )));
                }
                let terms: Vec<Term> = words
                    .iter()
                    .map(|w| Term::from_field_text(self.text_field, w))
                    .collect();
                Ok(Box::new(PhraseQuery::new(terms)))
            }
            Expr::Wildcard(pat) => {
                let (expanded, trunc) =
                    expand_wildcard(self.searcher, self.text_field, pat, self.wild_cap)?;
                if trunc {
                    self.truncated = true;
                }
                if expanded.is_empty() {
                    return Ok(Box::new(EmptyQuery));
                }
                if expanded.len() == 1 {
                    return Ok(Box::new(TermQuery::new(
                        Term::from_field_text(self.text_field, &expanded[0]),
                        IndexRecordOption::WithFreqs,
                    )));
                }
                let subs: Vec<Box<dyn Query>> = expanded
                    .into_iter()
                    .map(|t| -> Box<dyn Query> {
                        Box::new(TermQuery::new(
                            Term::from_field_text(self.text_field, &t),
                            IndexRecordOption::WithFreqs,
                        ))
                    })
                    .collect();
                Ok(Box::new(DisjunctionMaxQuery::with_tie_breaker(subs, 0.0)))
            }
            Expr::Not(inner) => {
                let sub = self.compile(inner)?;
                Ok(Box::new(BooleanQuery::new(vec![
                    (Occur::Must, Box::new(AllQuery)),
                    (Occur::MustNot, sub),
                ])))
            }
            Expr::And(children) => {
                let mut pos = Vec::new();
                let mut neg = Vec::new();
                for c in children {
                    match c {
                        Expr::Not(inner) => neg.push(inner.as_ref()),
                        other => pos.push(other),
                    }
                }
                if pos.is_empty() {
                    return Ok(Box::new(EmptyQuery));
                }
                let mut clauses: Vec<(Occur, Box<dyn Query>)> = Vec::new();
                for p in pos {
                    clauses.push((Occur::Must, self.compile(p)?));
                }
                for n in neg {
                    clauses.push((Occur::MustNot, self.compile(n)?));
                }
                Ok(Box::new(BooleanQuery::new(clauses)))
            }
            Expr::Or(children) => {
                let mut clauses: Vec<(Occur, Box<dyn Query>)> = Vec::new();
                for c in children {
                    clauses.push((Occur::Should, self.compile(c)?));
                }
                Ok(Box::new(BooleanQuery::new(clauses)))
            }
        }
    }
}

struct SegmentOrdFilter {
    bits: Vec<u64>,
    invert: bool,
    empty_match: bool,
    all_match: bool,
}

impl SegmentOrdFilter {
    fn build(
        file_col: Option<&tantivy::columnar::StrColumn>,
        filter: &FileFilter,
    ) -> tantivy::Result<Self> {
        let (set, invert) = match filter {
            FileFilter::Allow(s) => (s, false),
            FileFilter::Deny(s) => (s, true),
        };
        let Some(col) = file_col else {
            return Ok(Self {
                bits: Vec::new(),
                invert,
                empty_match: !invert,
                all_match: invert,
            });
        };
        let num_terms = col.num_terms();
        if num_terms == 0 {
            return Ok(Self {
                bits: Vec::new(),
                invert,
                empty_match: true,
                all_match: false,
            });
        }
        if set.is_empty() {
            return Ok(Self {
                bits: Vec::new(),
                invert,
                empty_match: !invert,
                all_match: invert,
            });
        }

        let words = num_terms.div_ceil(64);
        let mut bits = vec![0u64; words];
        let mut matched = 0usize;
        let dict = col.dictionary();

        if set.len().saturating_mul(8) < num_terms {
            for file in set {
                if let Some(ord) = dict.term_ord(file.as_bytes())? {
                    let idx = ord as usize;
                    if idx < num_terms {
                        let w = &mut bits[idx >> 6];
                        let mask = 1u64 << (idx & 63);
                        if (*w & mask) == 0 {
                            *w |= mask;
                            matched += 1;
                        }
                    }
                }
            }
        } else {
            let mut stream = dict.stream()?;
            let mut ord = 0usize;
            while stream.advance() {
                if let Ok(s) = std::str::from_utf8(stream.key()) {
                    if set.contains(s) {
                        bits[ord >> 6] |= 1u64 << (ord & 63);
                        matched += 1;
                    }
                }
                ord += 1;
            }
        }

        let empty_match = (!invert && matched == 0) || (invert && matched == num_terms);
        let all_match = (invert && matched == 0) || (!invert && matched == num_terms);
        Ok(Self {
            bits: if empty_match || all_match {
                Vec::new()
            } else {
                bits
            },
            invert,
            empty_match,
            all_match,
        })
    }

    #[inline(always)]
    fn allows(&self, ord: u64) -> bool {
        if self.all_match {
            return true;
        }
        let idx = ord as usize;
        let hit = ((self.bits[idx >> 6] >> (idx & 63)) & 1) != 0;
        hit ^ self.invert
    }
}

#[derive(Clone, Copy)]
struct TopEntry {
    score: Score,
    addr: DocAddress,
}

impl PartialEq for TopEntry {
    fn eq(&self, other: &Self) -> bool {
        self.score.to_bits() == other.score.to_bits() && self.addr == other.addr
    }
}

impl Eq for TopEntry {}

impl Ord for TopEntry {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        score_cmp(self.score, other.score).then_with(|| other.addr.cmp(&self.addr))
    }
}

impl PartialOrd for TopEntry {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

struct FilteredTopDocsCollector<'a> {
    limit: usize,
    file_filter: &'a FileFilter,
}

struct FilteredTopDocsSegmentCollector {
    seg_ord: SegmentOrdinal,
    file_col: Option<tantivy::columnar::StrColumn>,
    ord_filter: SegmentOrdFilter,
    limit: usize,
    heap: BinaryHeap<Reverse<TopEntry>>,
}

impl SegmentCollector for FilteredTopDocsSegmentCollector {
    type Fruit = Vec<TopEntry>;

    fn collect(&mut self, doc: DocId, score: Score) {
        if self.ord_filter.empty_match || self.limit == 0 {
            return;
        }
        if !self.ord_filter.all_match {
            let Some(ref col) = self.file_col else {
                return;
            };
            let Some(ord) = col.term_ords(doc).next() else {
                return;
            };
            if !self.ord_filter.allows(ord) {
                return;
            }
        }
        let entry = TopEntry {
            score,
            addr: DocAddress::new(self.seg_ord, doc),
        };
        if self.heap.len() < self.limit {
            self.heap.push(Reverse(entry));
        } else if let Some(worst) = self.heap.peek() {
            if entry > worst.0 {
                self.heap.pop();
                self.heap.push(Reverse(entry));
            }
        }
    }

    fn harvest(self) -> Self::Fruit {
        self.heap.into_iter().map(|r| r.0).collect()
    }
}

impl<'a> Collector for FilteredTopDocsCollector<'a> {
    type Fruit = Vec<(Score, DocAddress)>;
    type Child = FilteredTopDocsSegmentCollector;

    fn for_segment(
        &self,
        segment_local_id: SegmentOrdinal,
        segment: &SegmentReader,
    ) -> tantivy::Result<Self::Child> {
        let file_col = segment.fast_fields().str("file")?;
        let ord_filter = SegmentOrdFilter::build(file_col.as_ref(), self.file_filter)?;
        let cap = if ord_filter.empty_match {
            0
        } else {
            self.limit.min(1024)
        };
        Ok(FilteredTopDocsSegmentCollector {
            seg_ord: segment_local_id,
            file_col,
            ord_filter,
            limit: self.limit,
            heap: BinaryHeap::with_capacity(cap),
        })
    }

    fn requires_scoring(&self) -> bool {
        true
    }

    fn merge_fruits(&self, segment_fruits: Vec<Vec<TopEntry>>) -> tantivy::Result<Self::Fruit> {
        let mut all: Vec<TopEntry> = segment_fruits.into_iter().flatten().collect();
        all.sort_unstable_by(|a, b| b.cmp(a));
        all.truncate(self.limit);
        Ok(all.into_iter().map(|e| (e.score, e.addr)).collect())
    }
}

struct GroupTopCollector<'a> {
    field: &'static str,
    limit: usize,
    file_filter: Option<&'a FileFilter>,
}

struct GroupTopSegmentCollector {
    seg_ord: SegmentOrdinal,
    group_col: Option<tantivy::columnar::StrColumn>,
    file_col: Option<tantivy::columnar::StrColumn>,
    same_col: bool,
    ord_filter: Option<SegmentOrdFilter>,
    skip_segment: bool,
    best_by_ord: Vec<(Score, DocId)>,
    touched: Vec<u32>,
    limit: usize,
}

fn score_cmp(a: Score, b: Score) -> std::cmp::Ordering {
    a.total_cmp(&b)
}

impl SegmentCollector for GroupTopSegmentCollector {
    type Fruit = Vec<(String, Score, DocAddress)>;

    fn collect(&mut self, doc: DocId, score: Score) {
        if self.skip_segment {
            return;
        }
        let Some(ref group_col) = self.group_col else {
            return;
        };
        let group_ord = if let Some(ref f_filter) = self.ord_filter {
            if self.same_col {
                let Some(ord) = group_col.term_ords(doc).next() else {
                    return;
                };
                if !f_filter.allows(ord) {
                    return;
                }
                ord as usize
            } else {
                let Some(ref file_col) = self.file_col else {
                    return;
                };
                let Some(f_ord) = file_col.term_ords(doc).next() else {
                    return;
                };
                if !f_filter.allows(f_ord) {
                    return;
                }
                let Some(g_ord) = group_col.term_ords(doc).next() else {
                    return;
                };
                g_ord as usize
            }
        } else {
            let Some(ord) = group_col.term_ords(doc).next() else {
                return;
            };
            ord as usize
        };
        let entry = &mut self.best_by_ord[group_ord];
        if entry.1 == u32::MAX {
            self.touched.push(group_ord as u32);
            *entry = (score, doc);
        } else if score > entry.0 || (score == entry.0 && doc < entry.1) {
            *entry = (score, doc);
        }
    }

    fn harvest(self) -> Self::Fruit {
        let Some(col) = self.group_col else {
            return Vec::new();
        };
        if self.touched.is_empty() || self.limit == 0 {
            return Vec::new();
        }
        let mut items: Vec<(u64, Score, DocId)> = Vec::with_capacity(self.touched.len());
        for ord in self.touched {
            let (s, d) = self.best_by_ord[ord as usize];
            items.push((u64::from(ord), s, d));
        }
        items.sort_unstable_by(|a, b| score_cmp(b.1, a.1).then_with(|| a.2.cmp(&b.2)));
        if items.len() > self.limit {
            let cutoff = items[self.limit - 1].1;
            let mut keep = self.limit;
            while keep < items.len() && items[keep].1 == cutoff {
                keep += 1;
            }
            items.truncate(keep);
        }
        let mut out = Vec::with_capacity(items.len());
        let mut buf = String::new();
        for (ord, score, doc) in items {
            buf.clear();
            if col.ord_to_str(ord, &mut buf).is_ok() {
                out.push((buf.clone(), score, DocAddress::new(self.seg_ord, doc)));
            }
        }
        out
    }
}

impl<'a> Collector for GroupTopCollector<'a> {
    type Fruit = Vec<(String, DocAddress)>;
    type Child = GroupTopSegmentCollector;

    fn for_segment(
        &self,
        segment_local_id: SegmentOrdinal,
        segment: &SegmentReader,
    ) -> tantivy::Result<Self::Child> {
        let group_col = segment.fast_fields().str(self.field)?;
        let same_col = self.field == "file";
        let (file_col, ord_filter) = if let Some(ff) = self.file_filter {
            if same_col {
                let filt = SegmentOrdFilter::build(group_col.as_ref(), ff)?;
                (None, Some(filt))
            } else {
                let fc = segment.fast_fields().str("file")?;
                let filt = SegmentOrdFilter::build(fc.as_ref(), ff)?;
                (fc, Some(filt))
            }
        } else {
            (None, None)
        };
        let num_terms = group_col.as_ref().map_or(0, |c| c.num_terms());
        let skip_segment = num_terms == 0
            || self.limit == 0
            || ord_filter.as_ref().is_some_and(|f| f.empty_match);
        let ord_filter = ord_filter.filter(|f| !f.all_match);
        let best_by_ord = if skip_segment {
            Vec::new()
        } else {
            vec![(f32::NEG_INFINITY, u32::MAX); num_terms]
        };
        Ok(GroupTopSegmentCollector {
            seg_ord: segment_local_id,
            group_col,
            file_col,
            same_col,
            ord_filter,
            skip_segment,
            best_by_ord,
            touched: Vec::new(),
            limit: self.limit,
        })
    }

    fn requires_scoring(&self) -> bool {
        true
    }

    fn merge_fruits(
        &self,
        segment_fruits: Vec<Vec<(String, Score, DocAddress)>>,
    ) -> tantivy::Result<Self::Fruit> {
        let mut best: HashMap<String, (Score, DocAddress)> = HashMap::new();
        for fruit in segment_fruits {
            for (key, score, addr) in fruit {
                match best.get_mut(&key) {
                    Some(cur) => {
                        if score > cur.0 || (score == cur.0 && addr < cur.1) {
                            *cur = (score, addr);
                        }
                    }
                    None => {
                        best.insert(key, (score, addr));
                    }
                }
            }
        }
        let mut ranked: Vec<(String, Score, DocAddress)> = best
            .into_iter()
            .map(|(k, (s, a))| (k, s, a))
            .collect();
        ranked.sort_unstable_by(|a, b| score_cmp(b.1, a.1).then_with(|| a.0.cmp(&b.0)));
        ranked.truncate(self.limit);
        Ok(ranked.into_iter().map(|(key, _, addr)| (key, addr)).collect())
    }
}

struct GroupCountCollector {
    field: &'static str,
}

struct GroupCountSegmentCollector {
    col: Option<tantivy::columnar::StrColumn>,
    counts: HashMap<u64, u64>,
}

impl SegmentCollector for GroupCountSegmentCollector {
    type Fruit = Vec<(String, u64)>;

    fn collect(&mut self, doc: DocId, _score: Score) {
        let Some(ref col) = self.col else {
            return;
        };
        if let Some(ord) = col.term_ords(doc).next() {
            *self.counts.entry(ord).or_insert(0) += 1;
        }
    }

    fn harvest(self) -> Self::Fruit {
        let Some(col) = self.col else {
            return Vec::new();
        };
        let mut out = Vec::with_capacity(self.counts.len());
        let mut buf = String::new();
        for (ord, cnt) in self.counts {
            buf.clear();
            if col.ord_to_str(ord, &mut buf).is_ok() {
                out.push((buf.clone(), cnt));
            }
        }
        out
    }
}

impl Collector for GroupCountCollector {
    type Fruit = BTreeMap<String, u64>;
    type Child = GroupCountSegmentCollector;

    fn for_segment(
        &self,
        _segment_local_id: SegmentOrdinal,
        segment: &SegmentReader,
    ) -> tantivy::Result<Self::Child> {
        let col = segment.fast_fields().str(self.field)?;
        Ok(GroupCountSegmentCollector {
            col,
            counts: HashMap::new(),
        })
    }

    fn requires_scoring(&self) -> bool {
        false
    }

    fn merge_fruits(
        &self,
        segment_fruits: Vec<Vec<(String, u64)>>,
    ) -> tantivy::Result<Self::Fruit> {
        let mut totals: BTreeMap<String, u64> = BTreeMap::new();
        for fruit in segment_fruits {
            for (k, c) in fruit {
                *totals.entry(k).or_insert(0) += c;
            }
        }
        Ok(totals)
    }
}

#[derive(Serialize)]
struct HitRow<'a> {
    session: &'a str,
    id: &'a str,
    preview: &'a str,
}

#[derive(Serialize)]
struct CountOutput {
    counts: BTreeMap<String, u64>,
}

struct ProxRequest<'a> {
    compiled: &'a dyn Query,
    text_field: Field,
    words: &'a [String],
    limit: usize,
    group_by: &'a str,
    cfg: ProxConfig,
    file_filter: Option<&'a FileFilter>,
}

fn rerank_proximity(
    searcher: &Searcher,
    req: ProxRequest<'_>,
) -> tantivy::Result<Vec<DocAddress>> {
    let ProxRequest {
        compiled,
        text_field,
        words,
        limit,
        group_by,
        cfg,
        file_filter,
    } = req;
    if limit == 0 || cfg.topn == 0 {
        return Ok(Vec::new());
    }
    let top = if let Some(ff) = file_filter {
        searcher.search(
            compiled,
            &FilteredTopDocsCollector {
                limit: cfg.topn,
                file_filter: ff,
            },
        )?
    } else {
        searcher.search(compiled, &TopDocs::with_limit(cfg.topn).order_by_score())?
    };
    if top.is_empty() {
        return Ok(Vec::new());
    }

    let segs = searcher.segment_readers();
    let n_segs = segs.len();
    let n_words = words.len();
    let terms: Vec<Term> = words
        .iter()
        .map(|w| Term::from_field_text(text_field, w))
        .collect();

    // Determine which segments actually appear in `top` so `cfg.first` mode skips
    // opening inverted indexes and term infos for untouched segments.
    let mut seg_needed = vec![false; n_segs];
    for &(_score, addr) in &top {
        seg_needed[addr.segment_ord as usize] = true;
    }

    let mut invs: Vec<Option<std::sync::Arc<tantivy::InvertedIndexReader>>> =
        Vec::with_capacity(n_segs);
    let mut term_infos: Vec<Vec<Option<tantivy::postings::TermInfo>>> = Vec::with_capacity(n_segs);
    let mut dfs = vec![0u64; n_words];
    for (seg_ord, seg) in segs.iter().enumerate() {
        if cfg.first && !seg_needed[seg_ord] {
            invs.push(None);
            term_infos.push(Vec::new());
            continue;
        }
        let inv = seg.inverted_index(text_field)?;
        let mut tis = Vec::with_capacity(n_words);
        for (ti_idx, term) in terms.iter().enumerate() {
            let ti = inv.get_term_info(term)?;
            if let Some(ref info) = ti {
                dfs[ti_idx] += u64::from(info.doc_freq);
            }
            tis.push(ti);
        }
        invs.push(Some(inv));
        term_infos.push(tis);
    }

    let group_field: Option<&'static str> = match group_by {
        "file" => Some("file"),
        "session" => Some("session"),
        _ => None,
    };
    let mut seg_cols: Vec<Option<tantivy::columnar::StrColumn>> = Vec::with_capacity(n_segs);
    if let Some(gf) = group_field {
        for (seg_ord, seg) in segs.iter().enumerate() {
            if seg_needed[seg_ord] {
                seg_cols.push(seg.fast_fields().str(gf)?);
            } else {
                seg_cols.push(None);
            }
        }
    }

    let unit: f64 = if cfg.first {
        0.0
    } else {
        let total = searcher.num_docs() as f64;
        dfs.iter()
            .map(|&d| {
                let df = d as f64;
                (1.0 + (total - df + 0.5) / (df + 0.5)).ln()
            })
            .sum()
    };

    let mut ev_raw = vec![0.0f64; top.len()];
    let mut ev_milli = vec![0i64; top.len()];
    let mut pos_bufs: Vec<Vec<u32>> = vec![Vec::new(); n_words];
    let mut by_seg: Vec<Vec<(DocId, usize)>> = vec![Vec::new(); n_segs];

    let stoppable = cfg.first;
    let mut early_seen: HashSet<String> = HashSet::new();
    let mut early_winners: Vec<DocAddress> = Vec::with_capacity(limit.min(top.len()));
    let mut key_buf = String::new();

    // Cache open SegmentPostings per (seg_ord, term) across batches and only reopen
    // when a subsequent batch asks for an earlier doc_id than the cursor. When
    // `!stoppable`, evaluate all `top` docs in a single pass per segment (1 open per
    // segment/term instead of up to ~41 batch reopens).
    let mut cached_postings: Vec<Vec<Option<tantivy::postings::SegmentPostings>>> = (0..n_segs)
        .map(|_| (0..n_words).map(|_| None).collect())
        .collect();

    let mut pos = 0usize;
    let mut step = if stoppable { cfg.batch0 } else { top.len() };
    let mut batches = 0usize;
    let mut evaluated = 0usize;
    let mut stopped = false;

    while pos < top.len() {
        let stop = (pos + step).min(top.len());
        batches += 1;
        for v in &mut by_seg {
            v.clear();
        }
        for (k, &(_score, addr)) in top.iter().enumerate().take(stop).skip(pos) {
            by_seg[addr.segment_ord as usize].push((addr.doc_id, k));
        }

        for (seg_ord, docs) in by_seg.iter_mut().enumerate() {
            if docs.is_empty() {
                continue;
            }
            docs.sort_unstable_by_key(|&(doc_id, _)| doc_id);
            let min_doc = docs[0].0;
            let Some(ref inv) = invs[seg_ord] else {
                continue;
            };
            let seg_postings = &mut cached_postings[seg_ord];
            for (t, ti_opt) in term_infos[seg_ord].iter().enumerate() {
                let need_reopen = match seg_postings[t].as_ref() {
                    Some(p) => p.doc() > min_doc,
                    None => true,
                };
                if need_reopen {
                    seg_postings[t] = match ti_opt {
                        Some(ti) => Some(inv.read_postings_from_terminfo(
                            ti,
                            IndexRecordOption::WithFreqsAndPositions,
                        )?),
                        None => None,
                    };
                }
            }
            for &(doc_id, k) in docs.iter() {
                for (t, p_opt) in seg_postings.iter_mut().enumerate() {
                    pos_bufs[t].clear();
                    if let Some(ref mut p) = p_opt {
                        let cur = p.doc();
                        if cur == doc_id || (cur < doc_id && p.seek(doc_id) == doc_id) {
                            p.positions(&mut pos_bufs[t]);
                        }
                    }
                }
                let e = compute_evidence(&pos_bufs, cfg.win, cfg.decay, cfg.wp, cfg.wc);
                ev_raw[k] = e;
                ev_milli[k] = (e * 1000.0).round() as i64;
                evaluated += 1;
            }
        }

        if stoppable {
            for (k, &(_score, addr)) in top.iter().enumerate().take(stop).skip(pos) {
                if ev_milli[k] == 1000 {
                    if group_field.is_some() {
                        if let Some(ref col) = seg_cols[addr.segment_ord as usize] {
                            if let Some(ord) = col.term_ords(addr.doc_id).next() {
                                key_buf.clear();
                                if col.ord_to_str(ord, &mut key_buf).is_ok()
                                    && !early_seen.contains(&key_buf)
                                {
                                    early_seen.insert(key_buf.clone());
                                    early_winners.push(addr);
                                }
                            }
                        }
                    } else {
                        early_winners.push(addr);
                    }
                    if early_winners.len() >= limit {
                        stopped = true;
                        break;
                    }
                }
            }
            if stopped {
                break;
            }
        }

        pos = stop;
        step = (step * 2).min(cfg.batch_max);
    }

    if cfg.stats {
        eprintln!(
            "{}",
            serde_json::json!({
                "topn": top.len(),
                "evaluated": evaluated,
                "batches": batches,
                "stopped": stopped,
            })
        );
    }

    if stopped {
        return Ok(early_winners);
    }

    let mut order: Vec<usize> = (0..top.len()).collect();
    if cfg.first {
        order.sort_unstable_by(|&a, &b| {
            ev_milli[b]
                .cmp(&ev_milli[a])
                .then_with(|| score_cmp(top[b].0, top[a].0))
                .then_with(|| top[a].1.cmp(&top[b].1))
        });
    } else {
        order.sort_unstable_by(|&a, &b| {
            let sa = f64::from(top[a].0) + cfg.bonus * unit * ev_raw[a];
            let sb = f64::from(top[b].0) + cfg.bonus * unit * ev_raw[b];
            sb.total_cmp(&sa).then_with(|| top[a].1.cmp(&top[b].1))
        });
    }

    let mut seen_groups: HashSet<String> = HashSet::new();
    let mut winners: Vec<DocAddress> = Vec::with_capacity(limit.min(top.len()));
    for k in order {
        let addr = top[k].1;
        if group_field.is_some() {
            if let Some(ref col) = seg_cols[addr.segment_ord as usize] {
                if let Some(ord) = col.term_ords(addr.doc_id).next() {
                    key_buf.clear();
                    if col.ord_to_str(ord, &mut key_buf).is_ok() && !seen_groups.contains(&key_buf) {
                        seen_groups.insert(key_buf.clone());
                        winners.push(addr);
                    }
                }
            }
        } else {
            winners.push(addr);
        }
        if winners.len() >= limit {
            break;
        }
    }

    if winners.len() < limit && top.len() == cfg.topn {
        if let Some(gf) = group_field {
            let rest = searcher.search(
                compiled,
                &GroupTopCollector {
                    field: gf,
                    limit,
                    file_filter,
                },
            )?;
            // The collector can find groups in segments outside `top`, where we
            // never opened `seg_cols`. Use the key it already resolved.
            for (key, addr) in rest {
                if seen_groups.insert(key) {
                    winners.push(addr);
                    if winners.len() >= limit {
                        break;
                    }
                }
            }
        } else if limit > cfg.topn {
            let mut seen_addrs: HashSet<DocAddress> = winners.iter().copied().collect();
            let rest = if let Some(ff) = file_filter {
                searcher.search(
                    compiled,
                    &FilteredTopDocsCollector {
                        limit,
                        file_filter: ff,
                    },
                )?
            } else {
                searcher.search(compiled, &TopDocs::with_limit(limit).order_by_score())?
            };
            for (_s, addr) in rest {
                if seen_addrs.insert(addr) {
                    winners.push(addr);
                    if winners.len() >= limit {
                        break;
                    }
                }
            }
        }
    }

    Ok(winners)
}

fn emit_hits(
    searcher: &Searcher,
    fields: Fields,
    addrs: impl IntoIterator<Item = DocAddress>,
    dedup_ids: bool,
    out: &mut impl Write,
) -> tantivy::Result<()> {
    let mut seen_ids = HashSet::new();
    for addr in addrs {
        let doc: TantivyDocument = searcher.doc(addr)?;
        let id = doc
            .get_first(fields.id)
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if dedup_ids && !seen_ids.insert(id.to_string()) {
            continue;
        }
        let session = doc
            .get_first(fields.session)
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let preview = doc
            .get_first(fields.preview)
            .and_then(|v| v.as_str())
            .unwrap_or("");
        serde_json::to_writer(&mut *out, &HitRow { session, id, preview })
            .map_err(|e| tantivy::TantivyError::InvalidArgument(e.to_string()))?;
        out.write_all(b"\n")?;
    }
    Ok(())
}

/// Drop-in compatibility CLI handler matching `session-index-tantivy query`.
pub fn cmd_query(index_dir: &Path, limit: usize, q: &str, group_by: &str) -> tantivy::Result<()> {
    let Some((index, fields)) = open_existing_index(index_dir)? else {
        if group_by == "count" {
            println!(
                "{}",
                serde_json::to_string(&CountOutput {
                    counts: BTreeMap::new()
                })
                .unwrap()
            );
        }
        return Ok(());
    };

    let (toks, _syntax) = lex_query(q, upper_ops_only());
    let (tree, _info) = parse_query(&toks);
    let Some(expr) = tree else {
        if group_by == "count" {
            println!(
                "{}",
                serde_json::to_string(&CountOutput {
                    counts: BTreeMap::new()
                })
                .unwrap()
            );
        }
        return Ok(());
    };

    let reader = index
        .reader_builder()
        .reload_policy(ReloadPolicy::Manual)
        .try_into()?;
    let searcher = reader.searcher();

    let cap = wild_max();
    let mut ctx = CompileCtx {
        searcher: &searcher,
        text_field: fields.text,
        wild_cap: cap,
        truncated: false,
    };
    let compiled = ctx.compile(&expr)?;
    if ctx.truncated {
        eprintln!(
            "wildcard_truncated: a wildcard matched more than {cap} terms; the first {cap} in sorted order were used"
        );
    }

    let prox_cfg = ProxConfig::from_env();
    let prox_words = if prox_cfg.enabled && group_by != "count" {
        plain_shape_words(&expr)
    } else {
        None
    };

    let stdout = io::stdout();
    let mut out = BufWriter::new(stdout.lock());

    match group_by {
        "count" => {
            let counts = searcher.search(&compiled, &GroupCountCollector { field: "prefix" })?;
            serde_json::to_writer(&mut out, &CountOutput { counts })
                .map_err(|e| tantivy::TantivyError::InvalidArgument(e.to_string()))?;
            out.write_all(b"\n")?;
        }
        "doc" => {
            if limit == 0 {
                return Ok(());
            }
            if let Some(ref words) = prox_words {
                let winners = rerank_proximity(
                    &searcher,
                    ProxRequest {
                        compiled: compiled.as_ref(),
                        text_field: fields.text,
                        words,
                        limit,
                        group_by: "doc",
                        cfg: prox_cfg,
                        file_filter: None,
                    },
                )?;
                emit_hits(&searcher, fields, winners, true, &mut out)?;
            } else {
                let top =
                    searcher.search(&compiled, &TopDocs::with_limit(limit).order_by_score())?;
                emit_hits(
                    &searcher,
                    fields,
                    top.into_iter().map(|(_, addr)| addr),
                    true,
                    &mut out,
                )?;
            }
        }
        "file" | "session" => {
            if limit == 0 {
                return Ok(());
            }
            if let Some(ref words) = prox_words {
                let winners = rerank_proximity(
                    &searcher,
                    ProxRequest {
                        compiled: compiled.as_ref(),
                        text_field: fields.text,
                        words,
                        limit,
                        group_by,
                        cfg: prox_cfg,
                        file_filter: None,
                    },
                )?;
                emit_hits(&searcher, fields, winners, false, &mut out)?;
            } else {
                let field_name = if group_by == "file" { "file" } else { "session" };
                let winners = searcher.search(
                    &compiled,
                    &GroupTopCollector {
                        field: field_name,
                        limit,
                        file_filter: None,
                    },
                )?;
                emit_hits(
                    &searcher,
                    fields,
                    winners.into_iter().map(|(_, addr)| addr),
                    false,
                    &mut out,
                )?;
            }
        }
        other => {
            eprintln!("unknown --group-by value: {other}");
            process::exit(2);
        }
    }
    out.flush()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::UNIX_EPOCH;

    fn tmp_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let p = env::temp_dir().join(format!("hov-search-idx-{tag}-{}-{nanos}", process::id()));
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn tokenizer_splits_alnum_and_keeps_long_hashes() {
        let mut tok = AlnumLowerTokenizer;
        let sha = "a".repeat(64);
        let input = format!("foo_bar-baz {sha} HelloWorld123!");
        let mut s = tok.token_stream(&input);
        let mut got = Vec::new();
        while s.advance() {
            got.push(s.token().text.clone());
        }
        assert_eq!(got, vec!["foo", "bar", "baz", sha.as_str(), "helloworld123"]);
    }

    #[test]
    fn compute_evidence_matches_fmt3_math() {
        assert!((compute_evidence(&[vec![5], vec![6]], 32, 0.15, 1.0, 1.0) - 1.0).abs() < 1e-12);
        assert_eq!(compute_evidence(&[vec![6], vec![5]], 32, 0.15, 1.0, 1.0), 0.0);
        let e_gap = compute_evidence(&[vec![5], vec![8]], 32, 0.15, 1.0, 1.0);
        assert!((e_gap - 1.0 / 1.3).abs() < 1e-12);
        assert_eq!(compute_evidence(&[vec![0], vec![33]], 32, 0.15, 1.0, 1.0), 0.0);
        let e3 = compute_evidence(&[vec![10], vec![11], vec![12]], 32, 0.15, 1.0, 1.0);
        assert!((e3 - 1.0).abs() < 1e-12);
        let e3p = compute_evidence(&[vec![10], vec![11], vec![2]], 32, 0.15, 1.0, 1.0);
        assert!((e3p - 1.0 / 3.0).abs() < 1e-12);
    }

    #[test]
    fn index_handle_ingest_search_proximity_and_reload() {
        let dir = tmp_dir("handle");
        let idx_dir = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let gap50 = "noise ".repeat(50);
        let f_noisy = "codex/noisy.jsonl";
        let f_exact = "codex/exact.jsonl";
        let lines = [
            serde_json::json!({
                "id": format!("{f_noisy}:1:0"),
                "session": "s-noisy",
                "file": f_noisy,
                "text": format!("adapter adapter adapter {gap50} voice voice voice {gap50} lora lora lora")
            }),
            serde_json::json!({
                "id": format!("{f_exact}:1:0"),
                "session": "s-exact",
                "file": f_exact,
                "text": format!("{gap50} lora voice adapter {gap50}")
            }),
        ];
        fs::write(
            &docs,
            lines.iter().map(|v| v.to_string()).collect::<Vec<_>>().join("\n") + "\n",
        )
        .unwrap();

        cmd_ingest(&docs, &idx_dir).unwrap();
        let handle = IndexHandle::open(&idx_dir).unwrap().unwrap();
        assert_eq!(handle.summary().num_docs, 2);

        let (hits, trunc) = handle.search_raw("lora voice adapter", 10, "file").unwrap();
        assert!(!trunc);
        assert_eq!(hits.len(), 2);
        assert_eq!(hits[0].file, f_exact);
        assert_eq!(hits[1].file, f_noisy);

        let counts = handle.count_by_prefix("lora").unwrap();
        assert_eq!(counts.get(f_exact), Some(&1));
        assert_eq!(counts.get(f_noisy), Some(&1));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn proximity_backfills_groups_from_segments_outside_the_top_window() {
        let dir = tmp_dir("prox-tail");
        let idx = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let ingest = |rows: &[(&str, &str, usize)]| {
            let mut input = String::new();
            for (i, (file, session, padding)) in rows.iter().enumerate() {
                let row = serde_json::json!({
                    "id": format!("{file}:{}:0", i + 1), "session": session,
                    "text": format!("anchor signal{}", " noise".repeat(*padding)),
                });
                input.push_str(&format!("{row}\n"));
            }
            fs::write(&docs, input).unwrap();
            cmd_ingest(&docs, &idx).unwrap();
        };
        // One group fills the entire initial window. A second commit supplies the tail.
        ingest(&[("lead", "s1", 0); 3]);
        ingest(&[("alias", "s1", 4), ("next", "s2", 16), ("last", "s3", 64)]);

        let handle = IndexHandle::open(&idx).unwrap().unwrap();
        let searcher = handle.reader.searcher();
        assert!(searcher.segment_readers().len() > 1);
        let words = ["anchor".to_string(), "signal".to_string()];
        let query = CompileCtx {
            searcher: &searcher,
            text_field: handle.fields.text,
            wild_cap: wild_max(),
            truncated: false,
        }
        .compile(&Expr::And(words.iter().cloned().map(Expr::Term).collect()))
        .unwrap();
        let files = |group_by, file_filter| {
            let addrs = rerank_proximity(
                &searcher,
                ProxRequest {
                    compiled: query.as_ref(),
                    text_field: handle.fields.text,
                    words: &words,
                    limit: 3,
                    group_by,
                    cfg: ProxConfig { topn: 3, ..ProxConfig::from_env() },
                    file_filter,
                },
            )
            .unwrap();
            materialize_hits(&searcher, handle.fields, addrs, false)
                .unwrap()
                .into_iter()
                .map(|hit| hit.file)
                .collect::<Vec<_>>()
        };
        assert_eq!(files("session", None), ["lead", "next", "last"]);
        assert_eq!(files("file", None), ["lead", "alias", "next"]);
        let deny = FileFilter::Deny(["next".to_string()].into_iter().collect());
        assert_eq!(files("session", Some(&deny)), ["lead", "last"]);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn filtered_search_and_wildcards_preserve_exact_parity() {
        let dir = tmp_dir("filtered-wild");
        let idx_dir = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let lines = [
            serde_json::json!({
                "id": "codex/s1.jsonl:1:0",
                "session": "s1",
                "file": "codex/s1.jsonl",
                "text": "alpha beta tantivyguard search engine"
            }),
            serde_json::json!({
                "id": "codex/s1.jsonl:2:0",
                "session": "s1",
                "file": "codex/s1.jsonl",
                "text": "alpha noise noise beta"
            }),
            serde_json::json!({
                "id": "omp/s2.jsonl:1:0",
                "session": "s2",
                "file": "omp/s2.jsonl",
                "text": "alpha beta mytantivyhelper"
            }),
            serde_json::json!({
                "id": "grok/s3.jsonl:1:0",
                "session": "s3",
                "file": "grok/s3.jsonl",
                "text": "alpha gamma superguard"
            }),
        ];
        fs::write(
            &docs,
            lines.iter().map(|v| v.to_string()).collect::<Vec<_>>().join("\n") + "\n",
        )
        .unwrap();

        cmd_ingest(&docs, &idx_dir).unwrap();
        let handle = IndexHandle::open(&idx_dir).unwrap().unwrap();

        // Selective allow filter (TermSetQuery path) across file/session/doc + proximity
        let allow_omp = FileFilter::Allow(["omp/s2.jsonl".to_string()].into_iter().collect());
        for gb in ["file", "session", "doc"] {
            let (hits, _) = handle
                .search_raw_filtered("alpha", 10, gb, Some(&allow_omp), TimeWindow::default())
                .unwrap();
            assert_eq!(hits.len(), 1, "group_by={gb}");
            assert_eq!(hits[0].file, "omp/s2.jsonl");

            let (phits, _) = handle
                .search_raw_filtered("alpha beta", 10, gb, Some(&allow_omp), TimeWindow::default())
                .unwrap();
            assert_eq!(phits.len(), 1, "prox group_by={gb}");
            assert_eq!(phits[0].file, "omp/s2.jsonl");
        }

        // Empty allow set short-circuits cleanly
        let empty = FileFilter::Allow(HashSet::new());
        let (ehits, _) = handle
            .search_raw_filtered("alpha", 10, "file", Some(&empty), TimeWindow::default())
            .unwrap();
        assert!(ehits.is_empty());

        // Deny filter (SegmentOrdFilter bitset path) across file/session/doc + proximity
        let deny_codex = FileFilter::Deny(["codex/s1.jsonl".to_string()].into_iter().collect());
        let (dhits, _) = handle
            .search_raw_filtered("alpha", 10, "file", Some(&deny_codex), TimeWindow::default())
            .unwrap();
        let dfiles: HashSet<&str> = dhits.iter().map(|h| h.file.as_str()).collect();
        assert_eq!(dfiles, ["omp/s2.jsonl", "grok/s3.jsonl"].into_iter().collect());

        let (doc_dhits, _) = handle
            .search_raw_filtered("alpha", 10, "doc", Some(&deny_codex), TimeWindow::default())
            .unwrap();
        assert_eq!(doc_dhits.len(), 2);
        assert!(doc_dhits.iter().all(|h| h.file != "codex/s1.jsonl"));

        let (prox_dhits, _) = handle
            .search_raw_filtered("alpha beta", 10, "session", Some(&deny_codex), TimeWindow::default())
            .unwrap();
        assert_eq!(prox_dhits.len(), 1);
        assert_eq!(prox_dhits[0].file, "omp/s2.jsonl");

        // Wildcard patterns: prefix, prefix+suffix, suffix, substring
        let (w_pref, _) = handle.search_raw("tant*", 10, "file").unwrap();
        assert_eq!(w_pref.len(), 1);
        assert_eq!(w_pref[0].file, "codex/s1.jsonl");

        let (w_mid, _) = handle.search_raw("tant*guard", 10, "file").unwrap();
        assert_eq!(w_mid.len(), 1);
        assert_eq!(w_mid[0].file, "codex/s1.jsonl");

        let (w_suf, _) = handle.search_raw("*guard", 10, "file").unwrap();
        let suf_files: HashSet<&str> = w_suf.iter().map(|h| h.file.as_str()).collect();
        assert_eq!(suf_files, ["codex/s1.jsonl", "grok/s3.jsonl"].into_iter().collect());

        let (w_sub, _) = handle.search_raw("*tantivy*", 10, "file").unwrap();
        let sub_files: HashSet<&str> = w_sub.iter().map(|h| h.file.as_str()).collect();
        assert_eq!(sub_files, ["codex/s1.jsonl", "omp/s2.jsonl"].into_iter().collect());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_time_window_keeps_only_the_messages_inside_it() {
        const DAY: i64 = 86_400;
        let dir = tmp_dir("window");
        let idx_dir = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let row = |file: &str, line: usize, ts: i64, text: &str| {
            serde_json::json!({
                "id": format!("claude/{file}.jsonl:{line}:0"),
                "session": file,
                "file": format!("claude/{file}.jsonl"),
                "ts": ts,
                "text": text
            })
            .to_string()
        };
        let rows = [
            // One long session: its old message is by far the better match for both queries.
            row("long", 1, DAY, "alpha beta alpha beta alpha beta"),
            row("long", 9, 10 * DAY, "alpha then a good many other words before the beta"),
            row("old", 1, 2 * DAY, "alpha beta"),
            row("undated", 1, 0, "alpha beta"),
        ];
        fs::write(&docs, rows.join("\n") + "\n").unwrap();
        cmd_ingest(&docs, &idx_dir).unwrap();
        let handle = IndexHandle::open(&idx_dir).unwrap().unwrap();
        let ids = |query: &str, group: &str, since: Option<i64>, until: Option<i64>| {
            let (hits, _) = handle
                .search_raw_filtered(query, 10, group, None, TimeWindow { since, until })
                .unwrap();
            let mut out: Vec<(String, usize, i64)> = hits
                .into_iter()
                .map(|h| (h.file.replace("claude/", "").replace(".jsonl", ""), h.line, h.ts / DAY))
                .collect();
            out.sort();
            out
        };
        let hit = |file: &str, line: usize, day: i64| (file.to_string(), line, day);
        // One word is ranked by score alone, two words by how close together they are.
        for query in ["alpha", "alpha beta"] {
            for group in ["file", "session", "doc"] {
                let what = format!("{query} by {group}");
                assert_eq!(ids(query, group, Some(9 * DAY), None), [hit("long", 9, 10)], "{what}");
                assert_eq!(
                    ids(query, group, None, Some(5 * DAY)),
                    [hit("long", 1, 1), hit("old", 1, 2)],
                    "{what}"
                );
                assert_eq!(ids(query, group, Some(2 * DAY), Some(2 * DAY)), [hit("old", 1, 2)], "{what}");
                assert!(ids(query, group, None, Some(DAY - 1)).is_empty(), "{what}");
                assert!(ids(query, group, Some(5 * DAY), Some(4 * DAY)).is_empty(), "{what}");
                assert!(ids(query, group, None, None).contains(&hit("undated", 1, 0)), "{what}");
            }
        }
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn dict_shards_strictly_partition_byte_space() {
        let bounds = build_dict_bounds();
        assert!(bounds.len() > 150);
        for w in bounds.windows(2) {
            assert!(
                w[0].as_slice() < w[1].as_slice(),
                "non-monotonic shard bounds: {:?} >= {:?}",
                w[0].as_slice(),
                w[1].as_slice()
            );
        }
        let shards = build_dict_shards();
        assert_eq!(shards.len(), bounds.len() + 1);
        assert!(shards.first().unwrap().lo.is_none());
        assert!(shards.last().unwrap().hi.is_none());
        for w in shards.windows(2) {
            assert_eq!(w[0].hi, w[1].lo);
        }
    }
}
