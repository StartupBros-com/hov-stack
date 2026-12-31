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

use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};
use std::fs::{self, File};
use std::io::{self, BufWriter, Read, Write};
use std::path::Path;
use std::sync::OnceLock;
use std::time::Duration;

use memmap2::{Advice, Mmap};
use serde::{Deserialize, Serialize};

use crate::db::ResolvedFileFilter as FileFilter;

/// ureq caps a response body at 10 MB unless told otherwise, and a large embedding
/// batch can pass that.
const RESPONSE_LIMIT: u64 = 256 * 1024 * 1024;

static SHARED_HTTP_AGENT: OnceLock<ureq::Agent> = OnceLock::new();

/// No proxy, whatever the environment names. ureq 3 takes `HTTP_PROXY` and its kin by default,
/// and it would send transcript text and the API key there even for a server on this machine.
fn shared_http_agent() -> &'static ureq::Agent {
    SHARED_HTTP_AGENT.get_or_init(|| ureq::Agent::config_builder().proxy(None).build().into())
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

#[derive(Debug)]
enum VectorStorage {
    Owned {
        files: Vec<String>,
        digests: Vec<[u8; 32]>,
        /// Flat row-major `[count * dim]` quantized `i8` matrix (L2-normalized vectors * 127 / max_abs).
        matrix: Vec<i8>,
    },
    Mapped {
        mmap: Mmap,
        /// Byte `(offset, len)` of each UTF-8 validated filename inside `mmap`.
        /// Its 32-byte digest immediately follows at `offset + len as usize`.
        file_spans: Vec<(usize, u32)>,
        matrix_off: usize,
        matrix_len: usize,
    },
}

#[derive(Debug)]
pub struct CardVectorIndex {
    pub provider: String,
    pub model: String,
    pub query_prefix: String,
    pub dim: usize,
    pub scales: Vec<f32>,
    storage: VectorStorage,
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DotKernel {
    #[cfg(target_arch = "x86_64")]
    AvxVnni,
    #[cfg(target_arch = "x86_64")]
    Avx2,
    #[cfg(target_arch = "aarch64")]
    NeonDot,
    #[cfg(target_arch = "aarch64")]
    Neon,
    Scalar,
}

impl DotKernel {
    fn detect() -> Self {
        if let Ok(req) = std::env::var("HOV_VEC_KERNEL") {
            match req.to_ascii_lowercase().as_str() {
                "scalar" => return Self::Scalar,
                #[cfg(target_arch = "x86_64")]
                "avx2" if std::is_x86_feature_detected!("avx2") => return Self::Avx2,
                #[cfg(target_arch = "x86_64")]
                "avxvnni"
                    if std::is_x86_feature_detected!("avx2")
                        && std::is_x86_feature_detected!("avxvnni") =>
                {
                    return Self::AvxVnni;
                }
                #[cfg(target_arch = "aarch64")]
                "neondot" if std::arch::is_aarch64_feature_detected!("dotprod") => {
                    return Self::NeonDot;
                }
                #[cfg(target_arch = "aarch64")]
                "neon" => return Self::Neon,
                _ => {}
            }
        }
        #[cfg(target_arch = "x86_64")]
        {
            if std::is_x86_feature_detected!("avx2") && std::is_x86_feature_detected!("avxvnni") {
                return Self::AvxVnni;
            }
            if std::is_x86_feature_detected!("avx2") {
                return Self::Avx2;
            }
        }
        #[cfg(target_arch = "aarch64")]
        {
            if std::arch::is_aarch64_feature_detected!("dotprod") {
                return Self::NeonDot;
            }
            return Self::Neon;
        }
        #[allow(unreachable_code)]
        Self::Scalar
    }
}

#[inline]
fn dot_i8_scalar(a: &[i8], b: &[i8]) -> i32 {
    let n = a.len().min(b.len());
    let (a, b) = (&a[..n], &b[..n]);
    let mut s0 = 0i32;
    let mut s1 = 0i32;
    let mut s2 = 0i32;
    let mut s3 = 0i32;
    let mut i = 0usize;
    while i + 4 <= n {
        s0 += i32::from(a[i]) * i32::from(b[i]);
        s1 += i32::from(a[i + 1]) * i32::from(b[i + 1]);
        s2 += i32::from(a[i + 2]) * i32::from(b[i + 2]);
        s3 += i32::from(a[i + 3]) * i32::from(b[i + 3]);
        i += 4;
    }
    let mut sum = (s0 + s1) + (s2 + s3);
    while i < n {
        sum += i32::from(a[i]) * i32::from(b[i]);
        i += 1;
    }
    sum
}

/// Precompute `128 * sum(q[0..(n & !31)])` once per query so AVX-VNNI can evaluate signed
/// `sum(a_i * q_i)` via unsigned×signed `vpdpbusd((a_i ^ 0x80), q_i) - q_bias_sub`
/// with zero `i16` saturation and exact bit-identical `i32` parity across all `i8` values.
#[inline]
fn vnni_query_bias(q: &[i8]) -> i64 {
    let simd_len = q.len() & !31;
    let sum: i64 = q[..simd_len].iter().map(|&v| i64::from(v)).sum();
    sum * 128
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2", enable = "avxvnni")]
unsafe fn dot_i8_avxvnni(a: &[i8], b: &[i8], q_bias_sub: i64) -> i32 {
    use std::arch::x86_64::*;
    let n = a.len().min(b.len());
    let ap = a.as_ptr();
    let bp = b.as_ptr();
    let bias = _mm256_set1_epi8(-128i8);
    let mut acc0 = _mm256_setzero_si256();
    let mut acc1 = _mm256_setzero_si256();
    let mut acc2 = _mm256_setzero_si256();
    let mut acc3 = _mm256_setzero_si256();
    let mut i = 0usize;
    while i + 128 <= n {
        let a0 = _mm256_xor_si256(_mm256_loadu_si256(ap.add(i) as *const __m256i), bias);
        let b0 = _mm256_loadu_si256(bp.add(i) as *const __m256i);
        acc0 = _mm256_dpbusd_avx_epi32(acc0, a0, b0);

        let a1 = _mm256_xor_si256(_mm256_loadu_si256(ap.add(i + 32) as *const __m256i), bias);
        let b1 = _mm256_loadu_si256(bp.add(i + 32) as *const __m256i);
        acc1 = _mm256_dpbusd_avx_epi32(acc1, a1, b1);

        let a2 = _mm256_xor_si256(_mm256_loadu_si256(ap.add(i + 64) as *const __m256i), bias);
        let b2 = _mm256_loadu_si256(bp.add(i + 64) as *const __m256i);
        acc2 = _mm256_dpbusd_avx_epi32(acc2, a2, b2);

        let a3 = _mm256_xor_si256(_mm256_loadu_si256(ap.add(i + 96) as *const __m256i), bias);
        let b3 = _mm256_loadu_si256(bp.add(i + 96) as *const __m256i);
        acc3 = _mm256_dpbusd_avx_epi32(acc3, a3, b3);

        i += 128;
    }
    while i + 32 <= n {
        let a0 = _mm256_xor_si256(_mm256_loadu_si256(ap.add(i) as *const __m256i), bias);
        let b0 = _mm256_loadu_si256(bp.add(i) as *const __m256i);
        acc0 = _mm256_dpbusd_avx_epi32(acc0, a0, b0);
        i += 32;
    }
    let sum01 = _mm256_add_epi32(acc0, acc1);
    let sum23 = _mm256_add_epi32(acc2, acc3);
    let total = _mm256_add_epi32(sum01, sum23);
    let mut lanes = [0i32; 8];
    _mm256_storeu_si256(lanes.as_mut_ptr() as *mut __m256i, total);
    let mut sum: i64 = lanes.iter().map(|&v| i64::from(v)).sum::<i64>() - q_bias_sub;
    while i < n {
        sum += i64::from(a[i]) * i64::from(b[i]);
        i += 1;
    }
    sum as i32
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn dot_i8_avx2(a: &[i8], b: &[i8]) -> i32 {
    use std::arch::x86_64::*;
    let n = a.len().min(b.len());
    let ap = a.as_ptr();
    let bp = b.as_ptr();
    let mut acc0 = _mm256_setzero_si256();
    let mut acc1 = _mm256_setzero_si256();
    let mut i = 0usize;
    while i + 32 <= n {
        let a0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(ap.add(i) as *const __m128i));
        let b0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(bp.add(i) as *const __m128i));
        acc0 = _mm256_add_epi32(acc0, _mm256_madd_epi16(a0, b0));

        let a1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(ap.add(i + 16) as *const __m128i));
        let b1 = _mm256_cvtepi8_epi16(_mm_loadu_si128(bp.add(i + 16) as *const __m128i));
        acc1 = _mm256_add_epi32(acc1, _mm256_madd_epi16(a1, b1));

        i += 32;
    }
    while i + 16 <= n {
        let a0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(ap.add(i) as *const __m128i));
        let b0 = _mm256_cvtepi8_epi16(_mm_loadu_si128(bp.add(i) as *const __m128i));
        acc0 = _mm256_add_epi32(acc0, _mm256_madd_epi16(a0, b0));
        i += 16;
    }
    let total = _mm256_add_epi32(acc0, acc1);
    let mut lanes = [0i32; 8];
    _mm256_storeu_si256(lanes.as_mut_ptr() as *mut __m256i, total);
    let mut sum: i32 = lanes.iter().sum();
    while i < n {
        sum += i32::from(a[i]) * i32::from(b[i]);
        i += 1;
    }
    sum
}

#[cfg(target_arch = "aarch64")]
#[target_feature(enable = "neon", enable = "dotprod")]
unsafe fn dot_i8_neon_dot(a: &[i8], b: &[i8]) -> i32 {
    use std::arch::aarch64::*;
    let n = a.len().min(b.len());
    let ap = a.as_ptr();
    let bp = b.as_ptr();
    let mut acc0 = vdupq_n_s32(0);
    let mut acc1 = vdupq_n_s32(0);
    let mut i = 0usize;
    while i + 32 <= n {
        acc0 = vdotq_s32(acc0, vld1q_s8(ap.add(i)), vld1q_s8(bp.add(i)));
        acc1 = vdotq_s32(acc1, vld1q_s8(ap.add(i + 16)), vld1q_s8(bp.add(i + 16)));
        i += 32;
    }
    while i + 16 <= n {
        acc0 = vdotq_s32(acc0, vld1q_s8(ap.add(i)), vld1q_s8(bp.add(i)));
        i += 16;
    }
    let mut sum = vaddvq_s32(vaddq_s32(acc0, acc1));
    while i < n {
        sum += i32::from(a[i]) * i32::from(b[i]);
        i += 1;
    }
    sum
}

#[cfg(target_arch = "aarch64")]
#[target_feature(enable = "neon")]
unsafe fn dot_i8_neon(a: &[i8], b: &[i8]) -> i32 {
    use std::arch::aarch64::*;
    let n = a.len().min(b.len());
    let ap = a.as_ptr();
    let bp = b.as_ptr();
    let mut acc0 = vdupq_n_s32(0);
    let mut acc1 = vdupq_n_s32(0);
    let mut i = 0usize;
    while i + 16 <= n {
        let va = vld1q_s8(ap.add(i));
        let vb = vld1q_s8(bp.add(i));
        let lo = vmull_s8(vget_low_s8(va), vget_low_s8(vb));
        let hi = vmull_s8(vget_high_s8(va), vget_high_s8(vb));
        acc0 = vpadalq_s16(acc0, lo);
        acc1 = vpadalq_s16(acc1, hi);
        i += 16;
    }
    let mut sum = vaddvq_s32(vaddq_s32(acc0, acc1));
    while i < n {
        sum += i32::from(a[i]) * i32::from(b[i]);
        i += 1;
    }
    sum
}

#[inline]
fn dot_i8_dispatch(a: &[i8], b: &[i8], kernel: DotKernel, q_bias_sub: i64) -> i32 {
    match kernel {
        #[cfg(target_arch = "x86_64")]
        DotKernel::AvxVnni => unsafe { dot_i8_avxvnni(a, b, q_bias_sub) },
        #[cfg(target_arch = "x86_64")]
        DotKernel::Avx2 => unsafe { dot_i8_avx2(a, b) },
        #[cfg(target_arch = "aarch64")]
        DotKernel::NeonDot => unsafe { dot_i8_neon_dot(a, b) },
        #[cfg(target_arch = "aarch64")]
        DotKernel::Neon => unsafe { dot_i8_neon(a, b) },
        DotKernel::Scalar => {
            let _ = q_bias_sub;
            dot_i8_scalar(a, b)
        }
    }
}

/// Min-heap wrapper for top-K selection: the *worst* entry (lowest `score`, tie-broken by
/// largest `idx`) sorts greatest so `BinaryHeap::peek()` / `pop()` evicts it in O(log K).
#[derive(Clone, Copy)]
struct TopKEntry {
    score: f32,
    idx: usize,
}

impl PartialEq for TopKEntry {
    fn eq(&self, other: &Self) -> bool {
        self.score.total_cmp(&other.score) == Ordering::Equal && self.idx == other.idx
    }
}

impl Eq for TopKEntry {}

impl PartialOrd for TopKEntry {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for TopKEntry {
    fn cmp(&self, other: &Self) -> Ordering {
        other
            .score
            .total_cmp(&self.score)
            .then_with(|| self.idx.cmp(&other.idx))
    }
}

impl CardVectorIndex {
    #[allow(clippy::too_many_arguments)]
    pub fn from_owned(
        provider: String,
        model: String,
        query_prefix: String,
        dim: usize,
        files: Vec<String>,
        digests: Vec<[u8; 32]>,
        scales: Vec<f32>,
        matrix: Vec<i8>,
    ) -> Self {
        Self {
            provider,
            model,
            query_prefix,
            dim,
            scales,
            storage: VectorStorage::Owned {
                files,
                digests,
                matrix,
            },
        }
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.scales.len()
    }

    #[allow(dead_code)]
    #[inline]
    pub fn is_empty(&self) -> bool {
        self.scales.is_empty()
    }

    #[inline]
    pub fn file_str(&self, idx: usize) -> &str {
        match &self.storage {
            VectorStorage::Owned { files, .. } => &files[idx],
            VectorStorage::Mapped {
                mmap, file_spans, ..
            } => {
                let (off, len) = file_spans[idx];
                std::str::from_utf8(&mmap[off..off + len as usize]).unwrap_or("")
            }
        }
    }

    #[inline]
    pub fn digest(&self, idx: usize) -> [u8; 32] {
        match &self.storage {
            VectorStorage::Owned { digests, .. } => digests[idx],
            VectorStorage::Mapped {
                mmap, file_spans, ..
            } => {
                let (off, len) = file_spans[idx];
                let d_off = off + len as usize;
                mmap[d_off..d_off + 32].try_into().unwrap()
            }
        }
    }

    #[inline]
    pub fn scale(&self, idx: usize) -> f32 {
        self.scales[idx]
    }

    #[inline]
    pub fn matrix(&self) -> &[i8] {
        match &self.storage {
            VectorStorage::Owned { matrix, .. } => matrix.as_slice(),
            VectorStorage::Mapped {
                mmap,
                matrix_off,
                matrix_len,
                ..
            } => {
                let bytes = &mmap[*matrix_off..*matrix_off + *matrix_len];
                // SAFETY: `i8` and `u8` have identical size (1) and alignment (1),
                // and every bit pattern is a valid `i8`.
                unsafe { std::slice::from_raw_parts(bytes.as_ptr() as *const i8, bytes.len()) }
            }
        }
    }

    #[inline]
    pub fn row(&self, idx: usize) -> &[i8] {
        let start = idx * self.dim;
        &self.matrix()[start..start + self.dim]
    }

    /// A row cut to its first `dim` numbers, with the scale that makes it unit length again.
    pub fn cut_row(&self, idx: usize, dim: usize) -> (f32, &[i8]) {
        let row = self.row(idx);
        if dim >= row.len() {
            return (self.scale(idx), row);
        }
        let cut = &row[..dim];
        let norm_sq: f64 = cut.iter().map(|&x| f64::from(x) * f64::from(x)).sum();
        let scale = if norm_sq > 0.0 { (1.0 / norm_sq.sqrt()) as f32 } else { 0.0 };
        (scale, cut)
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

    fn parse_header_slice(bytes: &[u8]) -> io::Result<(VectorHeader, usize)> {
        if bytes.len() < HEADER_LEN {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "truncated cards.vec header",
            ));
        }
        let hdr = &bytes[..HEADER_LEN];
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
        let mut pos = HEADER_LEN;
        let strings_end = pos + model_len + provider_len + query_prefix_len;
        if strings_end > bytes.len() {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "truncated cards.vec header strings",
            ));
        }
        let model = std::str::from_utf8(&bytes[pos..pos + model_len])
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid model utf8"))?
            .to_string();
        pos += model_len;

        let provider = if provider_len > 0 {
            let p = std::str::from_utf8(&bytes[pos..pos + provider_len])
                .map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "invalid provider utf8"))?
                .to_string();
            pos += provider_len;
            p
        } else {
            EmbedProvider::detect(None, "", &model).as_str().to_string()
        };

        let query_prefix = if query_prefix_len > 0 {
            let q = std::str::from_utf8(&bytes[pos..pos + query_prefix_len])
                .map_err(|_| {
                    io::Error::new(io::ErrorKind::InvalidData, "invalid query_prefix utf8")
                })?
                .to_string();
            pos += query_prefix_len;
            q
        } else {
            String::new()
        };

        Ok((
            VectorHeader {
                provider,
                model,
                query_prefix,
                dim,
                count,
            },
            pos,
        ))
    }

    /// Zero-copy `mmap` loader for `cards.vec`.
    /// Indexes filename byte spans and scales in a single linear pass with zero per-card heap
    /// allocations and slices the quantized `i8` matrix directly from the OS page cache.
    pub fn load(path: &Path) -> io::Result<Option<Self>> {
        if !path.exists() {
            return Ok(None);
        }
        let f = File::open(path)?;
        // SAFETY: `cards.vec` is only ever updated via atomic write-to-temp + fsync + rename
        // (`save_parts_atomic`), never truncated or mutated in place.
        let mmap = unsafe { Mmap::map(&f)? };
        let _ = mmap.advise(Advice::Sequential);
        let bytes = &mmap[..];
        let (
            VectorHeader {
                provider,
                model,
                query_prefix,
                dim,
                count,
            },
            mut pos,
        ) = Self::parse_header_slice(bytes)?;

        let mut file_spans: Vec<(usize, u32)> = Vec::with_capacity(count);
        let mut scales: Vec<f32> = Vec::with_capacity(count);
        for _ in 0..count {
            if pos + 4 > bytes.len() {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "truncated cards.vec entry",
                ));
            }
            let flen = u32::from_le_bytes(bytes[pos..pos + 4].try_into().unwrap()) as usize;
            pos += 4;
            let tail = flen.checked_add(36).ok_or_else(|| {
                io::Error::new(io::ErrorKind::InvalidData, "cards.vec file length overflow")
            })?;
            if pos.checked_add(tail).is_none_or(|end| end > bytes.len()) {
                return Err(io::Error::new(
                    io::ErrorKind::UnexpectedEof,
                    "truncated cards.vec entry",
                ));
            }
            if std::str::from_utf8(&bytes[pos..pos + flen]).is_err() {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid file utf8"));
            }
            file_spans.push((pos, flen as u32));
            pos += flen + 32; // digest stays in mmap; read on demand by embed_cards
            let scale = f32::from_le_bytes(bytes[pos..pos + 4].try_into().unwrap());
            pos += 4;
            scales.push(scale);
        }

        let matrix_len = count.checked_mul(dim).ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidData, "cards.vec matrix size overflow")
        })?;
        if pos
            .checked_add(matrix_len)
            .is_none_or(|end| end > bytes.len())
        {
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "truncated cards.vec matrix",
            ));
        }

        Ok(Some(Self {
            provider,
            model,
            query_prefix,
            dim,
            scales,
            storage: VectorStorage::Mapped {
                mmap,
                file_spans,
                matrix_off: pos,
                matrix_len,
            },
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
            // SAFETY: `i8` and `u8` share size 1 and alignment 1 with identical bit representations.
            let raw_matrix =
                unsafe { std::slice::from_raw_parts(matrix.as_ptr() as *const u8, matrix.len()) };
            w.write_all(raw_matrix)?;
            w.flush()?;
            w.get_ref().sync_all()?;
        }
        fs::rename(&tmp, path)?;
        Ok(())
    }

    pub fn save_atomic(&self, path: &Path) -> io::Result<()> {
        match &self.storage {
            VectorStorage::Owned {
                files,
                digests,
                matrix,
            } => Self::save_parts_atomic(
                path,
                &self.provider,
                &self.model,
                &self.query_prefix,
                self.dim,
                files,
                digests,
                &self.scales,
                matrix,
            ),
            VectorStorage::Mapped { .. } => {
                let n = self.len();
                let files: Vec<String> = (0..n).map(|i| self.file_str(i).to_string()).collect();
                let digests: Vec<[u8; 32]> = (0..n).map(|i| self.digest(i)).collect();
                Self::save_parts_atomic(
                    path,
                    &self.provider,
                    &self.model,
                    &self.query_prefix,
                    self.dim,
                    &files,
                    &digests,
                    &self.scales,
                    self.matrix(),
                )
            }
        }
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

    /// Exact parallel cosine top-K search over eligible quantized cards using runtime-dispatched
    /// SIMD kernels (AVX-VNNI `vpdpbusd`, AVX2, ARM64 NEON/dotprod, or scalar) and a
    /// bounded per-thread min-heap. Supports Matryoshka query truncation when
    /// `query_vec.len() > self.dim`.
    pub fn search(
        &self,
        query_vec: &[f32],
        top_k: usize,
        filter: Option<&FileFilter>,
    ) -> Vec<(String, f32)> {
        if matches!(filter, Some(FileFilter::Allow(files)) if files.is_empty()) {
            return Vec::new();
        }
        let n = self.len();
        if n == 0 || top_k == 0 || self.dim == 0 || query_vec.len() < self.dim {
            return Vec::new();
        }
        let (q_scale, q_i8) = quantize_normalized(&query_vec[..self.dim]);
        if q_scale == 0.0 {
            return Vec::new();
        }
        let dim = self.dim;
        let kernel = DotKernel::detect();
        let q_bias_sub = vnni_query_bias(&q_i8);
        let max_threads = std::env::var("HOV_VEC_THREADS")
            .ok()
            .and_then(|v| v.parse::<usize>().ok())
            .unwrap_or_else(|| {
                std::thread::available_parallelism()
                    .map(|p| p.get())
                    .unwrap_or(4)
                    .clamp(1, 16)
            })
            .max(1);
        let threads = max_threads.min(n.saturating_mul(dim).div_ceil(4 << 20).max(1));

        let qref = q_i8.as_slice();
        let chunk_size = n.div_ceil(threads);
        let partials: Vec<Vec<TopKEntry>> = if threads == 1 {
            vec![scan_range_topk(
                self, filter, qref, q_scale, 0, n, top_k, kernel, q_bias_sub,
            )]
        } else {
            std::thread::scope(|s| {
                let mut handles = Vec::with_capacity(threads);
                for t in 0..threads {
                    let start = t * chunk_size;
                    if start >= n {
                        break;
                    }
                    let end = (start + chunk_size).min(n);
                    handles.push(s.spawn(move || {
                        scan_range_topk(
                            self, filter, qref, q_scale, start, end, top_k, kernel, q_bias_sub,
                        )
                    }));
                }
                handles
                    .into_iter()
                    .map(|h| h.join().unwrap_or_default())
                    .collect()
            })
        };

        let mut merged: Vec<TopKEntry> = partials.into_iter().flatten().collect();
        merged.sort_unstable_by(|a, b| {
            b.score
                .total_cmp(&a.score)
                .then_with(|| a.idx.cmp(&b.idx))
        });
        merged.truncate(top_k);
        merged
            .into_iter()
            .map(|e| (self.file_str(e.idx).to_string(), e.score))
            .collect()
    }
}

#[allow(clippy::too_many_arguments)]
fn scan_range_topk(
    index: &CardVectorIndex,
    filter: Option<&FileFilter>,
    qref: &[i8],
    q_scale: f32,
    start: usize,
    end: usize,
    top_k: usize,
    kernel: DotKernel,
    q_bias_sub: i64,
) -> Vec<TopKEntry> {
    let cap = top_k.min(end.saturating_sub(start));
    if cap == 0 {
        return Vec::new();
    }
    let mut heap: BinaryHeap<TopKEntry> = BinaryHeap::with_capacity(cap + 1);
    let mut cutoff_score = f32::NEG_INFINITY;
    let mut cutoff_idx = usize::MAX;
    let mat = index.matrix();
    let dim = index.dim;
    for (offset, &scale) in index.scales[start..end].iter().enumerate() {
        let idx = start + offset;
        // A global top-K can contain no eligible rows even when a workspace has matches.
        match filter {
            Some(FileFilter::Allow(files)) if !files.contains(index.file_str(idx)) => continue,
            Some(FileFilter::Deny(files)) if files.contains(index.file_str(idx)) => continue,
            _ => {}
        }
        let row = &mat[idx * dim..(idx + 1) * dim];
        let d = dot_i8_dispatch(row, qref, kernel, q_bias_sub);
        let sim = (d as f32) * scale * q_scale;
        if heap.len() == cap {
            if sim < cutoff_score {
                continue;
            }
            let cmp = sim.total_cmp(&cutoff_score);
            if cmp == Ordering::Less || (cmp == Ordering::Equal && idx >= cutoff_idx) {
                continue;
            }
            heap.pop();
            heap.push(TopKEntry { score: sim, idx });
            if let Some(worst) = heap.peek() {
                cutoff_score = worst.score;
                cutoff_idx = worst.idx;
            }
        } else {
            heap.push(TopKEntry { score: sim, idx });
            if heap.len() == cap {
                if let Some(worst) = heap.peek() {
                    cutoff_score = worst.score;
                    cutoff_idx = worst.idx;
                }
            }
        }
    }
    heap.into_vec()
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

/// The model name kept with the vectors: the name to ask for and, when the server says which model
/// answers to it, that one in brackets, as in `local-embed (bge-m3)`. A LiteLLM gateway says so.
/// The name alone would hide a gateway that starts serving another model under it.
pub fn model_label(asked: &str, served: Option<&str>) -> String {
    served.map_or_else(|| asked.to_string(), |s| format!("{asked} ({s})"))
}

/// The two halves of a `model_label`.
pub fn split_label(label: &str) -> (&str, Option<&str>) {
    match label.strip_suffix(')').and_then(|l| l.split_once(" (")) {
        Some((asked, served)) => (asked, Some(served)),
        None => (label, None),
    }
}

#[derive(Debug)]
pub struct Embedded {
    pub vectors: Vec<Vec<f32>>,
    /// The model behind the name asked for, when the server says.
    pub served: Option<String>,
}

/// Call either an OpenAI-compatible `/v1/embeddings` endpoint or Google Gemini
/// `embedContent` / `batchEmbedContents` with automatic HTTP 429 retry/backoff.
pub fn embed_batch(call: &EmbedCall<'_>, inputs: &[String]) -> Result<Embedded, String> {
    if inputs.is_empty() {
        return Ok(Embedded { vectors: Vec::new(), served: None });
    }
    match call.provider {
        EmbedProvider::OpenAi => embed_openai(call, inputs),
        EmbedProvider::Gemini => embed_gemini(call, inputs).map(|vectors| Embedded { vectors, served: None }),
    }
}

fn embed_openai(call: &EmbedCall<'_>, inputs: &[String]) -> Result<Embedded, String> {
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
            .config()
            .timeout_global(Some(timeout))
            .build()
            .header("Content-Type", "application/json");
        if let Some(key) = call.api_key {
            if !key.is_empty() {
                req = req.header("Authorization", &format!("Bearer {key}"));
            }
        }
        match req.send_json(&body) {
            Ok(mut resp) => {
                // `provider/model`; the reply's own `model` field only repeats the name asked for.
                let served = resp
                    .headers()
                    .get("x-litellm-model-name")
                    .and_then(|v| v.to_str().ok())
                    .map(|v| v.split_once('/').map_or(v, |(_, model)| model).to_string());
                let mut parsed: OpenAiEmbedResp = resp
                    .body_mut()
                    .with_config()
                    .limit(RESPONSE_LIMIT)
                    .read_json()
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
                let vectors = parsed.data.into_iter().map(|d| d.embedding).collect();
                return Ok(Embedded { vectors, served });
            }
            Err(ureq::Error::StatusCode(code)) if (code == 429 || code >= 500) && attempt < call.max_retries => {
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
        .ok_or_else(|| "no Google key: set GEMINI_API_KEY or save it in ~/.config/hov-search/gemini-key".to_string())?;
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
            .config()
            .timeout_global(Some(timeout))
            .build()
            .header("Content-Type", "application/json")
            .header("x-goog-api-key", api_key);
        match req.send_json(&body) {
            Ok(mut resp) => {
                if is_single {
                    let parsed: GeminiSingleResp = resp
                        .body_mut()
                    .with_config()
                    .limit(RESPONSE_LIMIT)
                    .read_json()
                        .map_err(|e| format!("Gemini JSON parse failed: {e}"))?;
                    return Ok(vec![parsed.embedding.values]);
                }
                let parsed: GeminiBatchResp = resp
                    .body_mut()
                    .with_config()
                    .limit(RESPONSE_LIMIT)
                    .read_json()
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
            Err(ureq::Error::StatusCode(402)) => {
                return Err("Gemini HTTP 402: prepaid credits exhausted".to_string());
            }
            Err(ureq::Error::StatusCode(code)) if (code == 429 || code >= 500) && attempt < call.max_retries => {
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

    /// One HTTP exchange per entry: answer with that status and body, on its own connection.
    fn fake_server(replies: Vec<(u16, String)>) -> (String, std::thread::JoinHandle<Vec<String>>) {
        use std::io::{BufRead, BufReader, Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/v1/embeddings", listener.local_addr().unwrap());
        let handle = std::thread::spawn(move || {
            let mut heads = Vec::new();
            for (status, body) in replies {
                let (mut stream, _) = listener.accept().unwrap();
                let mut reader = BufReader::new(stream.try_clone().unwrap());
                let mut head = String::new();
                let mut length = 0;
                loop {
                    let mut line = String::new();
                    reader.read_line(&mut line).unwrap();
                    let lower = line.to_ascii_lowercase();
                    if let Some(value) = lower.strip_prefix("content-length:") {
                        length = value.trim().parse().unwrap();
                    }
                    if line == "\r\n" || line.is_empty() {
                        break;
                    }
                    head.push_str(&lower);
                }
                reader.read_exact(&mut vec![0; length]).unwrap();
                write!(
                    stream,
                    "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
                .unwrap();
                heads.push(head);
            }
            heads
        });
        (url, handle)
    }

    fn openai_call(endpoint: &str) -> EmbedCall<'_> {
        EmbedCall {
            provider: EmbedProvider::OpenAi,
            endpoint,
            model: "local-embed",
            api_key: Some("test-key"),
            task: EmbedTask::Query,
            output_dim: None,
            timeout_secs: 10,
            max_retries: 1,
        }
    }

    #[test]
    fn embed_sends_the_key_and_reads_a_body_over_ten_megabytes() {
        let padding = " ".repeat(11 * 1024 * 1024);
        let (url, server) = fake_server(vec![(200, format!("{{{padding}\"data\":[{{\"embedding\":[1.0]}}]}}"))]);
        let got = embed_batch(&openai_call(&url), &["a".to_string()]).unwrap();
        assert_eq!(got.vectors, vec![vec![1.0f32]]);
        assert!(server.join().unwrap()[0].contains("authorization: bearer test-key"));
    }

    #[test]
    fn embed_reports_a_client_error_status_without_retrying() {
        let (url, server) = fake_server(vec![(400, "{}".to_string())]);
        let err = embed_batch(&openai_call(&url), &["a".to_string()]).unwrap_err();
        assert!(err.contains("400"), "{err}");
        server.join().unwrap();
    }

    #[test]
    fn embed_retries_a_server_error() {
        let ok = r#"{"data":[{"embedding":[2.0]}]}"#.to_string();
        let (url, server) = fake_server(vec![(503, "{}".to_string()), (200, ok)]);
        let got = embed_batch(&openai_call(&url), &["a".to_string()]).unwrap();
        assert_eq!(got.vectors, vec![vec![2.0f32]]);
        assert_eq!(server.join().unwrap().len(), 2);
    }

    /// The agent is built once per process, so this runs another embed test in a child whose
    /// environment names a proxy that nothing listens on.
    #[test]
    fn embed_ignores_a_proxy_named_in_the_environment() {
        let mut child = std::process::Command::new(std::env::current_exe().unwrap());
        child.args(["--exact", "vectors::tests::embed_retries_a_server_error"]);
        for name in ["HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"] {
            child.env(name, "http://127.0.0.1:9");
        }
        let out = child.env_remove("NO_PROXY").env_remove("no_proxy").output().unwrap();
        let text = String::from_utf8_lossy(&out.stdout);
        assert!(out.status.success() && text.contains("1 passed"), "{text}");
    }

    #[test]
    fn int8_quantized_vector_v2_roundtrip_and_exact_top1() {
        let vecs = [
            ("codex/a.jsonl", [1.0f32, 0.0, 0.0, 0.0]),
            ("codex/b.jsonl", [0.0f32, 1.0, 0.0, 0.0]),
            ("codex/c.jsonl", [0.7f32, 0.7, 0.0, 0.0]),
        ];
        let mut files = Vec::new();
        let mut digests = Vec::new();
        let mut scales = Vec::new();
        let mut matrix = Vec::new();
        for (i, (name, v)) in vecs.iter().enumerate() {
            let (sc, q) = quantize_normalized(v);
            files.push((*name).to_string());
            digests.push([i as u8; 32]);
            scales.push(sc);
            matrix.extend_from_slice(&q);
        }
        let idx = CardVectorIndex::from_owned(
            "openai".to_string(),
            "local-embed".to_string(),
            DEFAULT_QUERY_INSTRUCT.to_string(),
            4,
            files,
            digests,
            scales,
            matrix,
        );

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
        assert_eq!(loaded.len(), 3);
        assert_eq!(loaded.provider, "openai");
        assert_eq!(loaded.query_prefix, DEFAULT_QUERY_INSTRUCT);
        assert_eq!(loaded.file_str(0), "codex/a.jsonl");
        assert_eq!(loaded.digest(2), [2u8; 32]);
        assert_eq!(loaded.row(1), idx.row(1));
        let hits = loaded.search(&[0.95, 0.1, 0.0, 0.0], 2, None);
        assert_eq!(hits[0].0, "codex/a.jsonl");
        assert_eq!(hits[1].0, "codex/c.jsonl");
        assert!(hits[0].1 > 0.98);
        assert_eq!(hits, idx.search(&[0.95, 0.1, 0.0, 0.0], 2, None));
        // Matryoshka query truncation: wider query vector cleanly slices to index dim (4).
        let wide_hits = loaded.search(&[0.95, 0.1, 0.0, 0.0, 9.0, -9.0, 5.0, 3.0], 2, None);
        assert_eq!(wide_hits[0].0, "codex/a.jsonl");
        assert!(wide_hits[0].1 > 0.98);
        let _ = fs::remove_file(&path);
    }

    #[test]
    fn simd_dot_i8_matches_scalar_across_dims_and_extremes() {
        let dims = [0usize, 1, 7, 15, 16, 17, 31, 32, 33, 63, 64, 95, 127, 128, 129, 255, 1024, 4096];
        let mut state: u64 = 0x9e37_79b9_7f4a_7c15;
        let mut next_i8 = || -> i8 {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (state >> 56) as i8
        };

        let mut kernels = vec![DotKernel::Scalar];
        #[cfg(target_arch = "x86_64")]
        {
            if std::is_x86_feature_detected!("avx2") {
                kernels.push(DotKernel::Avx2);
            }
            if std::is_x86_feature_detected!("avx2") && std::is_x86_feature_detected!("avxvnni") {
                kernels.push(DotKernel::AvxVnni);
            }
        }
        #[cfg(target_arch = "aarch64")]
        {
            kernels.push(DotKernel::Neon);
            if std::arch::is_aarch64_feature_detected!("dotprod") {
                kernels.push(DotKernel::NeonDot);
            }
        }

        for &dim in &dims {
            // Pattern 1: pseudorandom across full [-128, 127] range
            let a_rand: Vec<i8> = (0..dim).map(|_| next_i8()).collect();
            let b_rand: Vec<i8> = (0..dim).map(|_| next_i8()).collect();
            // Pattern 2: all -128 * -128 (maximum overflow stress)
            let a_min = vec![-128i8; dim];
            let b_min = vec![-128i8; dim];
            // Pattern 3: alternating -128 / +127 against +127 / -128
            let a_alt: Vec<i8> = (0..dim).map(|i| if i % 2 == 0 { -128 } else { 127 }).collect();
            let b_alt: Vec<i8> = (0..dim).map(|i| if i % 2 == 0 { 127 } else { -128 }).collect();

            for (a, b) in [(&a_rand, &b_rand), (&a_min, &b_min), (&a_alt, &b_alt)] {
                let expected = dot_i8_scalar(a, b);
                let bias = vnni_query_bias(b);
                for &k in &kernels {
                    let got = dot_i8_dispatch(a, b, k, bias);
                    assert_eq!(got, expected, "mismatch for dim={dim}, kernel={k:?}");
                }
            }
        }
    }

    #[test]
    fn min_heap_top_k_matches_full_sort_with_exact_ties() {
        let dim = 64usize;
        let n = 2500usize;
        let mut files = Vec::with_capacity(n);
        let mut digests = Vec::with_capacity(n);
        let mut scales = Vec::with_capacity(n);
        let mut matrix = Vec::with_capacity(n * dim);

        // Deliberately repeat identical vectors to force exact score ties across chunk boundaries.
        let bases: Vec<Vec<f32>> = (0..12)
            .map(|k| {
                (0..dim)
                    .map(|j| (((k * 31 + j * 17) % 23) as f32) - 11.0)
                    .collect()
            })
            .collect();
        for i in 0..n {
            let (sc, q) = quantize_normalized(&bases[i % bases.len()]);
            files.push(format!("codex/session-{i:04}.jsonl"));
            digests.push([0u8; 32]);
            scales.push(sc);
            matrix.extend_from_slice(&q);
        }

        let idx = CardVectorIndex::from_owned(
            "openai".to_string(),
            "tie-test".to_string(),
            String::new(),
            dim,
            files,
            digests,
            scales,
            matrix,
        );
        let query = &bases[3];
        let (q_scale, q_i8) = quantize_normalized(query);

        // Reference full scalar sort
        let mut expected_all: Vec<(f32, usize)> = (0..n)
            .map(|i| {
                let d = dot_i8_scalar(idx.row(i), &q_i8);
                ((d as f32) * idx.scale(i) * q_scale, i)
            })
            .collect();
        expected_all.sort_unstable_by(|a, b| b.0.total_cmp(&a.0).then_with(|| a.1.cmp(&b.1)));

        for top_k in [1usize, 5, 25, 200, n, n + 10] {
            let got = idx.search(query, top_k, None);
            let want: Vec<(String, f32)> = expected_all
                .iter()
                .take(top_k)
                .map(|&(sc, i)| (idx.file_str(i).to_string(), sc))
                .collect();
            assert_eq!(got, want, "top_k={top_k} mismatch");
        }

        // The first eligible card is below the old global cutoff, amid exact ties.
        let names = |rows: &[(f32, usize)]| {
            rows.iter()
                .map(|&(_, i)| idx.file_str(i).to_owned())
                .collect()
        };
        let (excluded, eligible) = expected_all.split_at(1000);
        let want: Vec<_> = eligible
            .iter()
            .take(200)
            .map(|&(sc, i)| (idx.file_str(i).to_owned(), sc))
            .collect();
        for filter in [
            FileFilter::Allow(names(eligible)),
            FileFilter::Deny(names(excluded)),
        ] {
            assert_eq!(idx.search(query, 200, Some(&filter)), want);
        }
        let empty = FileFilter::Allow(Default::default());
        assert!(idx.search(query, 200, Some(&empty)).is_empty());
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
