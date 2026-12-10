mod query_parser;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::process;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use query_parser::{explain_query, glob_matches, lex_query, parse_query, Expr};
use serde::{Deserialize, Serialize};
use tantivy::collector::{Collector, SegmentCollector, TopDocs};
use tantivy::directory::MmapDirectory;
use tantivy::postings::Postings;
use tantivy::query::{
    AllQuery, BooleanQuery, DisjunctionMaxQuery, EmptyQuery, Occur, PhraseQuery, Query, TermQuery,
};
use tantivy::schema::{
    Field, IndexRecordOption, Schema, TextFieldIndexing, TextOptions, Value, FAST, STORED, STRING,
};
use tantivy::store::{Compressor, ZstdCompressor};
use tantivy::tokenizer::{Token as TantivyToken, TokenStream, Tokenizer};
use tantivy::{
    DocAddress, DocId, DocSet, Index, IndexSettings, ReloadPolicy, Score, Searcher, SegmentOrdinal,
    SegmentReader, TantivyDocument, Term,
};

const FORMAT_TAG: &str = "tantivy-1";
const STALE_EXIT: i32 = 4;
const PREV_CHARS: usize = 200;
const MAX_TOKEN_BYTES: usize = 256;
const TOKENIZER_NAME: &str = "alnum_lower";

#[derive(Clone)]
struct AlnumLowerTokenizer;

struct AlnumTokenStream {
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
struct Fields {
    text: Field,
    id: Field,
    file: Field,
    prefix: Field,
    session: Field,
    preview: Field,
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
    (
        sb.build(),
        Fields {
            text,
            id,
            file,
            prefix,
            session,
            preview,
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

/// Returns Ok(true) if an existing Tantivy index with FORMAT_TAG is present,
/// Ok(false) if dir does not exist or is empty,
/// or exits with STALE_EXIT (4) if the directory holds another format.
fn check_format(dir: &Path) -> io::Result<bool> {
    if dir_is_empty(dir)? {
        return Ok(false);
    }
    let manifest_path = dir.join("manifest.json");
    let meta_path = dir.join("meta.json");
    if !manifest_path.exists() || !meta_path.exists() {
        eprintln!(
            "index in {} is not format {:?}: the index has to be built again",
            dir.display(),
            FORMAT_TAG
        );
        process::exit(STALE_EXIT);
    }
    let raw = fs::read_to_string(&manifest_path)?;
    let parsed: Result<FormatManifest, _> = serde_json::from_str(&raw);
    match parsed {
        Ok(m) if m.fmt.as_str() == Some(FORMAT_TAG) => Ok(true),
        Ok(m) => {
            eprintln!(
                "index format {} is not {:?}: the index has to be built again",
                m.fmt, FORMAT_TAG
            );
            process::exit(STALE_EXIT);
        }
        Err(_) => {
            eprintln!(
                "index manifest in {} is unreadable for {:?}: the index has to be built again",
                dir.display(),
                FORMAT_TAG
            );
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

fn open_or_create_index(dir: &Path) -> tantivy::Result<(Index, Fields)> {
    fs::create_dir_all(dir)?;
    let exists = check_format(dir)?;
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

fn open_existing_index(dir: &Path) -> tantivy::Result<Option<(Index, Fields)>> {
    if !check_format(dir)? {
        return Ok(None);
    }
    let mdir = MmapDirectory::open(dir)?;
    let index = Index::open(mdir)?;
    register_tokenizers(&index);
    let fields = fields_from_schema(&index.schema())?;
    Ok(Some((index, fields)))
}

#[derive(Deserialize)]
struct InputDoc {
    id: String,
    session: String,
    #[serde(default)]
    file: Option<String>,
    text: String,
}

fn split_id_prefix(id: &str) -> &str {
    // id is "<prefix>:<line>:<block>"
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
    // Tantivy requires at least 15 MB per indexing thread.
    let heap_bytes = (heap_mb * 1024 * 1024).max(threads * 15 * 1024 * 1024);
    (threads, heap_bytes)
}

fn cmd_ingest(docs_path: &Path, index_dir: &Path) -> tantivy::Result<()> {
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
        writer.add_document(doc)?;
    }
    writer.commit()?;
    writer.wait_merging_threads()?;
    write_format_manifest(index_dir)?;
    Ok(())
}

fn cmd_remove(index_dir: &Path, files_path: &Path) -> tantivy::Result<()> {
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

fn upper_ops_only() -> bool {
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
struct ProxConfig {
    enabled: bool,
    topn: usize,
    win: u32,
    decay: f64,
    wp: f64,
    wc: f64,
    first: bool,
    bonus: f64,
    batch0: usize,
    batch_max: usize,
    stats: bool,
}

impl ProxConfig {
    fn from_env() -> Self {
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

/// Exact port of `session-index-backend.py:plain_shape`: returns deduplicated query words
/// in query order when the expression is a plain AND of terms, phrases, and negated
/// terms/phrases with > 1 unique words (skipping a standalone single phrase whose matches
/// already have evidence 1.0).
fn plain_shape_words(expr: &Expr) -> Option<Vec<String>> {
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
/// Each `oc[k]` must be sorted ascending token positions for query word `k`.
fn compute_evidence(oc: &[Vec<u32>], win: u32, decay: f64, wp: f64, wc: f64) -> f64 {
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

/// Expand a wildcard pattern across all segment FST term dictionaries, capped at `cap`.
fn expand_wildcard(
    searcher: &Searcher,
    text_field: Field,
    pattern: &str,
    cap: usize,
) -> tantivy::Result<(Vec<String>, bool)> {
    let mut terms = BTreeSet::new();
    let mut truncated = false;
    let is_pure_prefix = !pattern.starts_with('*')
        && pattern.ends_with('*')
        && !pattern.trim_end_matches('*').contains('*');
    let prefix = if is_pure_prefix {
        Some(pattern.trim_end_matches('*'))
    } else {
        None
    };

    for seg in searcher.segment_readers() {
        let inv = seg.inverted_index(text_field)?;
        let dict = inv.terms();
        if let Some(pref) = prefix {
            let mut stream = dict.range().ge(pref.as_bytes()).into_stream()?;
            while stream.advance() {
                let k = match std::str::from_utf8(stream.key()) {
                    Ok(s) => s,
                    Err(_) => continue,
                };
                if !k.starts_with(pref) {
                    break;
                }
                terms.insert(k.to_string());
                if terms.len() > cap {
                    truncated = true;
                    break;
                }
            }
        } else {
            let mut stream = dict.stream()?;
            while stream.advance() {
                let k = match std::str::from_utf8(stream.key()) {
                    Ok(s) => s,
                    Err(_) => continue,
                };
                if glob_matches(pattern, k) {
                    terms.insert(k.to_string());
                    if terms.len() > cap {
                        truncated = true;
                        break;
                    }
                }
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

/// Fast-field grouping collector: keeps the single best-scoring doc per distinct value of
/// `field` ("session" or "file") without reading stored documents during collection.
struct GroupTopCollector {
    field: &'static str,
    limit: usize,
}

struct GroupTopSegmentCollector {
    seg_ord: SegmentOrdinal,
    col: Option<tantivy::columnar::StrColumn>,
    best_by_ord: HashMap<u64, (Score, DocId)>,
    limit: usize,
}

fn score_cmp(a: Score, b: Score) -> std::cmp::Ordering {
    a.total_cmp(&b)
}

impl SegmentCollector for GroupTopSegmentCollector {
    type Fruit = Vec<(String, Score, DocAddress)>;

    fn collect(&mut self, doc: DocId, score: Score) {
        let Some(ref col) = self.col else {
            return;
        };
        let Some(ord) = col.term_ords(doc).next() else {
            return;
        };
        match self.best_by_ord.get_mut(&ord) {
            Some(entry) => {
                if score > entry.0 || (score == entry.0 && doc < entry.1) {
                    *entry = (score, doc);
                }
            }
            None => {
                self.best_by_ord.insert(ord, (score, doc));
            }
        }
    }

    fn harvest(self) -> Self::Fruit {
        let Some(col) = self.col else {
            return Vec::new();
        };
        if self.best_by_ord.is_empty() || self.limit == 0 {
            return Vec::new();
        }
        let mut items: Vec<(u64, Score, DocId)> = self
            .best_by_ord
            .into_iter()
            .map(|(ord, (s, d))| (ord, s, d))
            .collect();
        // Sort descending by score, ascending by doc_id.
        items.sort_unstable_by(|a, b| score_cmp(b.1, a.1).then_with(|| a.2.cmp(&b.2)));
        // By pigeonhole principle, keeping top `limit` distinct keys per segment (plus any
        // exact ties at the `limit`-th score boundary) is mathematically exact for global top-`limit`.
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
                out.push((
                    buf.clone(),
                    score,
                    DocAddress::new(self.seg_ord, doc),
                ));
            }
        }
        out
    }
}

impl Collector for GroupTopCollector {
    type Fruit = Vec<(Score, DocAddress)>;
    type Child = GroupTopSegmentCollector;

    fn for_segment(
        &self,
        segment_local_id: SegmentOrdinal,
        segment: &SegmentReader,
    ) -> tantivy::Result<Self::Child> {
        let col = segment.fast_fields().str(self.field)?;
        Ok(GroupTopSegmentCollector {
            seg_ord: segment_local_id,
            col,
            best_by_ord: HashMap::new(),
            limit: self.limit,
        })
    }

    fn requires_scoring(&self) -> bool {
        true
    }

    fn merge_fruits(&self, segment_fruits: Vec<Vec<(String, Score, DocAddress)>>) -> tantivy::Result<Self::Fruit> {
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
        // Deterministic ordering: score descending, then group key ascending (fixes #968).
        ranked.sort_unstable_by(|a, b| score_cmp(b.1, a.1).then_with(|| a.0.cmp(&b.0)));
        ranked.truncate(self.limit);
        Ok(ranked.into_iter().map(|(_, s, a)| (s, a)).collect())
    }
}

/// Fast-field counter collector for `--group-by count` (zero stored-doc reads!).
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

    fn merge_fruits(&self, segment_fruits: Vec<Vec<(String, u64)>>) -> tantivy::Result<Self::Fruit> {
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

/// Re-rank the top `cfg.topn` BM25 candidates by exact word-order proximity (`compute_evidence`)
/// read directly from Tantivy's native mmap'd position postings, matching `session-index-backend.py`.
///
/// In `SESSION_PROX_MODE=first` (default), evaluates candidates in growing BM25 batches
/// (`BATCH0` -> `2*step` capped at `BATCH_MAX`) and early-stops as soon as `limit` distinct
/// groups reach `round(E, 3) == 1.000` (since no later candidate can outrank them).
fn rerank_proximity(
    searcher: &Searcher,
    compiled: &dyn Query,
    text_field: Field,
    words: &[String],
    limit: usize,
    group_by: &str,
    cfg: ProxConfig,
) -> tantivy::Result<Vec<DocAddress>> {
    if limit == 0 || cfg.topn == 0 {
        return Ok(Vec::new());
    }
    let top = searcher.search(compiled, &TopDocs::with_limit(cfg.topn).order_by_score())?;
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

    let mut invs = Vec::with_capacity(n_segs);
    let mut term_infos = Vec::with_capacity(n_segs);
    let mut dfs = vec![0u64; n_words];
    for seg in segs {
        let inv = seg.inverted_index(text_field)?;
        let mut tis = Vec::with_capacity(n_words);
        for (ti_idx, term) in terms.iter().enumerate() {
            let ti = inv.get_term_info(term)?;
            if let Some(ref info) = ti {
                dfs[ti_idx] += u64::from(info.doc_freq);
            }
            tis.push(ti);
        }
        invs.push(inv);
        term_infos.push(tis);
    }

    let group_field: Option<&'static str> = match group_by {
        "file" => Some("file"),
        "session" => Some("session"),
        _ => None,
    };
    let mut seg_cols: Vec<Option<tantivy::columnar::StrColumn>> = Vec::with_capacity(n_segs);
    if let Some(gf) = group_field {
        for seg in segs {
            seg_cols.push(seg.fast_fields().str(gf)?);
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

    let mut pos = 0usize;
    let mut step = cfg.batch0;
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
            let inv = &invs[seg_ord];
            let mut postings = Vec::with_capacity(n_words);
            for ti_opt in &term_infos[seg_ord] {
                let p = match ti_opt {
                    Some(ti) => Some(
                        inv.read_postings_from_terminfo(
                            ti,
                            IndexRecordOption::WithFreqsAndPositions,
                        )?,
                    ),
                    None => None,
                };
                postings.push(p);
            }
            for &(doc_id, k) in docs.iter() {
                for (t, p_opt) in postings.iter_mut().enumerate() {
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
                    if col.ord_to_str(ord, &mut key_buf).is_ok()
                        && !seen_groups.contains(&key_buf)
                    {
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

    // Tail fallback if `topn` docs belonged to fewer than `limit` distinct groups.
    if winners.len() < limit && top.len() == cfg.topn {
        if let Some(gf) = group_field {
            let rest = searcher.search(
                compiled,
                &GroupTopCollector {
                    field: gf,
                    limit,
                },
            )?;
            for (_s, addr) in rest {
                if let Some(ref col) = seg_cols[addr.segment_ord as usize] {
                    if let Some(ord) = col.term_ords(addr.doc_id).next() {
                        key_buf.clear();
                        if col.ord_to_str(ord, &mut key_buf).is_ok()
                            && !seen_groups.contains(&key_buf)
                        {
                            seen_groups.insert(key_buf.clone());
                            winners.push(addr);
                            if winners.len() >= limit {
                                break;
                            }
                        }
                    }
                }
            }
        } else if limit > cfg.topn {
            let mut seen_addrs: HashSet<DocAddress> = winners.iter().copied().collect();
            let rest = searcher.search(compiled, &TopDocs::with_limit(limit).order_by_score())?;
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
        let id = doc.get_first(fields.id).and_then(|v| v.as_str()).unwrap_or("");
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

fn cmd_query(index_dir: &Path, limit: usize, q: &str, group_by: &str) -> tantivy::Result<()> {
    let Some((index, fields)) = open_existing_index(index_dir)? else {
        if group_by == "count" {
            println!("{}", serde_json::to_string(&CountOutput { counts: BTreeMap::new() }).unwrap());
        }
        return Ok(());
    };

    let (toks, _syntax) = lex_query(q, upper_ops_only());
    let (tree, _info) = parse_query(&toks);
    let Some(expr) = tree else {
        if group_by == "count" {
            println!("{}", serde_json::to_string(&CountOutput { counts: BTreeMap::new() }).unwrap());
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
            let counts = searcher.search(
                &compiled,
                &GroupCountCollector { field: "prefix" },
            )?;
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
                    compiled.as_ref(),
                    fields.text,
                    words,
                    limit,
                    "doc",
                    prox_cfg,
                )?;
                emit_hits(&searcher, fields, winners, true, &mut out)?;
            } else {
                let top = searcher.search(&compiled, &TopDocs::with_limit(limit).order_by_score())?;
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
                    compiled.as_ref(),
                    fields.text,
                    words,
                    limit,
                    group_by,
                    prox_cfg,
                )?;
                emit_hits(&searcher, fields, winners, false, &mut out)?;
            } else {
                let field_name = if group_by == "file" { "file" } else { "session" };
                let winners = searcher.search(
                    &compiled,
                    &GroupTopCollector {
                        field: field_name,
                        limit,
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

#[derive(Deserialize)]
struct ExtractRequest {
    #[serde(default = "default_deadline_ms")]
    deadline_ms: u64,
    #[serde(default = "default_line_cap")]
    line_cap: usize,
    #[serde(default = "default_extract_workers")]
    workers: usize,
    jobs: Vec<ExtractJob>,
}

fn default_deadline_ms() -> u64 {
    2500
}

fn default_line_cap() -> usize {
    1 << 20
}

fn default_extract_workers() -> usize {
    8
}

#[derive(Deserialize)]
struct ExtractJob {
    path: String,
    limit: i64,
    wanted: Vec<usize>,
    #[serde(default)]
    store_off: i64,
    #[serde(default)]
    content_off: i64,
    #[serde(default = "default_first_line")]
    first_line: usize,
    #[serde(default)]
    skip_partial: bool,
}

fn default_first_line() -> usize {
    1
}

/// Extract wanted 1-based lines from one zstd-compressed archive stream directly via libzstd +
/// SIMD `memchr` newline scanning (zero subprocess spawns, zero OS pipes). Matches the exact
/// `Lines` state machine and defensive seek guards in `scripts/session-search-evidence.py`.
fn extract_one_job(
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

fn cmd_extract_lines() -> tantivy::Result<()> {
    let mut raw = String::new();
    io::stdin().read_to_string(&mut raw)?;
    let req: ExtractRequest = serde_json::from_str(&raw)
        .map_err(|e| tantivy::TantivyError::InvalidArgument(format!("bad extract request: {e}")))?;
    if req.jobs.is_empty() || req.deadline_ms == 0 {
        return Ok(());
    }

    let deadline = Instant::now() + Duration::from_millis(req.deadline_ms);
    let n_jobs = req.jobs.len();
    let n_workers = req.workers.clamp(1, 16).min(n_jobs);
    let next_job = AtomicUsize::new(0);
    let stop_flag = AtomicBool::new(false);
    let (tx, rx) = mpsc::channel::<(u32, u32, Option<Vec<u8>>)>();

    let write_res: io::Result<()> = std::thread::scope(|s| {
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
            match data_opt {
                Some(data) => {
                    let len = data.len() as i32;
                    hdr[8..12].copy_from_slice(&len.to_le_bytes());
                    if let Err(e) = out.write_all(&hdr).and_then(|_| out.write_all(&data)) {
                        stop_flag.store(true, Ordering::Relaxed);
                        return if e.kind() == io::ErrorKind::BrokenPipe {
                            Ok(())
                        } else {
                            Err(e)
                        };
                    }
                }
                None => {
                    hdr[8..12].copy_from_slice(&(-1i32).to_le_bytes());
                    if let Err(e) = out.write_all(&hdr) {
                        stop_flag.store(true, Ordering::Relaxed);
                        return if e.kind() == io::ErrorKind::BrokenPipe {
                            Ok(())
                        } else {
                            Err(e)
                        };
                    }
                }
            }
            if let Err(e) = out.flush() {
                stop_flag.store(true, Ordering::Relaxed);
                return if e.kind() == io::ErrorKind::BrokenPipe {
                    Ok(())
                } else {
                    Err(e)
                };
            }
        }
        Ok(())
    });

    write_res.map_err(Into::into)
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!(
            "usage: session-index-tantivy <build|update|remove|query|explain|check|extract-lines> ..."
        );
        process::exit(2);
    }
    let res: tantivy::Result<()> = match args[1].as_str() {
        "extract-lines" => cmd_extract_lines(),
        "build" | "update" => {
            if args.len() < 4 {
                eprintln!("usage: session-index-tantivy {} <docs.jsonl> <dir>", args[1]);
                process::exit(2);
            }
            cmd_ingest(Path::new(&args[2]), Path::new(&args[3]))
        }
        "remove" => {
            if args.len() < 4 {
                eprintln!("usage: session-index-tantivy remove <dir> <files.txt>");
                process::exit(2);
            }
            cmd_remove(Path::new(&args[2]), Path::new(&args[3]))
        }
        "query" => {
            if args.len() < 5 {
                eprintln!("usage: session-index-tantivy query <dir> <limit> <query> [--group-by session|file|doc|count]");
                process::exit(2);
            }
            let dir = Path::new(&args[2]);
            let limit: usize = args[3].parse().unwrap_or_else(|_| {
                eprintln!("invalid limit: {}", args[3]);
                process::exit(2);
            });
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
                    process::exit(2);
                }
            }
            cmd_query(dir, limit, q, group_by)
        }
        "explain" => {
            if args.len() < 3 {
                eprintln!("usage: session-index-tantivy explain <query>");
                process::exit(2);
            }
            let out = explain_query(&args[2], upper_ops_only());
            println!("{}", serde_json::to_string(&out).unwrap());
            Ok(())
        }
        "check" => {
            if args.len() < 3 {
                eprintln!("usage: session-index-tantivy check <dir>");
                process::exit(2);
            }
            check_format(Path::new(&args[2])).map(|_| ()).map_err(Into::into)
        }
        other => {
            eprintln!("unknown command: {other}");
            process::exit(2);
        }
    };
    if let Err(err) = res {
        eprintln!("session-index-tantivy: {err}");
        process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn tmp_dir(tag: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let p = env::temp_dir().join(format!("sit-test-{tag}-{}-{nanos}", process::id()));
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
    fn ingest_query_phrases_wildcards_remove_and_counts() {
        let dir = tmp_dir("e2e");
        let idx_dir = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let long_pad = "filler ".repeat(5000);
        let f1 = "codex/s1.jsonl";
        let f2 = "codex/s2.jsonl";
        let lines = [
            serde_json::json!({
                "id": format!("{f1}:1:0"),
                "session": "sess-1",
                "file": f1,
                "text": format!("{long_pad} exact tail phrase beyond four thousand tokens")
            }),
            serde_json::json!({
                "id": format!("{f1}:2:0"),
                "session": "sess-1",
                "file": f1,
                "text": "authentication middleware token refresh"
            }),
            serde_json::json!({
                "id": format!("{f2}:1:0"),
                "session": "sess-2",
                "file": f2,
                "text": "authorize payment webhook stripe"
            }),
        ];
        fs::write(
            &docs,
            lines
                .iter()
                .map(|v| v.to_string())
                .collect::<Vec<_>>()
                .join("\n")
                + "\n",
        )
        .unwrap();

        cmd_ingest(&docs, &idx_dir).unwrap();
        assert!(check_format(&idx_dir).unwrap());

        let (index, fields) = open_existing_index(&idx_dir).unwrap().unwrap();
        let reader = index.reader().unwrap();
        let searcher = reader.searcher();

        // Exact phrase PAST token 4,096 (where Python format-3 was blind!)
        let (toks, _) = lex_query("\"exact tail phrase\"", true);
        let (tree, _) = parse_query(&toks);
        let mut ctx = CompileCtx {
            searcher: &searcher,
            text_field: fields.text,
            wild_cap: 100,
            truncated: false,
        };
        let q = ctx.compile(&tree.unwrap()).unwrap();
        let hits = searcher
            .search(&q, &GroupTopCollector { field: "file", limit: 10 })
            .unwrap();
        assert_eq!(hits.len(), 1);

        // Prefix wildcard auth* matches both s1 (authentication) and s2 (authorize)
        let (toks, _) = lex_query("auth*", true);
        let (tree, _) = parse_query(&toks);
        let q = ctx.compile(&tree.unwrap()).unwrap();
        let counts = searcher
            .search(&q, &GroupCountCollector { field: "prefix" })
            .unwrap();
        assert_eq!(counts.get(f1), Some(&1));
        assert_eq!(counts.get(f2), Some(&1));

        // Remove s2.jsonl and confirm it disappears
        let rm = dir.join("rm.txt");
        fs::write(&rm, format!("{f2}\n")).unwrap();
        cmd_remove(&idx_dir, &rm).unwrap();

        let (index2, fields2) = open_existing_index(&idx_dir).unwrap().unwrap();
        let reader2 = index2.reader().unwrap();
        let searcher2 = reader2.searcher();
        let mut ctx2 = CompileCtx {
            searcher: &searcher2,
            text_field: fields2.text,
            wild_cap: 100,
            truncated: false,
        };
        let q2 = ctx2.compile(&parse_query(&lex_query("auth*", true).0).0.unwrap()).unwrap();
        let counts2 = searcher2
            .search(&q2, &GroupCountCollector { field: "prefix" })
            .unwrap();
        assert_eq!(counts2.get(f1), Some(&1));
        assert_eq!(counts2.get(f2), None);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn compute_evidence_matches_fmt3_math() {
        // Adjacent 2-word exact match -> 1.0
        let e = compute_evidence(&[vec![5], vec![6]], 32, 0.15, 1.0, 1.0);
        assert!((e - 1.0).abs() < 1e-12);

        // Reversed order -> 0.0
        let e_rev = compute_evidence(&[vec![6], vec![5]], 32, 0.15, 1.0, 1.0);
        assert_eq!(e_rev, 0.0);

        // Gap of 3 (positions 5 and 8, extra distance 2) -> 1 / (1 + 0.15 * 2) = 1 / 1.3
        let e_gap = compute_evidence(&[vec![5], vec![8]], 32, 0.15, 1.0, 1.0);
        assert!((e_gap - 1.0 / 1.3).abs() < 1e-12);

        // Gap > win (33 > 32) -> 0.0
        let e_far = compute_evidence(&[vec![0], vec![33]], 32, 0.15, 1.0, 1.0);
        assert_eq!(e_far, 0.0);

        // 3-word exact chain -> pe = 2.0, ce = 1.0, den = 3.0 -> 1.0
        let e3 = compute_evidence(&[vec![10], vec![11], vec![12]], 32, 0.15, 1.0, 1.0);
        assert!((e3 - 1.0).abs() < 1e-12);

        // 3-word partial pair only (w0->w1 adjacent, w2 precedes both) -> pe = 1.0, ce = 0.0 -> 1/3
        let e3p = compute_evidence(&[vec![10], vec![11], vec![2]], 32, 0.15, 1.0, 1.0);
        assert!((e3p - 1.0 / 3.0).abs() < 1e-12);
    }

    #[test]
    fn proximity_first_beats_high_tf_scattered_doc() {
        let dir = tmp_dir("prox");
        let idx_dir = dir.join("idx");
        let docs = dir.join("docs.jsonl");
        let gap50 = "noise ".repeat(50);
        let f_noisy = "codex/noisy.jsonl";
        let f_exact = "codex/exact.jsonl";
        let f_near = "codex/near.jsonl";
        let lines = [
            // High BM25 (repeats all words many times) but never in order within 32 tokens
            serde_json::json!({
                "id": format!("{f_noisy}:1:0"),
                "session": "s-noisy",
                "file": f_noisy,
                "text": format!("adapter adapter adapter {gap50} voice voice voice {gap50} lora lora lora")
            }),
            // Medium BM25, words in order with small gaps (gap=2 each)
            serde_json::json!({
                "id": format!("{f_near}:1:0"),
                "session": "s-near",
                "file": f_near,
                "text": format!("{gap50} lora x voice x adapter {gap50}")
            }),
            // Lowest BM25 (padded doc, single occurrence) but exact adjacent phrase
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
        let (index, fields) = open_existing_index(&idx_dir).unwrap().unwrap();
        let reader = index.reader().unwrap();
        let searcher = reader.searcher();

        let (toks, _) = lex_query("lora voice adapter", true);
        let expr = parse_query(&toks).0.unwrap();
        let words = plain_shape_words(&expr).unwrap();
        assert_eq!(words, vec!["lora", "voice", "adapter"]);

        let mut ctx = CompileCtx {
            searcher: &searcher,
            text_field: fields.text,
            wild_cap: 100,
            truncated: false,
        };
        let compiled = ctx.compile(&expr).unwrap();

        // BM25 puts noisy high-TF doc above the padded exact doc
        let bm25_hits = searcher
            .search(&compiled, &GroupTopCollector { field: "file", limit: 10 })
            .unwrap();
        let bm25_ids: Vec<String> = bm25_hits
            .iter()
            .map(|&(_, a)| {
                let d: TantivyDocument = searcher.doc(a).unwrap();
                d.get_first(fields.id).unwrap().as_str().unwrap().to_string()
            })
            .collect();
        assert_eq!(bm25_ids[0], format!("{f_noisy}:1:0"));

        // Proximity-first puts exact (E=1.0) first, near (0 < E < 1) second, scattered (E=0) last
        let cfg = ProxConfig {
            enabled: true,
            topn: 20_000,
            win: 32,
            decay: 0.15,
            wp: 1.0,
            wc: 1.0,
            first: true,
            bonus: 1.0,
            batch0: 1,
            batch_max: 4,
            stats: false,
        };
        let prox_addrs = rerank_proximity(
            &searcher,
            compiled.as_ref(),
            fields.text,
            &words,
            10,
            "file",
            cfg,
        )
        .unwrap();
        let prox_ids: Vec<String> = prox_addrs
            .iter()
            .map(|&a| {
                let d: TantivyDocument = searcher.doc(a).unwrap();
                d.get_first(fields.id).unwrap().as_str().unwrap().to_string()
            })
            .collect();
        assert_eq!(
            prox_ids,
            vec![
                format!("{f_exact}:1:0"),
                format!("{f_near}:1:0"),
                format!("{f_noisy}:1:0"),
            ]
        );

        // Early-stop with limit=1 must return the exact same #1 winner
        let early1 = rerank_proximity(
            &searcher,
            compiled.as_ref(),
            fields.text,
            &words,
            1,
            "file",
            cfg,
        )
        .unwrap();
        assert_eq!(early1.len(), 1);
        let d0: TantivyDocument = searcher.doc(early1[0]).unwrap();
        assert_eq!(
            d0.get_first(fields.id).unwrap().as_str().unwrap(),
            format!("{f_exact}:1:0")
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn extract_one_job_multiframe_seek_skip_partial_and_line_cap() {
        let dir = tmp_dir("extract");
        let zst_path = dir.join("multi.jsonl.zst");

        // Two concatenated zstd frames with line 3 split across the frame boundary.
        let part1 = b"line1-alpha\nline2-beta\nline3-first-half-";
        let part2 = b"second-half\nline4-gamma\nline5-too-long-payload\nline6-delta\n";
        let f1 = zstd::encode_all(&part1[..], 3).unwrap();
        let f2 = zstd::encode_all(&part2[..], 3).unwrap();
        let mut combined = Vec::with_capacity(f1.len() + f2.len());
        combined.extend_from_slice(&f1);
        combined.extend_from_slice(&f2);
        fs::write(&zst_path, &combined).unwrap();

        let total_raw = (part1.len() + part2.len()) as i64;
        let stop = AtomicBool::new(false);
        let deadline = Instant::now() + Duration::from_secs(5);

        // 1. Read from byte 0 across both concatenated frames, including the split line 3
        let (tx, rx) = mpsc::channel();
        let job1 = ExtractJob {
            path: zst_path.to_string_lossy().to_string(),
            limit: total_raw,
            wanted: vec![1, 3, 6],
            store_off: 0,
            content_off: 0,
            first_line: 1,
            skip_partial: false,
        };
        extract_one_job(0, &job1, 1024, deadline, &stop, &tx);
        drop(tx);
        let got1: Vec<(u32, Option<Vec<u8>>)> = rx.into_iter().map(|(_, l, d)| (l, d)).collect();
        assert_eq!(
            got1,
            vec![
                (1, Some(b"line1-alpha".to_vec())),
                (3, Some(b"line3-first-half-second-half".to_vec())),
                (6, Some(b"line6-delta".to_vec())),
            ]
        );

        // 2. Seek directly to frame 2 with skip_partial=true, plus line_cap=16 rejecting line 5
        let (tx2, rx2) = mpsc::channel();
        let job2 = ExtractJob {
            path: zst_path.to_string_lossy().to_string(),
            limit: total_raw,
            wanted: vec![4, 5, 6],
            store_off: f1.len() as i64,
            content_off: part1.len() as i64,
            first_line: 4,
            skip_partial: true,
        };
        extract_one_job(1, &job2, 16, deadline, &stop, &tx2);
        drop(tx2);
        let got2: Vec<(u32, Option<Vec<u8>>)> = rx2.into_iter().map(|(_, l, d)| (l, d)).collect();
        assert_eq!(
            got2,
            vec![
                (4, Some(b"line4-gamma".to_vec())),
                (5, None),
                (6, Some(b"line6-delta".to_vec())),
            ]
        );

        // 3. Respect indexed byte limit (stop before line 6)
        let (tx3, rx3) = mpsc::channel();
        let job3 = ExtractJob {
            path: zst_path.to_string_lossy().to_string(),
            limit: (part1.len() + b"second-half\nline4-gamma\n".len()) as i64,
            wanted: vec![4, 6],
            store_off: f1.len() as i64,
            content_off: part1.len() as i64,
            first_line: 4,
            skip_partial: true,
        };
        extract_one_job(2, &job3, 1024, deadline, &stop, &tx3);
        drop(tx3);
        let got3: Vec<(u32, Option<Vec<u8>>)> = rx3.into_iter().map(|(_, l, d)| (l, d)).collect();
        assert_eq!(got3, vec![(4, Some(b"line4-gamma".to_vec()))]);

        let _ = fs::remove_dir_all(&dir);
    }
}
