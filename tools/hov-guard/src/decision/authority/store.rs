//! Main contains the grants. Both databases retain the used approval IDs,
//! lineage, generation and most recent commit nonce. Never copy them back
//! together: no local scheme can detect a consistent rollback of both files.
use super::{answer, nonce, transition, validate_stream, Entry, Request, Result};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, Transaction};
use serde_json::{json, Value};
use std::fs::{self, OpenOptions};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;
use std::time::Duration;

fn create_pair(db: &Path, witness: &Path) -> Result<()> {
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true).mode(0o600);
    let first = opts.open(db)?;
    if let Err(err) = opts.open(witness) {
        // Trusted private directories only. Never unwind an existing, populated
        // or replaced database, even when the second create fails.
        let ours = first.metadata()?;
        let current = fs::symlink_metadata(db)?;
        if current.dev() == ours.dev()
            && current.ino() == ours.ino()
            && current.len() == 0
            && current.nlink() == 1
        {
            fs::remove_file(db)?;
        }
        return Err(err.into());
    }
    Ok(())
}

pub(super) fn open(db: &Path, witness: &Path, init: bool) -> Result<Connection> {
    if !db.is_absolute() || !witness.is_absolute() || db == witness {
        return Err("expected two distinct absolute authority paths".into());
    }
    if init {
        create_pair(db, witness)?;
    }
    for path in [db, witness] {
        let stat = fs::symlink_metadata(path)?;
        if !stat.is_file() || stat.nlink() != 1 || stat.mode() & 0o077 != 0 {
            return Err("expected private regular authority files".into());
        }
    }
    let a = fs::metadata(db)?;
    let b = fs::metadata(witness)?;
    if a.dev() == b.dev() && a.ino() == b.ino() {
        return Err("same authority file".into());
    }
    let conn = Connection::open_with_flags(
        db,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    conn.busy_timeout(Duration::from_secs(5))?;
    conn.execute_batch("PRAGMA trusted_schema=OFF;")?;
    conn.execute(
        "ATTACH DATABASE ?1 AS witness",
        [witness.to_str().ok_or("invalid witness path")?],
    )?;
    // WAL does not provide atomic commit across attached databases. Use
    // SQLite's rollback journals and super-journal, not two independent commits.
    for schema in ["main", "witness"] {
        let mode: String =
            conn.query_row(&format!("PRAGMA {schema}.journal_mode"), [], |r| r.get(0))?;
        if mode != "delete" {
            return Err("expected DELETE journal mode".into());
        }
        conn.execute_batch(&format!("PRAGMA {schema}.synchronous=EXTRA;"))?;
    }
    Ok(conn)
}

fn initialize(tx: &Transaction<'_>) -> Result<()> {
    tx.execute_batch(
        "
        CREATE TABLE main.used (approval_id TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE witness.used (approval_id TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE main.grants (
            generation TEXT NOT NULL, grant_id TEXT NOT NULL, entry TEXT NOT NULL,
            PRIMARY KEY(generation, grant_id)
        ) WITHOUT ROWID;
        CREATE TABLE main.head (singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            lineage TEXT NOT NULL, generation TEXT NOT NULL, stamp TEXT NOT NULL);
        CREATE TABLE witness.anchor (singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            lineage TEXT NOT NULL, generation TEXT NOT NULL, stamp TEXT NOT NULL);
    ",
    )?;
    tx.execute(
        "INSERT INTO main.head VALUES(1,?,?,?)",
        params![nonce()?, nonce()?, nonce()?],
    )?;
    tx.execute("INSERT INTO witness.anchor SELECT * FROM main.head", [])?;
    Ok(())
}

pub(super) struct Store<'a> {
    tx: &'a Transaction<'a>,
    pub(super) generation: String,
}

impl Store<'_> {
    pub(super) fn lookup(&self, key: &str) -> Result<Option<Entry>> {
        let row: Option<String> = self
            .tx
            .query_row(
                "SELECT entry FROM main.grants WHERE generation=? AND grant_id=?",
                params![self.generation, key],
                |r| r.get(0),
            )
            .optional()?;
        Ok(row.as_deref().map(serde_json::from_str).transpose()?)
    }

    // Grant IDs are local to a generation. A source approval is single-use
    // across the whole lineage, even if two importers choose different IDs.
    pub(super) fn consume(&self, id: &str) -> Result<bool> {
        let used: bool = self.tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM main.used WHERE approval_id=?1)
                 OR EXISTS(SELECT 1 FROM witness.used WHERE approval_id=?1)",
            [id],
            |r| r.get(0),
        )?;
        if used {
            return Ok(false);
        }
        for sql in [
            "INSERT INTO main.used VALUES(?)",
            "INSERT INTO witness.used VALUES(?)",
        ] {
            if self.tx.execute(sql, [id])? != 1 {
                return Err("approval not recorded".into());
            }
        }
        Ok(true)
    }

    pub(super) fn save(&self, key: &str, entry: &Entry) -> Result<()> {
        if self.tx.execute(
            "INSERT INTO main.grants VALUES(?,?,?)
            ON CONFLICT(generation,grant_id) DO UPDATE SET entry=excluded.entry",
            params![self.generation, key, serde_json::to_string(entry)?],
        )? != 1
        {
            return Err("grant not recorded".into());
        }
        self.advance()
    }

    pub(super) fn advance(&self) -> Result<()> {
        let stamp = nonce()?;
        for table in ["main.head", "witness.anchor"] {
            if self.tx.execute(
                &format!("UPDATE {table} SET generation=?,stamp=? WHERE singleton=1"),
                params![self.generation, stamp],
            )? != 1
            {
                return Err("missing authority head".into());
            }
        }
        Ok(())
    }
}

pub(super) fn load<'a>(tx: &'a Transaction<'_>) -> Result<(Store<'a>, bool)> {
    let (generation, synced): (String, bool) = tx.query_row(
        "SELECT w.generation, w.generation = h.generation AND w.stamp = h.stamp
         FROM main.head h JOIN witness.anchor w ON w.lineage=h.lineage
         WHERE w.singleton=1 AND h.singleton=1",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    validate_stream(&generation)?;
    Ok((Store { tx, generation }, synced))
}

pub(super) fn execute(
    tx: &Transaction<'_>,
    verb: &str,
    req: Option<Request>,
    observed: bool,
) -> Result<Value> {
    if verb == "init" {
        initialize(tx)?;
    }
    let (mut store, synced) = load(tx)?;
    let Some(req) = req else {
        let mut reply = answer(if synced {
            "current"
        } else {
            "restore_required"
        });
        reply["generation"] = json!(store.generation);
        return Ok(reply);
    };
    if !synced && verb != "rotate" {
        return Ok(answer("restore_required"));
    }
    if req.generation != store.generation {
        return Ok(answer("stale_generation"));
    }
    if verb == "rotate" {
        // Recover denials from either side, never grants. A subsequent restore
        // of the other file must not forget a previously consumed approval.
        tx.execute_batch(
            "INSERT OR IGNORE INTO witness.used SELECT * FROM main.used;
             INSERT OR IGNORE INTO main.used SELECT * FROM witness.used;",
        )?;
        store.generation = nonce()?;
        store.advance()?;
        let mut reply = answer("rotated");
        reply["generation"] = json!(store.generation);
        return Ok(reply);
    }
    transition(&mut store, verb, req, observed)
}
