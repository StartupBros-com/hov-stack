//! Read-only diagnostic & health check (`hov-search doctor [--json]`).
//! Reports machine-readable checks covering archive store, `driver.sqlite3`, Tantivy backend,
//! `file_cards`, seek checkpoints, echo suppression table, and optional `cards.vec`.

use std::path::Path;

use serde::Serialize;

use crate::cards::card_status;
use crate::db::{open_readonly, DriverDb};
use crate::engine::{auto_hybrid_coverage_ok, dir_size_bytes, resolve_embed_endpoint};
use crate::index::{inspect_format, FormatCheck, IndexHandle};
use crate::vectors::CardVectorIndex;

#[derive(Debug, Clone, Serialize)]
pub struct CheckItem {
    pub name: String,
    pub status: String, // "ok" | "warn" | "error"
    pub detail: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remediation: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct DoctorReport {
    pub overall: String,
    pub index_dir: String,
    pub archive_dir: String,
    pub checks: Vec<CheckItem>,
}

pub fn run_doctor(index_dir: &Path, archive_dir: &Path) -> DoctorReport {
    let mut checks: Vec<CheckItem> = Vec::new();

    // 1. Archive store check
    let state_db = archive_dir.join("state.sqlite3");
    if state_db.exists() {
        match open_readonly(&state_db) {
            Ok(conn) => {
                let count: i64 = conn
                    .query_row("SELECT COUNT(*) FROM streams", [], |r| r.get(0))
                    .unwrap_or(-1);
                let broken: i64 = conn
                    .query_row("SELECT COUNT(*) FROM streams WHERE broken != 0", [], |r| {
                        r.get(0)
                    })
                    .unwrap_or(0);
                let store_bytes: i64 = conn
                    .query_row(
                        "SELECT COALESCE(SUM(store_bytes), 0) FROM streams",
                        [],
                        |r| r.get(0),
                    )
                    .unwrap_or(0);
                let gb = store_bytes.max(0) as f64 / (1024.0 * 1024.0 * 1024.0);
                checks.push(CheckItem {
                    name: "archive_store".to_string(),
                    status: if broken > 0 { "warn" } else { "ok" }.to_string(),
                    detail: format!(
                        "{count} streams ({broken} broken), {gb:.2} GiB on disk at {}",
                        archive_dir.display()
                    ),
                    remediation: if broken > 0 {
                        Some("Inspect broken rows in session-archive/state.sqlite3".to_string())
                    } else {
                        None
                    },
                });
            }
            Err(e) => {
                checks.push(CheckItem {
                    name: "archive_store".to_string(),
                    status: "error".to_string(),
                    detail: format!("cannot open {}: {e}", state_db.display()),
                    remediation: Some("Verify file permissions and SQLite lock state".to_string()),
                });
            }
        }
    } else {
        checks.push(CheckItem {
            name: "archive_store".to_string(),
            status: "error".to_string(),
            detail: format!("missing {}", state_db.display()),
            remediation: Some("Run session-archive capture or pass --archive-dir".to_string()),
        });
    }

    // 2. Driver DB & tables check
    let driver_path = index_dir.join("driver.sqlite3");
    let mut driver_docs: i64 = 0;
    let mut file_cards_count: i64 = 0;
    match DriverDb::open(index_dir) {
        Ok(db) => {
            match db.stats(1, 1) {
                Ok(st) => {
                    driver_docs = st.docs;
                    file_cards_count = st.file_cards;
                    let pending = index_dir.join("pending.json").exists();
                    let gb = dir_size_bytes(index_dir) as f64 / (1024.0 * 1024.0 * 1024.0);
                    checks.push(CheckItem {
                        name: "driver_db".to_string(),
                        status: if pending { "warn" } else { "ok" }.to_string(),
                        detail: format!(
                            "{} streams, {} docs, {gb:.2} GiB total index dir{}",
                            st.streams,
                            st.docs,
                            if pending { " (pending.json active)" } else { "" }
                        ),
                        remediation: if pending {
                            Some("Wait for indexer commit or run session-search index to recover pending batch".to_string())
                        } else {
                            None
                        },
                    });

                    let cs = card_status(&db.conn);
                    checks.push(CheckItem {
                        name: "file_cards".to_string(),
                        status: if cs.usable { "ok" } else { "warn" }.to_string(),
                        detail: format!(
                            "usable={}, cards={}, revision={}",
                            cs.usable, st.file_cards, cs.revision
                        ),
                        remediation: if cs.usable {
                            None
                        } else {
                            Some("Run session-search index to finish card backfill".to_string())
                        },
                    });

                    checks.push(CheckItem {
                        name: "seek_and_echo_tables".to_string(),
                        status: "ok".to_string(),
                        detail: format!(
                            "{} frame_offsets checkpoints, {} echo_blocks suppressed globally by default",
                            st.frame_offsets, st.echo_blocks
                        ),
                        remediation: None,
                    });
                }
                Err(e) => {
                    checks.push(CheckItem {
                        name: "driver_db".to_string(),
                        status: "error".to_string(),
                        detail: format!("failed to query {}: {e}", driver_path.display()),
                        remediation: Some("Inspect driver.sqlite3 schema integrity".to_string()),
                    });
                }
            }
        }
        Err(e) => {
            checks.push(CheckItem {
                name: "driver_db".to_string(),
                status: "error".to_string(),
                detail: format!("cannot open {}: {e}", driver_path.display()),
                remediation: Some("Run session-search index or pass --index-dir".to_string()),
            });
        }
    }

    // 3. Tantivy backend check
    let backend_dir = index_dir.join("backend");
    match inspect_format(&backend_dir) {
        Ok(FormatCheck::Valid) => match IndexHandle::open(&backend_dir) {
            Ok(Some(handle)) => {
                let sum = handle.summary();
                let delta = (sum.num_docs as i64 - driver_docs).abs();
                let warn = driver_docs > 0 && delta > (driver_docs / 50).max(500);
                checks.push(CheckItem {
                    name: "tantivy_backend".to_string(),
                    status: if warn { "warn" } else { "ok" }.to_string(),
                    detail: format!(
                        "format=tantivy-1, {} docs across {} segments (driver delta={})",
                        sum.num_docs, sum.num_segments, delta
                    ),
                    remediation: if warn {
                        Some("Large doc-count drift vs driver.sqlite3; check recent indexer logs".to_string())
                    } else {
                        None
                    },
                });
            }
            Ok(None) => checks.push(CheckItem {
                name: "tantivy_backend".to_string(),
                status: "warn".to_string(),
                detail: format!("empty backend at {}", backend_dir.display()),
                remediation: Some("Run session-search index to populate Tantivy".to_string()),
            }),
            Err(e) => checks.push(CheckItem {
                name: "tantivy_backend".to_string(),
                status: "error".to_string(),
                detail: format!("failed to open Tantivy backend: {e}"),
                remediation: Some("Rebuild Tantivy backend".to_string()),
            }),
        },
        Ok(FormatCheck::Empty) => checks.push(CheckItem {
            name: "tantivy_backend".to_string(),
            status: "warn".to_string(),
            detail: format!("backend directory is empty: {}", backend_dir.display()),
            remediation: Some("Run session-search index to populate Tantivy".to_string()),
        }),
        Ok(FormatCheck::Stale(msg)) => checks.push(CheckItem {
            name: "tantivy_backend".to_string(),
            status: "error".to_string(),
            detail: msg,
            remediation: Some("Rebuild backend into tantivy-1 format".to_string()),
        }),
        Err(e) => checks.push(CheckItem {
            name: "tantivy_backend".to_string(),
            status: "error".to_string(),
            detail: format!("I/O error inspecting {}: {e}", backend_dir.display()),
            remediation: None,
        }),
    }

    // 4. Optional card vector index (`cards.vec`) & embedding endpoint
    let vec_path = index_dir.join("cards.vec");
    let vinfo = CardVectorIndex::inspect(&vec_path);
    let endpoint = resolve_embed_endpoint(None);
    if vinfo.present {
        let mb = vinfo.bytes_on_disk as f64 / (1024.0 * 1024.0);
        let coverage = if file_cards_count > 0 {
            (vinfo.count as f64 / file_cards_count as f64) * 100.0
        } else {
            100.0
        };
        let auto_active = auto_hybrid_coverage_ok(vinfo.count, file_cards_count)
            && (vinfo.provider.as_deref() == Some("gemini") || endpoint.is_some());
        checks.push(CheckItem {
            name: "card_vectors".to_string(),
            status: if coverage < 90.0 { "warn" } else { "ok" }.to_string(),
            detail: format!(
                "present: {} vectors (provider={}, model={}, dim={}, instructed={}, {mb:.1} MiB, {coverage:.1}% of file_cards); embed_endpoint={}; auto_hybrid={}",
                vinfo.count,
                vinfo.provider.as_deref().unwrap_or("?"),
                vinfo.model.as_deref().unwrap_or("?"),
                vinfo.dim,
                vinfo.has_query_prefix,
                if endpoint.is_some() { "configured" } else { "unset" },
                if auto_active { "active" } else { "inactive" }
            ),
            remediation: if coverage < 90.0 {
                Some("Run `hov-search embed` to bring cards.vec up to date".to_string())
            } else {
                None
            },
        });
    } else {
        checks.push(CheckItem {
            name: "card_vectors".to_string(),
            status: "ok".to_string(),
            detail: format!(
                "optional cards.vec not built yet (lexical+cards active; embed_endpoint={})",
                if endpoint.is_some() { "configured" } else { "unset" }
            ),
            remediation: Some(
                "Optional: set HOV_EMBED_ENDPOINT and run `hov-search embed` to unlock --hybrid RRF search"
                    .to_string(),
            ),
        });
    }

    let overall = if checks.iter().any(|c| c.status == "error") {
        "error"
    } else if checks.iter().any(|c| c.status == "warn") {
        "warn"
    } else {
        "ok"
    }
    .to_string();

    DoctorReport {
        overall,
        index_dir: index_dir.display().to_string(),
        archive_dir: archive_dir.display().to_string(),
        checks,
    }
}
