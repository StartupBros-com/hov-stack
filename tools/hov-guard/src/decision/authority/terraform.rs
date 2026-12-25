//! One-use, offline comparison. No operation here dispatches an infrastructure change.
use super::{answer, now, store, validate_stream, workspace, write_reply, Result};
use rusqlite::{params, OptionalExtension, Transaction, TransactionBehavior};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs::OpenOptions;
use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;
use std::process::Command;

const USAGE: &str = "usage: hov-guard terraform review|confirm|check /grants /witness --observer /terraform_observe.py /terraform PLAN STATE INVENTORY or terraform status|revoke /grants /witness";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    generation: String,
    approval_id: Option<String>,
    review: Option<String>,
    until: Option<u64>,
}

impl Request {
    fn validate(&self, verb: &str) -> Result<()> {
        validate_stream(&self.generation)?;
        if let Some(id) = &self.approval_id {
            validate_stream(id)?;
        }
        if self.approval_id.is_some() != (verb != "review")
            || self.review.is_some() != (verb == "confirm")
            || self.until.is_some() != (verb == "confirm")
        {
            return Err("wrong fields for Terraform request".into());
        }
        Ok(())
    }
}

fn observe(args: &[String]) -> Result<Value> {
    let [flag, script, terraform, inputs @ ..] = args else {
        return Err(USAGE.into());
    };
    if flag != "--observer"
        || !Path::new(script).is_absolute()
        || !Path::new(terraform).is_absolute()
        || inputs.len() != 3
    {
        return Err(USAGE.into());
    }
    // The harness selects both executables. Never take either from the request.
    let child = Command::new("/usr/bin/python3")
        .arg("-IB")
        .args(&args[1..])
        .env_clear()
        .output()?;
    if !child.status.success() {
        return Ok(answer("unobserved"));
    }
    Ok(serde_json::from_slice(&child.stdout).map_err(|_| "invalid Terraform observation")?)
}

fn digest(path: &str) -> Option<String> {
    const LIMIT: u64 = 4 * 1024 * 1024;
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    if !file.metadata().ok()?.is_file() {
        return None;
    }
    let mut hash = Sha256::new();
    let mut input = file.take(LIMIT + 1);
    let mut buffer = [0u8; 8192];
    let mut n = 0u64;
    loop {
        match input.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => {
                hash.update(&buffer[..read]);
                n += read as u64;
            }
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => (),
            Err(_) => return None,
        }
    }
    (n > 0 && n <= LIMIT).then(|| crate::decision::hex(&hash.finalize()))
}

fn decide(
    tx: &Transaction<'_>,
    verb: &str,
    request: Request,
    observation: Option<Value>,
    args: &[String],
) -> Result<Value> {
    let (store, synced) = store::load(tx)?;
    if !synced {
        return Ok(answer("restore_required"));
    }
    if request.generation != store.generation {
        return Ok(answer("stale_generation"));
    }
    let mut review = String::new();
    if let Some(obs) = observation {
        match obs["outcome"].as_str() {
            Some("reviewable") => (),
            Some(
                outcome @ ("state_changed" | "unknown" | "protected" | "unsupported" | "no_changes"
                | "unobserved" | "scope_changed"),
            ) => return Ok(answer(outcome)),
            _ => return Err("invalid observation".into()),
        }
        // Rendering can race a peer or wait behind another writer. Re-read all
        // three inputs after acquiring the lock, before consuming any approval.
        for (path, key) in args[3..]
            .iter()
            .zip(["plan_sha256", "state_sha256", "inventory_sha256"])
        {
            let Some(hash) = digest(path) else {
                return Ok(answer("unobserved"));
            };
            if obs[key] != hash {
                return Ok(answer("inputs_changed"));
            }
        }
        let here = workspace().ok_or("cannot identify workspace")?;
        let scope = serde_json::to_vec(&("terraform-review-v1", &store.generation, here, &obs))?;
        review = crate::decision::hex(&Sha256::digest(scope));
        if verb == "review" {
            let mut reply = answer("reviewable");
            reply["review"] = json!(review);
            reply["observation"] = obs;
            return Ok(reply);
        }
    }
    let id = request.approval_id.ok_or("missing approval id")?;
    if verb == "confirm" {
        if request.review.as_ref() != Some(&review) {
            return Ok(answer("scope_changed"));
        }
        let until = request.until.ok_or("missing expiry")?;
        if until <= now()? {
            return Ok(answer("expired"));
        }
        if !store.consume(&id)? {
            return Ok(answer("duplicate_approval"));
        }
        tx.execute_batch(
            "CREATE TABLE IF NOT EXISTS main.terraform_reviews (
            approval TEXT PRIMARY KEY, generation TEXT NOT NULL, review TEXT NOT NULL,
            expiry INTEGER NOT NULL, phase TEXT NOT NULL) WITHOUT ROWID;",
        )?;
        tx.execute(
            "INSERT INTO main.terraform_reviews VALUES(?,?,?,?,'ready')",
            params![id, store.generation, review, i64::try_from(until)?],
        )?;
        store.advance()?;
        return Ok(answer("confirmed"));
    }
    if !tx.table_exists(Some("main"), "terraform_reviews")? {
        return Ok(answer("no_grant"));
    }
    let entry: Option<(String, i64, String)> = tx.query_row(
        "SELECT review,expiry,phase FROM main.terraform_reviews WHERE approval=? AND generation=?",
        params![id, store.generation],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    ).optional()?;
    let Some((expected, until, phase)) = entry else {
        return Ok(answer("no_grant"));
    };
    if phase != "ready" {
        return Ok(answer(&phase));
    }
    let (next, outcome) = match verb {
        "revoke" => ("revoked", "revoked"),
        _ if u64::try_from(until)? <= now()? => return Ok(answer("expired")),
        "status" => return Ok(answer("ready")),
        "check" if expected == review => ("spent", "matched_once"),
        "check" => return Ok(answer("scope_changed")),
        _ => return Err(USAGE.into()),
    };
    if tx.execute(
        "UPDATE main.terraform_reviews SET phase=? WHERE approval=? AND phase='ready'",
        params![next, id],
    )? != 1
    {
        return Err("approval transition failed".into());
    }
    store.advance()?;
    let mut reply = answer(outcome);
    reply["review"] = json!(expected);
    Ok(reply)
}

pub(in crate::decision) fn run(args: &[String]) -> Result<()> {
    let [verb, db, witness, opts @ ..] = args else {
        return Err(USAGE.into());
    };
    let verb = verb.as_str();
    let input = super::super::read_object("terraform")?;
    let request: Request =
        serde_json::from_slice(&input).map_err(|_| "invalid Terraform request")?;
    request.validate(verb)?;
    let observation = match verb {
        "review" | "confirm" | "check" => Some(observe(opts)?),
        "status" | "revoke" if opts.is_empty() => None,
        _ => return Err(USAGE.into()),
    };
    let mut conn = store::open(Path::new(db), Path::new(witness), false)?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let before = tx.total_changes();
    let reply = decide(&tx, verb, request, observation, opts)?;
    if tx.total_changes() == before {
        tx.rollback()?;
    } else {
        tx.commit()?;
    }
    write_reply(&reply)
}
