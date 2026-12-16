//! One managed document per authority generation. A revision is the publication,
//! not a promise to replace a pathname after the transaction releases its lock.
use super::{answer, nonce, now, store, validate_stream, workspace, Result};
use crate::Policy;
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use serde::Deserialize;
use serde_json::{json, Value};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process::Command;

const USAGE: &str = "usage: hov-guard modify seed|head|read|propose|prepare|status|confirm|apply|revoke /absolute/grants /absolute/witness";

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS main.revisions (
    seq INTEGER PRIMARY KEY, generation TEXT NOT NULL, revision TEXT UNIQUE NOT NULL,
    workspace TEXT NOT NULL, validator TEXT NOT NULL, body TEXT NOT NULL,
    proposal TEXT, approval TEXT, UNIQUE(generation,proposal));
CREATE INDEX IF NOT EXISTS main.latest ON revisions(generation,seq);
CREATE TABLE IF NOT EXISTS main.proposals (
    generation TEXT NOT NULL, proposal TEXT NOT NULL, base TEXT NOT NULL, body TEXT,
    PRIMARY KEY(generation,proposal)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS main.plans (
    plan TEXT PRIMARY KEY, generation TEXT NOT NULL, proposal TEXT NOT NULL,
    parent TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(generation,proposal,parent)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS main.permits (
    approval TEXT PRIMARY KEY, plan TEXT NOT NULL, expiry INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    generation: String,
    proposal: Option<String>,
    base: Option<String>,
    text: Option<String>,
    validator: Option<String>,
    plan: Option<String>,
    approval_id: Option<String>,
    until: Option<u64>,
    policy: Option<Policy>,
}

impl Request {
    fn validate(&self, verb: &str) -> Result<()> {
        validate_stream(&self.generation)?;
        for id in [&self.proposal, &self.base, &self.plan, &self.approval_id]
            .into_iter()
            .flatten()
        {
            validate_stream(id)?;
        }
        let permit = matches!(verb, "confirm" | "apply" | "revoke");
        if self.proposal.is_some() != matches!(verb, "read" | "propose" | "prepare" | "status")
            || self.base.is_some() != (verb == "propose")
            || self.text.is_some() != matches!(verb, "seed" | "propose")
            || self.validator.is_some() != (verb == "seed")
            || self.plan.is_some() != permit
            || self.approval_id.is_some() != permit
            || self.until.is_some() != (verb == "confirm")
            || self.policy.is_some() != (verb == "apply")
        {
            return Err("wrong fields for modification".into());
        }
        Ok(())
    }
}

fn text_ok(text: &str) -> bool {
    !text.is_empty() && text.len() <= 8192 && !text.contains('\0')
}

fn valid(validator: &str, body: &str) -> bool {
    if !text_ok(body) {
        return false;
    }
    match validator {
        "text" => true,
        "limits" => {
            let Some((default, ceiling)) = body
                .strip_prefix("default=")
                .and_then(|s| s.strip_suffix('\n'))
                .and_then(|s| s.split_once("\nunit=jobs\nmode=batch\nceiling="))
            else {
                return false;
            };
            matches!((default.parse::<u32>(), ceiling.parse::<u32>()), (Ok(d), Ok(c)) if d <= c)
        }
        _ => false,
    }
}

struct Head {
    revision: String,
    workspace: String,
    validator: String,
    body: String,
}

fn head(tx: &Transaction<'_>, generation: &str) -> Result<Option<Head>> {
    Ok(tx
        .query_row(
            "SELECT revision,workspace,validator,body FROM main.revisions
        WHERE generation=? ORDER BY seq DESC LIMIT 1",
            [generation],
            |r| {
                Ok(Head {
                    revision: r.get(0)?,
                    workspace: r.get(1)?,
                    validator: r.get(2)?,
                    body: r.get(3)?,
                })
            },
        )
        .optional()?)
}

struct Snapshot {
    current: Head,
    base: String,
    original: String,
    candidate: String,
}

impl Snapshot {
    fn merge(&self) -> Result<Option<String>> {
        if self.base == self.current.revision {
            return Ok(Some(self.candidate.clone()));
        }
        let dir = tempfile::Builder::new()
            .permissions(fs::Permissions::from_mode(0o700))
            .tempdir_in("/tmp")?;
        for (name, text) in [
            ("head", &self.current.body),
            ("base", &self.original),
            ("candidate", &self.candidate),
        ] {
            fs::write(dir.path().join(name), text)?;
        }
        let out = Command::new("/usr/bin/git")
            .env_clear()
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CEILING_DIRECTORIES", "/tmp")
            .current_dir(dir.path())
            .args(["merge-file", "--stdout", "head", "base", "candidate"])
            .output()?;
        match out.status.code() {
            Some(0) if out.stderr.is_empty() => Ok(Some(String::from_utf8(out.stdout)?)),
            Some(1..=127)
                if out.stdout.starts_with(b"<<<<<<< ")
                    || out.stdout.windows(9).any(|part| part == b"\n<<<<<<< ") =>
            {
                Ok(None)
            }
            _ => Err("git merge-file failed".into()),
        }
    }
}

fn seed(tx: &Transaction<'_>, req: &Request, workspace: &str) -> Result<Value> {
    let validator = req.validator.as_deref().ok_or(USAGE)?;
    let body = req.text.as_deref().ok_or(USAGE)?;
    if !valid(validator, body) {
        return Ok(answer("invalid_result"));
    }
    tx.execute_batch(SCHEMA)?;
    if head(tx, &req.generation)?.is_some() {
        return Ok(answer("occupied"));
    }
    let rev = nonce()?;
    tx.execute("INSERT INTO main.revisions(generation,revision,workspace,validator,body) VALUES(?,?,?,?,?)",
        params![req.generation,rev,workspace,validator,body])?;
    let mut reply = answer("seeded");
    reply["revision"] = json!(rev);
    Ok(reply)
}

// A NULL candidate reserves the proposal's base before the editor sees its text.
// Replaying a lost read reply must return the same bytes, not today's head.
fn read(tx: &Transaction<'_>, req: &Request, current: &Head) -> Result<Value> {
    tx.execute(
        "INSERT INTO main.proposals(generation,proposal,base) VALUES(?,?,?)
         ON CONFLICT(generation,proposal) DO NOTHING",
        params![req.generation, req.proposal, current.revision],
    )?;
    let (base, body): (String, String) = tx.query_row(
        "SELECT p.base,r.body FROM main.proposals p JOIN main.revisions r
         ON r.generation=p.generation AND r.revision=p.base WHERE p.generation=? AND p.proposal=?",
        params![req.generation, req.proposal],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    let mut reply = answer("snapshot");
    reply["revision"] = json!(base);
    reply["text"] = json!(body);
    reply["validator"] = json!(current.validator);
    Ok(reply)
}

fn propose(tx: &Transaction<'_>, req: &Request) -> Result<Value> {
    let text = req.text.as_deref().ok_or(USAGE)?;
    if !text_ok(text) {
        return Ok(answer("invalid_text"));
    }
    let known: bool = tx.query_row(
        "SELECT EXISTS(SELECT 1 FROM main.revisions WHERE generation=? AND revision=?)",
        params![req.generation, req.base],
        |r| r.get(0),
    )?;
    if !known {
        return Ok(answer("unknown_base"));
    }
    let submitted = tx.execute(
        "UPDATE main.proposals SET body=?
         WHERE generation=? AND proposal=? AND base=? AND body IS NULL",
        params![text, req.generation, req.proposal, req.base],
    )?;
    if submitted == 1 {
        return Ok(answer("proposed"));
    }
    let filled: Option<bool> = tx
        .query_row(
            "SELECT body IS NOT NULL FROM main.proposals WHERE generation=? AND proposal=?",
            params![req.generation, req.proposal],
            |r| r.get(0),
        )
        .optional()?;
    Ok(answer(match filled {
        None => "read_required",
        Some(false) => "base_mismatch",
        Some(true) => "duplicate_proposal",
    }))
}

fn status(tx: &Transaction<'_>, req: &Request) -> Result<Value> {
    let sql = "SELECT p.base,p.body,r.revision,r.approval,r.body FROM main.proposals p
        LEFT JOIN main.revisions r USING(generation,proposal)
        WHERE p.generation=? AND p.proposal=? AND p.body IS NOT NULL";
    let row = tx
        .query_row(sql, params![req.generation, req.proposal], |r| {
            let revision: Option<String> = r.get(2)?;
            let mut reply = answer(if revision.is_some() {
                "applied"
            } else {
                "pending"
            });
            reply["base"] = json!(r.get::<_, String>(0)?);
            reply["text"] = json!(r.get::<_, String>(1)?);
            if let Some(rev) = revision {
                reply["revision"] = json!(rev);
                reply["approval_id"] = json!(r.get::<_, String>(3)?);
                reply["published_text"] = json!(r.get::<_, String>(4)?);
            }
            Ok(reply)
        })
        .optional()?;
    Ok(row.unwrap_or_else(|| answer("no_proposal")))
}

fn applied_approval(
    tx: &Transaction<'_>,
    generation: &str,
    proposal: &str,
) -> Result<Option<String>> {
    Ok(tx
        .query_row(
            "SELECT approval FROM main.revisions WHERE generation=? AND proposal=?",
            params![generation, proposal],
            |r| r.get(0),
        )
        .optional()?)
}

fn authorize(
    tx: &Transaction<'_>,
    store: &store::Store<'_>,
    req: &Request,
    verb: &str,
    current: &Head,
) -> Result<Value> {
    let approval = req.approval_id.as_deref().ok_or(USAGE)?;
    let Some((proposal, parent, body)) = tx
        .query_row(
            "SELECT proposal,parent,body FROM main.plans WHERE generation=? AND plan=?",
            params![req.generation, req.plan],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )
        .optional()?
    else {
        return Ok(answer("no_plan"));
    };
    let applied = applied_approval(tx, &req.generation, &proposal)?;
    if verb == "confirm" {
        if applied.is_some() {
            return Ok(answer("already_applied"));
        }
        if current.revision != parent {
            return Ok(answer("stale_head"));
        }
        let expiry = req.until.ok_or(USAGE)?;
        if expiry <= now()? {
            return Ok(answer("expired"));
        }
        if !store.consume(approval)? {
            return Ok(answer("duplicate_approval"));
        }
        tx.execute(
            "INSERT INTO main.permits(approval,plan,expiry) VALUES(?,?,?)",
            params![approval, req.plan, i64::try_from(expiry)?],
        )?;
        return Ok(answer("confirmed"));
    }
    let Some((expiry, revoked)) = tx
        .query_row(
            "SELECT expiry,revoked FROM main.permits WHERE approval=? AND plan=?",
            params![approval, req.plan],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, bool>(1)?)),
        )
        .optional()?
    else {
        return Ok(answer("no_grant"));
    };
    if revoked {
        return Ok(answer("revoked"));
    }
    if verb == "revoke" {
        if applied.as_deref() == Some(approval) {
            return Ok(answer("too_late"));
        }
        tx.execute(
            "UPDATE main.permits SET revoked=1 WHERE approval=?",
            [approval],
        )?;
        return Ok(answer("revoked"));
    }
    if let Some(winner) = applied {
        return Ok(answer(if winner == approval {
            "already_applied"
        } else {
            "proposal_spent"
        }));
    }
    if current.revision != parent {
        return Ok(answer("stale_head"));
    }
    match req.policy.as_ref().ok_or(USAGE)? {
        Policy::Blocked => return Ok(answer("policy_blocked")),
        Policy::Unknown => return Ok(answer("policy_unknown")),
        Policy::Clear => (),
    }
    if !valid(&current.validator, &body) {
        return Ok(answer("invalid_result"));
    }
    let rev = nonce()?;
    if now()? >= u64::try_from(expiry)? {
        return Ok(answer("expired"));
    }
    // BEGIN IMMEDIATE serializes revocation, head comparison and publication.
    tx.execute(
        "INSERT INTO main.revisions(generation,revision,workspace,validator,body,proposal,approval)
        VALUES(?,?,?,?,?,?,?)",
        params![
            req.generation,
            rev,
            current.workspace,
            current.validator,
            body,
            proposal,
            approval
        ],
    )?;
    let mut reply = answer("applied");
    reply["revision"] = json!(rev);
    Ok(reply)
}

fn finish(tx: Transaction<'_>, changed: bool) -> Result<()> {
    if changed {
        let (store, synced) = store::load(&tx)?;
        if !synced {
            return Err("authority changed during edit".into());
        }
        store.advance()?;
        tx.commit()?;
    } else {
        tx.rollback()?;
    }
    Ok(())
}

fn prepared(plan: String, parent: &str, body: String) -> Value {
    let mut reply = answer("prepared");
    reply["plan"] = json!(plan);
    reply["parent"] = json!(parent);
    reply["text"] = json!(body);
    reply
}

fn execute(conn: &mut Connection, verb: &str, req: &Request) -> Result<Value> {
    let behavior = if matches!(verb, "head" | "status" | "prepare") {
        TransactionBehavior::Deferred
    } else {
        TransactionBehavior::Immediate
    };
    let tx = conn.transaction_with_behavior(behavior)?;
    let (store, synced) = store::load(&tx)?;
    if !synced {
        return Ok(answer("restore_required"));
    }
    if store.generation != req.generation {
        return Ok(answer("stale_generation"));
    }
    let cwd = serde_json::to_string(&workspace().ok_or("unknown workspace")?)?;
    let before = tx.total_changes();
    let reply = if verb == "seed" {
        seed(&tx, req, &cwd)?
    } else {
        if !tx.table_exists(Some("main"), "revisions")? {
            return Ok(answer("unseeded"));
        }
        let Some(current) = head(&tx, &req.generation)? else {
            return Ok(answer("unseeded"));
        };
        if current.workspace != cwd {
            return Ok(answer("workspace_changed"));
        }
        match verb {
            "head" => {
                let mut reply = answer("current");
                reply["revision"] = json!(current.revision);
                reply["text"] = json!(current.body);
                reply["validator"] = json!(current.validator);
                reply
            }
            "read" => read(&tx, req, &current)?,
            "propose" => propose(&tx, req)?,
            "status" => status(&tx, req)?,
            "prepare" => {
                let proposal = req.proposal.as_deref().ok_or(USAGE)?;
                if applied_approval(&tx, &req.generation, proposal)?.is_some() {
                    return Ok(answer("already_applied"));
                }
                let saved = tx.query_row(
                    "SELECT plan,body FROM main.plans WHERE generation=? AND proposal=? AND parent=?",
                    params![req.generation, req.proposal, current.revision],
                    |r| Ok(prepared(r.get(0)?, &current.revision, r.get(1)?)),
                ).optional()?;
                if let Some(plan) = saved {
                    return Ok(plan);
                }
                let sql = "SELECT p.base,r.body,p.body FROM main.proposals p JOIN main.revisions r
                    ON r.generation=p.generation AND r.revision=p.base
                    WHERE p.generation=? AND p.proposal=? AND p.body IS NOT NULL";
                let Some(snapshot) = tx
                    .query_row(sql, params![req.generation, req.proposal], |r| {
                        Ok(Snapshot {
                            current,
                            base: r.get(0)?,
                            original: r.get(1)?,
                            candidate: r.get(2)?,
                        })
                    })
                    .optional()?
                else {
                    return Ok(answer("no_proposal"));
                };
                tx.rollback()?;
                return prepare(conn, &req.generation, proposal, snapshot);
            }
            _ => authorize(&tx, &store, req, verb, &current)?,
        }
    };
    let changed = tx.total_changes() != before;
    finish(tx, changed)?;
    Ok(reply)
}

fn prepare(
    conn: &mut Connection,
    generation: &str,
    proposal: &str,
    snapshot: Snapshot,
) -> Result<Value> {
    let current = &snapshot.current;
    if !valid(&current.validator, &snapshot.candidate) {
        return Ok(answer("invalid_candidate"));
    }
    let merged = snapshot.merge()?;
    let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (store, synced) = store::load(&tx)?;
    if !synced {
        return Ok(answer("restore_required"));
    }
    if store.generation != generation {
        return Ok(answer("stale_generation"));
    }
    // Another process may have published this proposal while Git was running.
    if applied_approval(&tx, generation, proposal)?.is_some() {
        return Ok(answer("already_applied"));
    }
    if head(&tx, generation)?.is_none_or(|h| h.revision != current.revision) {
        return Ok(answer("stale_head"));
    }
    let Some(body) = merged else {
        return Ok(answer("conflict"));
    };
    if !valid(&current.validator, &body) {
        return Ok(answer("invalid_result"));
    }
    if body == current.body {
        return Ok(answer("unchanged"));
    }
    let mut plan = nonce()?;
    let inserted = tx.execute(
        "INSERT INTO main.plans VALUES(?,?,?,?,?) ON CONFLICT(generation,proposal,parent) DO NOTHING",
        params![plan, generation, proposal, current.revision, body],
    )?;
    if inserted == 0 {
        plan = tx.query_row(
            "SELECT plan FROM main.plans WHERE generation=? AND proposal=? AND parent=? AND body=?",
            params![generation, proposal, current.revision, body],
            |r| r.get(0),
        )?;
    }
    finish(tx, inserted == 1)?;
    Ok(prepared(plan, &current.revision, body))
}

pub(in crate::decision) fn run(args: &[String]) -> Result<()> {
    let [verb, db, witness] = args else {
        return Err(USAGE.into());
    };
    if !matches!(
        verb.as_str(),
        "seed"
            | "head"
            | "read"
            | "propose"
            | "status"
            | "prepare"
            | "confirm"
            | "apply"
            | "revoke"
    ) {
        return Err(USAGE.into());
    }
    let input = super::super::read_object("modification")?;
    let req: Request =
        serde_json::from_slice(&input).map_err(|_| "invalid modification request")?;
    req.validate(verb)?;
    let mut conn = store::open(Path::new(db), Path::new(witness), false)?;
    let reply = execute(&mut conn, verb, &req)?;
    super::write_reply(&reply)
}
