mod query_parser;

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Write};
use std::path::Path;
use std::process;

use query_parser::{explain_query, glob_matches, lex_query, parse_query, Expr};
use serde::{Deserialize, Serialize};
use tantivy::collector::{Collector, SegmentCollector, TopDocs};
use tantivy::directory::MmapDirectory;
use tantivy::query::{
    AllQuery, BooleanQuery, BoostQuery, DisjunctionMaxQuery, EmptyQuery, Occur, PhraseQuery, Query,
    TermQuery,
};
use tantivy::schema::{
    Field, IndexRecordOption, Schema, TextFieldIndexing, TextOptions, Value, FAST, STORED, STRING,
};
use tantivy::store::{Compressor, ZstdCompressor};
use tantivy::tokenizer::{Token as TantivyToken, TokenStream, Tokenizer};
use tantivy::{
    DocAddress, DocId, Index, IndexSettings, ReloadPolicy, Score, Searcher, SegmentOrdinal,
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

fn use_proximity() -> bool {
    env::var("SESSION_RANK")
        .map(|v| v != "bm25")
        .unwrap_or(true)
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
    proximity: bool,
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
                let mut plain_words = Vec::new();
                for c in children {
                    match c {
                        Expr::Not(inner) => neg.push(inner.as_ref()),
                        other => {
                            if let Expr::Term(w) = other {
                                if !plain_words.contains(w) {
                                    plain_words.push(w.clone());
                                }
                            }
                            pos.push(other);
                        }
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
                // Proximity boost for multi-word AND queries using native Tantivy positions
                // (no forward-store decompression, evaluated lazily only on docs matching Must).
                if self.proximity && plain_words.len() >= 2 {
                    let pair_count = (plain_words.len() - 1).min(6);
                    for i in 0..pair_count {
                        let mut pq = PhraseQuery::new_with_offset(vec![
                            (0, Term::from_field_text(self.text_field, &plain_words[i])),
                            (
                                1,
                                Term::from_field_text(self.text_field, &plain_words[i + 1]),
                            ),
                        ]);
                        pq.set_slop(32);
                        clauses.push((Occur::Should, Box::new(BoostQuery::new(Box::new(pq), 1.5))));
                    }
                    if plain_words.len() >= 2 && plain_words.len() <= 6 {
                        let terms: Vec<Term> = plain_words
                            .iter()
                            .map(|w| Term::from_field_text(self.text_field, w))
                            .collect();
                        let mut pq = PhraseQuery::new(terms);
                        pq.set_slop(32);
                        clauses.push((Occur::Should, Box::new(BoostQuery::new(Box::new(pq), 2.5))));
                    }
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
        proximity: use_proximity(),
    };
    let compiled = ctx.compile(&expr)?;
    if ctx.truncated {
        eprintln!(
            "wildcard_truncated: a wildcard matched more than {cap} terms; the first {cap} in sorted order were used"
        );
    }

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
            let top = searcher.search(&compiled, &TopDocs::with_limit(limit).order_by_score())?;
            let mut seen_ids = HashSet::new();
            for (_score, addr) in top {
                let doc: TantivyDocument = searcher.doc(addr)?;
                let id = doc.get_first(fields.id).and_then(|v| v.as_str()).unwrap_or("");
                if !seen_ids.insert(id.to_string()) {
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
                serde_json::to_writer(&mut out, &HitRow { session, id, preview })
                    .map_err(|e| tantivy::TantivyError::InvalidArgument(e.to_string()))?;
                out.write_all(b"\n")?;
            }
        }
        "file" | "session" => {
            if limit == 0 {
                return Ok(());
            }
            let field_name = if group_by == "file" { "file" } else { "session" };
            let winners = searcher.search(
                &compiled,
                &GroupTopCollector {
                    field: field_name,
                    limit,
                },
            )?;
            for (_score, addr) in winners {
                let doc: TantivyDocument = searcher.doc(addr)?;
                let id = doc.get_first(fields.id).and_then(|v| v.as_str()).unwrap_or("");
                let session = doc
                    .get_first(fields.session)
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                let preview = doc
                    .get_first(fields.preview)
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                serde_json::to_writer(&mut out, &HitRow { session, id, preview })
                    .map_err(|e| tantivy::TantivyError::InvalidArgument(e.to_string()))?;
                out.write_all(b"\n")?;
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

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("usage: session-index-tantivy <build|update|remove|query|explain|check> ...");
        process::exit(2);
    }
    let res: tantivy::Result<()> = match args[1].as_str() {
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
        let lines = [
            serde_json::json!({
                "id": "claude/s1.jsonl:1:0",
                "session": "sess-1",
                "file": "claude/s1.jsonl",
                "text": format!("{long_pad} exact tail phrase beyond four thousand tokens")
            }),
            serde_json::json!({
                "id": "claude/s1.jsonl:2:0",
                "session": "sess-1",
                "file": "claude/s1.jsonl",
                "text": "authentication middleware token refresh"
            }),
            serde_json::json!({
                "id": "claude/s2.jsonl:1:0",
                "session": "sess-2",
                "file": "claude/s2.jsonl",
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
            proximity: true,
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
        assert_eq!(counts.get("claude/s1.jsonl"), Some(&1));
        assert_eq!(counts.get("claude/s2.jsonl"), Some(&1));

        // Remove s2.jsonl and confirm it disappears
        let rm = dir.join("rm.txt");
        fs::write(&rm, "claude/s2.jsonl\n").unwrap();
        cmd_remove(&idx_dir, &rm).unwrap();

        let (index2, fields2) = open_existing_index(&idx_dir).unwrap().unwrap();
        let reader2 = index2.reader().unwrap();
        let searcher2 = reader2.searcher();
        let mut ctx2 = CompileCtx {
            searcher: &searcher2,
            text_field: fields2.text,
            wild_cap: 100,
            truncated: false,
            proximity: true,
        };
        let q2 = ctx2.compile(&parse_query(&lex_query("auth*", true).0).0.unwrap()).unwrap();
        let counts2 = searcher2
            .search(&q2, &GroupCountCollector { field: "prefix" })
            .unwrap();
        assert_eq!(counts2.get("claude/s1.jsonl"), Some(&1));
        assert_eq!(counts2.get("claude/s2.jsonl"), None);

        let _ = fs::remove_dir_all(&dir);
    }
}
