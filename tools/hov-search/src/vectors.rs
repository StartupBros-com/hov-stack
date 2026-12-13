//! Compact card-level int8 quantized vector index (`cards.vec`) with exact multi-threaded
//! SIMD-friendly cosine search (< 5 ms over 122k cards, ~130 MiB on disk) and dual-provider
//! embedding client supporting:
//!   - OpenAI-compatible `/v1/embeddings` (local `oMLX` / `llama.cpp` / LiteLLM / OpenAI / OpenRouter)
//!     with optional instructed query prefixes stored directly in the index header
//!   - Native Google Gemini `embedContent` / `batchEmbedContents` (`RETRIEVAL_DOCUMENT` /
//!     `RETRIEVAL_QUERY` task types + Matryoshka `outputDimensionality`)
//!
//! Binary layout (`HOVVEC02`, backward-compatible reader for `HOVVEC01`):
//!   [0..8]   magic = b"HOVVEC02" (or b"HOVVEC01")
//!   [8..12]  version = 2 (u32 LE) (or 1)
//!   [12..16] dim (u32 LE)
//!   [16..20] count (u32 LE)
//!   [20..24] model_len (u32 LE)
//!   [24..28] provider_len (u32 LE, 0 in v1)
//!   [28..32] query_prefix_len (u32 LE, 0 in v1)
//!   [32..64] reserved (zeros)
//!   model UTF-8 bytes (model_len)
//!   provider UTF-8 bytes (provider_len)
//!   query_prefix UTF-8 bytes (query_prefix_len)
//!   for each card i in 0..count:
//!     file_len: u32 LE + file UTF-8 bytes + digest: [u8; 32] + scale: f32 LE
//!   contiguous quantized matrix: count * dim bytes of `i8`

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::path::Path;
use std::sync::OnceLock;
use std::time::Duration;

use serde::{Deserialize, Serialize};

static SHARED_HTTP_AGENT: OnceLock<ureq::Agent> = OnceLock::new();

fn shared_http_agent() -> &'static ureq::Agent {
    SHARED_HTTP_AGENT.get_or_init(|| ureq::AgentBuilder::new().build())
}

const MAGIC_V1: &[u8; 8] = b"HOVVEC01";
const MAGIC_V2: &[u8; 8] = b"HOVVEC02";
const VERSION_V2: u32 = 2;
const HEADER_LEN: usize = 64;

pub const DEFAULT_QUERY_INSTRUCT: &str =
    "Instruct: Given a search query typed by a coding agent, retrieve past agent conversations that contain the information it is looking for\nQuery: ";
pub const GEMINI_BASE_URL: &str = "https://generativelanguage.googleapis.com/v1beta";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EmbedProvider {
    OpenAi,
    Gemini,
}

impl EmbedProvider {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::OpenAi => "openai",
            Self::Gemini => "gemini",
        }
    }

    pub fn detect(explicit: Option<&str>, endpoint: &str, model: &str) -> Self {
        if let Some(p) = explicit {
            if p.eq_ignore_ascii_case("gemini") {
                return Self::Gemini;
            }
            if p.eq_ignore_ascii_case("openai") {
                return Self::OpenAi;
            }
        }
        if endpoint.contains("generativelanguage.googleapis.com")
            || model.starts_with("gemini-embedding")
            || model.starts_with("models/gemini-embedding")
        {
            Self::Gemini
        } else {
            Self::OpenAi
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EmbedTask {
    Document,
    Query,
}

#[derive(Debug, Clone)]
pub struct CardVectorIndex {
    pub provider: String,
    pub model: String,
    pub query_prefix: String,
    pub dim: usize,
    pub files: Vec<String>,
    pub digests: Vec<[u8; 32]>,
    pub scales: Vec<f32>,
    /// Flat row-major `[count * dim]` quantized `i8` matrix (L2-normalized vectors * 127 / max_abs).
    pub matrix: Vec<i8>,
}

#[derive(Debug, Clone)]
pub struct VectorHeader {
    pub provider: String,
    pub model: String,
    pub query_prefix: String,
    pub dim: usize,
    pub count: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct VectorInfo {
    pub present: bool,
    pub provider: Option<String>,
    pub model: Option<String>,
    pub has_query_prefix: bool,
    pub dim: usize,
    pub count: usize,
    pub bytes_on_disk: u64,
}

/// L2-normalize `v` and quantize to symmetric int8 (`[-127, 127]`), returning `(scale, q)`.
/// For two normalized vectors `a ≈ s_a * q_a` and `b ≈ s_b * q_b`,
/// `cos(a, b) ≈ s_a * s_b * dot_i32(q_a, q_b)`.
pub fn quantize_normalized(v: &[f32]) -> (f32, Vec<i8>) {
    let norm_sq: f32 = v.iter().map(|&x| x * x).sum();
    if norm_sq <= 1e-18 {
        return (0.0, vec![0i8; v.len()]);
    }
    let inv_norm = 1.0 / norm_sq.sqrt();
    let mut max_abs = 0.0f32;
    let mut normed = Vec::with_capacity(v.len());
    for &x in v {
        let nx = x * inv_norm;
        max_abs = max_abs.max(nx.abs());
        normed.push(nx);
    }
    if max_abs <= 1e-12 {
        return (0.0, vec![0i8; v.len()]);
    }
    let scale = max_abs / 127.0;
    let inv_scale = 127.0 / max_abs;
    let q: Vec<i8> = normed
        .into_iter()
        .map(|nx| (nx * inv_scale).round().clamp(-127.0, 127.0) as i8)
        .collect();
    (scale, q)
}

#[inline]
fn dot_i8(a: &[i8], b: &[i8]) -> i32 {
    let n = a.len().min(b.len());
    let (a, b) = (&a[..n], &b[..n]);
    let mut sum = 0i32;
    for i in 0..n {
        sum += i32::from(a[i]) * i32::from(b[i]);
    }
    sum
}

impl CardVectorIndex {
    #[cfg(test)]
    pub fn empty(model: String, dim: usize) -> Self {
        Self {
            provider: "openai".to_string(),
            model,
            query_prefix: String::new(),
            dim,
            files: Vec::new(),
            digests: Vec::new(),
            scales: Vec::new(),
            matrix: Vec::new(),
        }
    }

    fn read_header_from<R: Read>(r: &mut R) -> io::Result<VectorHeader> {
        let mut hdr = [0u8; HEADER_LEN];
        r.read_exact(&mut hdr)?;
        let is_v2 = if &hdr[0..8] == MAGIC_V2 {
            true
        } else if &hdr[0..8] == MAGIC_V1 {
            false
        } else {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "bad cards.vec magic",
            ));
        };
        let ver = u32::from_le_bytes(hdr[8..12].try_into().unwrap());
        if (is_v2 && ver != VERSION_V2) || (!is_v2 && ver != 1) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                format!("unsupported cards.vec version {ver}"),
            ));
        }
        let dim = u32::from_le_bytes(hdr[12..16].try_into().unwrap()) as usize;
        let count = u32::from_le_bytes(hdr[16..20].try_into().unwrap()) as usize;
        let model_len = u32::from_le_bytes(hdr[20..24].try_into().unwrap()) as usize;
        let provider_len = if is_v2 {
            u32::from_le_bytes(hdr[24..28].try_into().unwrap()) as usize
        } else {
            0
        };
        let query_prefix_len = if is_v2 {
            u32::from_le_bytes(hdr[28..32].try_into().unwrap()) as usize
        } else {
            0
        };
        if model_len > 4096 || provider_len > 256 || query_prefix_len > 4096 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "cards.vec header string length out of bounds",
            ));
        }

        let mut model_bytes = vec![0u8; model_len];
        r.read_exact(&mut model_bytes)?;
        let model = String::from_utf8(model_bytes)
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid model utf8"))?;

        let provider = if provider_len > 0 {
            let mut pb = vec![0u8; provider_len];
            r.read_exact(&mut pb)?;
            String::from_utf8(pb)
                .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid provider utf8"))?
        } else {
            EmbedProvider::detect(None, "", &model).as_str().to_string()
        };

        let query_prefix = if query_prefix_len > 0 {
            let mut qb = vec![0u8; query_prefix_len];
            r.read_exact(&mut qb)?;
            String::from_utf8(qb).map_err(|_| {
                io::Error::new(io::ErrorKind::InvalidData, "invalid query_prefix utf8")
            })?
        } else {
            String::new()
        };

        Ok(VectorHeader {
            provider,
            model,
            query_prefix,
            dim,
            count,
        })
    }

    /// Read only the lightweight metadata header (~250 bytes, <0.1 ms) without loading the matrix.
    pub fn read_header(path: &Path) -> io::Result<Option<VectorHeader>> {
        if !path.exists() {
            return Ok(None);
        }
        let mut f = File::open(path)?;
        Self::read_header_from(&mut f).map(Some)
    }

    pub fn load(path: &Path) -> io::Result<Option<Self>> {
        if !path.exists() {
            return Ok(None);
        }
        let f = File::open(path)?;
        let mut r = BufReader::with_capacity(1 << 20, f);
        let VectorHeader {
            provider,
            model,
            query_prefix,
            dim,
            count,
        } = Self::read_header_from(&mut r)?;

        let mut files = Vec::with_capacity(count);
        let mut digests = Vec::with_capacity(count);
        let mut scales = Vec::with_capacity(count);
        let mut len_buf = [0u8; 4];
        let mut sc_buf = [0u8; 4];
        for _ in 0..count {
            r.read_exact(&mut len_buf)?;
            let flen = u32::from_le_bytes(len_buf) as usize;
            let mut fbytes = vec![0u8; flen];
            r.read_exact(&mut fbytes)?;
            let fname = String::from_utf8(fbytes)
                .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid file utf8"))?;
            let mut dig = [0u8; 32];
            r.read_exact(&mut dig)?;
            r.read_exact(&mut sc_buf)?;
            let scale = f32::from_le_bytes(sc_buf);
            files.push(fname);
            digests.push(dig);
            scales.push(scale);
        }

        let total_bytes = count.saturating_mul(dim);
        let mut matrix: Vec<i8> = Vec::with_capacity(total_bytes);
        let mut chunk = vec![0u8; (1 << 20).min(total_bytes.max(1))];
        let mut rem = total_bytes;
        while rem > 0 {
            let want = rem.min(chunk.len());
            r.read_exact(&mut chunk[..want])?;
            matrix.extend(chunk[..want].iter().map(|&b| b as i8));
            rem -= want;
        }

        Ok(Some(Self {
            provider,
            model,
            query_prefix,
            dim,
            files,
            digests,
            scales,
            matrix,
        }))
    }

    #[allow(clippy::too_many_arguments)]
    pub fn save_parts_atomic(
        path: &Path,
        provider: &str,
        model: &str,
        query_prefix: &str,
        dim: usize,
        files: &[String],
        digests: &[[u8; 32]],
        scales: &[f32],
        matrix: &[i8],
    ) -> io::Result<()> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp = path.with_extension("vec.tmp");
        {
            let f = File::create(&tmp)?;
            let mut w = BufWriter::with_capacity(1 << 20, f);
            let mut hdr = [0u8; HEADER_LEN];
            hdr[0..8].copy_from_slice(MAGIC_V2);
            hdr[8..12].copy_from_slice(&VERSION_V2.to_le_bytes());
            hdr[12..16].copy_from_slice(&(dim as u32).to_le_bytes());
            hdr[16..20].copy_from_slice(&(files.len() as u32).to_le_bytes());
            hdr[20..24].copy_from_slice(&(model.len() as u32).to_le_bytes());
            hdr[24..28].copy_from_slice(&(provider.len() as u32).to_le_bytes());
            hdr[28..32].copy_from_slice(&(query_prefix.len() as u32).to_le_bytes());
            w.write_all(&hdr)?;
            w.write_all(model.as_bytes())?;
            w.write_all(provider.as_bytes())?;
            w.write_all(query_prefix.as_bytes())?;
            for i in 0..files.len() {
                let fb = files[i].as_bytes();
                w.write_all(&(fb.len() as u32).to_le_bytes())?;
                w.write_all(fb)?;
                w.write_all(&digests[i])?;
                w.write_all(&scales[i].to_le_bytes())?;
            }
            let mut buf = Vec::with_capacity((1 << 20).min(matrix.len().max(1)));
            for piece in matrix.chunks(1 << 20) {
                buf.clear();
                buf.extend(piece.iter().map(|&v| v as u8));
                w.write_all(&buf)?;
            }
            w.flush()?;
            w.get_ref().sync_all()?;
        }
        fs::rename(&tmp, path)?;
        Ok(())
    }

    pub fn save_atomic(&self, path: &Path) -> io::Result<()> {
        Self::save_parts_atomic(
            path,
            &self.provider,
            &self.model,
            &self.query_prefix,
            self.dim,
            &self.files,
            &self.digests,
            &self.scales,
            &self.matrix,
        )
    }

    pub fn inspect(path: &Path) -> VectorInfo {
        let bytes = fs::metadata(path).map(|m| m.len()).unwrap_or(0);
        match Self::read_header(path) {
            Ok(Some(hdr)) => VectorInfo {
                present: true,
                provider: Some(hdr.provider),
                model: Some(hdr.model),
                has_query_prefix: !hdr.query_prefix.is_empty(),
                dim: hdr.dim,
                count: hdr.count,
                bytes_on_disk: bytes,
            },
            _ => VectorInfo {
                present: false,
                provider: None,
                model: None,
                has_query_prefix: false,
                dim: 0,
                count: 0,
                bytes_on_disk: bytes,
            },
        }
    }

    /// Exact parallel cosine top-K search over all quantized cards (~2-4 ms for 122k x 1024).
    /// Supports Matryoshka query truncation when `query_vec.len() > self.dim`.
    pub fn search(&self, query_vec: &[f32], top_k: usize) -> Vec<(String, f32)> {
        let n = self.files.len();
        if n == 0 || top_k == 0 || self.dim == 0 || query_vec.len() < self.dim {
            return Vec::new();
        }
        let (q_scale, q_i8) = quantize_normalized(&query_vec[..self.dim]);
        if q_scale == 0.0 {
            return Vec::new();
        }
        let dim = self.dim;
        let threads = std::thread::available_parallelism()
            .map(|p| p.get())
            .unwrap_or(4)
            .clamp(1, 8)
            .min(n.div_ceil(4096).max(1));

        let chunk_size = n.div_ceil(threads);
        let partials: Vec<Vec<(f32, usize)>> = std::thread::scope(|s| {
            let mut handles = Vec::with_capacity(threads);
            for t in 0..threads {
                let start = t * chunk_size;
                if start >= n {
                    break;
                }
                let end = (start + chunk_size).min(n);
                let mat = &self.matrix;
                let scales = &self.scales;
                let qref = &q_i8;
                handles.push(s.spawn(move || {
                    let mut local: Vec<(f32, usize)> = Vec::with_capacity(end - start);
                    for idx in start..end {
                        let row = &mat[idx * dim..(idx + 1) * dim];
                        let d = dot_i8(row, qref);
                        let sim = (d as f32) * scales[idx] * q_scale;
                        local.push((sim, idx));
                    }
                    if local.len() > top_k {
                        local.select_nth_unstable_by(top_k, |a, b| {
                            b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1))
                        });
                        local.truncate(top_k);
                    }
                    local
                }));
            }
            handles
                .into_iter()
                .map(|h| h.join().unwrap_or_default())
                .collect()
        });

        let mut merged: Vec<(f32, usize)> = partials.into_iter().flatten().collect();
        merged.sort_unstable_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
        merged.truncate(top_k);
        merged
            .into_iter()
            .map(|(score, idx)| (self.files[idx].clone(), score))
            .collect()
    }
}

/// Weighted Reciprocal Rank Fusion across lexical+card ranked files and semantic ranked files.
pub fn rrf_hybrid_fuse(
    lexical_files: &[String],
    semantic_files: &[(String, f32)],
    k: f64,
    sem_weight: f64,
) -> Vec<(String, f64)> {
    let mut scores: HashMap<String, (f64, usize)> = HashMap::new();
    for (rank0, f) in lexical_files.iter().enumerate() {
        scores.insert(f.clone(), (1.0 / (k + (rank0 + 1) as f64), rank0));
    }
    let base_tie = lexical_files.len();
    for (rank0, (f, _sim)) in semantic_files.iter().enumerate() {
        let add = sem_weight / (k + (rank0 + 1) as f64);
        scores
            .entry(f.clone())
            .and_modify(|e| e.0 += add)
            .or_insert((add, base_tie + rank0));
    }
    let mut out: Vec<(String, f64, usize)> = scores
        .into_iter()
        .map(|(f, (s, tie))| (f, s, tie))
        .collect();
    out.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.2.cmp(&b.2)));
    out.into_iter().map(|(f, s, _)| (f, s)).collect()
}

#[derive(Deserialize)]
struct OpenAiEmbedResp {
    data: Vec<OpenAiEmbedItem>,
}

#[derive(Deserialize)]
struct OpenAiEmbedItem {
    #[serde(default)]
    index: Option<usize>,
    embedding: Vec<f32>,
}

#[derive(Deserialize)]
struct GeminiSingleResp {
    embedding: GeminiValues,
}

#[derive(Deserialize)]
struct GeminiBatchResp {
    embeddings: Vec<GeminiValues>,
}

#[derive(Deserialize)]
struct GeminiValues {
    values: Vec<f32>,
}

pub struct EmbedCall<'a> {
    pub provider: EmbedProvider,
    pub endpoint: &'a str,
    pub model: &'a str,
    pub api_key: Option<&'a str>,
    pub task: EmbedTask,
    pub output_dim: Option<usize>,
    pub timeout_secs: u64,
    pub max_retries: usize,
}

/// Call either an OpenAI-compatible `/v1/embeddings` endpoint or Google Gemini
/// `embedContent` / `batchEmbedContents` with automatic HTTP 429 retry/backoff.
pub fn embed_batch(call: &EmbedCall<'_>, inputs: &[String]) -> Result<Vec<Vec<f32>>, String> {
    if inputs.is_empty() {
        return Ok(Vec::new());
    }
    match call.provider {
        EmbedProvider::OpenAi => embed_openai(call, inputs),
        EmbedProvider::Gemini => embed_gemini(call, inputs),
    }
}

fn embed_openai(call: &EmbedCall<'_>, inputs: &[String]) -> Result<Vec<Vec<f32>>, String> {
    let agent = shared_http_agent();
    let timeout = Duration::from_secs(call.timeout_secs);
    let body = serde_json::json!({
        "model": call.model,
        "input": inputs,
        "encoding_format": "float",
    });

    for attempt in 0..=call.max_retries {
        let mut req = agent
            .post(call.endpoint)
            .timeout(timeout)
            .set("Content-Type", "application/json");
        if let Some(key) = call.api_key {
            if !key.is_empty() {
                req = req.set("Authorization", &format!("Bearer {key}"));
            }
        }
        match req.send_json(body.clone()) {
            Ok(resp) => {
                let mut parsed: OpenAiEmbedResp = resp
                    .into_json()
                    .map_err(|e| format!("embedding JSON parse failed: {e}"))?;
                if parsed.data.len() != inputs.len() {
                    return Err(format!(
                        "embedding count mismatch: got {} for {} inputs",
                        parsed.data.len(),
                        inputs.len()
                    ));
                }
                if parsed.data.iter().all(|d| d.index.is_some()) {
                    parsed.data.sort_by_key(|d| d.index.unwrap_or(0));
                }
                return Ok(parsed.data.into_iter().map(|d| d.embedding).collect());
            }
            Err(ureq::Error::Status(code, _)) if (code == 429 || code >= 500) && attempt < call.max_retries => {
                let sleep_s = if code == 429 { 10 + 10 * attempt as u64 } else { 2u64 << attempt.min(4) };
                std::thread::sleep(Duration::from_secs(sleep_s));
            }
            Err(e) => return Err(format!("embedding request failed: {e}")),
        }
    }
    Err("embedding request exhausted retries".to_string())
}

fn gemini_model_id(model: &str) -> String {
    let trimmed = model.trim();
    if trimmed.starts_with("models/") {
        trimmed.to_string()
    } else {
        format!("models/{trimmed}")
    }
}

fn embed_gemini(call: &EmbedCall<'_>, inputs: &[String]) -> Result<Vec<Vec<f32>>, String> {
    let api_key = call
        .api_key
        .filter(|k| !k.is_empty())
        .ok_or_else(|| "GEMINI_API_KEY is required for Gemini embeddings".to_string())?;
    let base = if call.endpoint.trim().is_empty() {
        GEMINI_BASE_URL
    } else {
        call.endpoint.trim_end_matches('/')
    };
    let model_id = gemini_model_id(call.model);
    let task_type = match call.task {
        EmbedTask::Document => "RETRIEVAL_DOCUMENT",
        EmbedTask::Query => "RETRIEVAL_QUERY",
    };
    let agent = shared_http_agent();
    let timeout = Duration::from_secs(call.timeout_secs);

    let is_single = inputs.len() == 1;
    let url = if is_single {
        format!("{base}/{model_id}:embedContent")
    } else {
        format!("{base}/{model_id}:batchEmbedContents")
    };

    let body = if is_single {
        let mut obj = serde_json::json!({
            "model": model_id,
            "content": { "parts": [{ "text": inputs[0] }] },
            "taskType": task_type,
        });
        if let Some(dim) = call.output_dim {
            obj["outputDimensionality"] = serde_json::json!(dim);
        }
        obj
    } else {
        let reqs: Vec<serde_json::Value> = inputs
            .iter()
            .map(|text| {
                let mut obj = serde_json::json!({
                    "model": model_id,
                    "content": { "parts": [{ "text": text }] },
                    "taskType": task_type,
                });
                if let Some(dim) = call.output_dim {
                    obj["outputDimensionality"] = serde_json::json!(dim);
                }
                obj
            })
            .collect();
        serde_json::json!({ "requests": reqs })
    };

    for attempt in 0..=call.max_retries {
        let req = agent
            .post(&url)
            .timeout(timeout)
            .set("Content-Type", "application/json")
            .set("x-goog-api-key", api_key);
        match req.send_json(body.clone()) {
            Ok(resp) => {
                if is_single {
                    let parsed: GeminiSingleResp = resp
                        .into_json()
                        .map_err(|e| format!("Gemini JSON parse failed: {e}"))?;
                    return Ok(vec![parsed.embedding.values]);
                }
                let parsed: GeminiBatchResp = resp
                    .into_json()
                    .map_err(|e| format!("Gemini batch JSON parse failed: {e}"))?;
                if parsed.embeddings.len() != inputs.len() {
                    return Err(format!(
                        "Gemini embedding count mismatch: got {} for {} inputs",
                        parsed.embeddings.len(),
                        inputs.len()
                    ));
                }
                return Ok(parsed.embeddings.into_iter().map(|e| e.values).collect());
            }
            Err(ureq::Error::Status(402, _)) => {
                return Err("Gemini HTTP 402: prepaid credits exhausted".to_string());
            }
            Err(ureq::Error::Status(code, _)) if (code == 429 || code >= 500) && attempt < call.max_retries => {
                let sleep_s = if code == 429 { 20 + 10 * attempt as u64 } else { 2u64 << attempt.min(4) };
                std::thread::sleep(Duration::from_secs(sleep_s));
            }
            Err(e) => return Err(format!("Gemini embedding request failed: {e}")),
        }
    }
    Err("Gemini embedding request exhausted retries".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn int8_quantized_vector_v2_roundtrip_and_exact_top1() {
        let mut idx = CardVectorIndex::empty("local-embed".to_string(), 4);
        idx.provider = "openai".to_string();
        idx.query_prefix = DEFAULT_QUERY_INSTRUCT.to_string();
        let vecs = [
            ("codex/a.jsonl", [1.0f32, 0.0, 0.0, 0.0]),
            ("codex/b.jsonl", [0.0f32, 1.0, 0.0, 0.0]),
            ("codex/c.jsonl", [0.7f32, 0.7, 0.0, 0.0]),
        ];
        for (i, (name, v)) in vecs.iter().enumerate() {
            let (sc, q) = quantize_normalized(v);
            idx.files.push((*name).to_string());
            idx.digests.push([i as u8; 32]);
            idx.scales.push(sc);
            idx.matrix.extend_from_slice(&q);
        }

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("hov-vec-v2-test-{nanos}.vec"));
        idx.save_atomic(&path).unwrap();

        let info = CardVectorIndex::inspect(&path);
        assert!(info.present);
        assert_eq!(info.provider.as_deref(), Some("openai"));
        assert_eq!(info.model.as_deref(), Some("local-embed"));
        assert!(info.has_query_prefix);

        let hdr = CardVectorIndex::read_header(&path).unwrap().unwrap();
        assert_eq!(hdr.provider, "openai");
        assert_eq!(hdr.model, "local-embed");
        assert_eq!(hdr.query_prefix, DEFAULT_QUERY_INSTRUCT);
        assert_eq!(hdr.dim, 4);
        assert_eq!(hdr.count, 3);

        let loaded = CardVectorIndex::load(&path).unwrap().unwrap();
        assert_eq!(loaded.dim, 4);
        assert_eq!(loaded.files.len(), 3);
        assert_eq!(loaded.provider, "openai");
        assert_eq!(loaded.query_prefix, DEFAULT_QUERY_INSTRUCT);
        let hits = loaded.search(&[0.95, 0.1, 0.0, 0.0], 2);
        assert_eq!(hits[0].0, "codex/a.jsonl");
        assert_eq!(hits[1].0, "codex/c.jsonl");
        assert!(hits[0].1 > 0.98);
        // Matryoshka query truncation: wider query vector cleanly slices to index dim (4).
        let wide_hits = loaded.search(&[0.95, 0.1, 0.0, 0.0, 9.0, -9.0, 5.0, 3.0], 2);
        assert_eq!(wide_hits[0].0, "codex/a.jsonl");
        assert!(wide_hits[0].1 > 0.98);
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn provider_detection_handles_gemini_and_openai() {
        assert_eq!(
            EmbedProvider::detect(None, GEMINI_BASE_URL, "gemini-embedding-2"),
            EmbedProvider::Gemini
        );
        assert_eq!(
            EmbedProvider::detect(None, "http://127.0.0.1:14080/v1/embeddings", "local-embed"),
            EmbedProvider::OpenAi
        );
        assert_eq!(
            EmbedProvider::detect(Some("gemini"), "", "custom-model"),
            EmbedProvider::Gemini
        );
    }

    #[test]
    fn rrf_hybrid_surfaces_semantic_recall_and_boosts_consensus() {
        let lex = vec!["f1".to_string(), "f2".to_string(), "f3".to_string()];
        let sem = vec![
            ("f3".to_string(), 0.91),
            ("f_sem_only".to_string(), 0.88),
        ];
        let fused = rrf_hybrid_fuse(&lex, &sem, 60.0, 0.5);
        assert_eq!(fused[0].0, "f3");
        assert!(fused.iter().any(|(f, _)| f == "f_sem_only"));
    }
}
