//! Local, offline coordination for the fixed batch publisher. The harness owns
//! the files, clock, policy and command selection; workers do not supply history.
use super::{occupied, validate_stream, workspace, LiveState, Publication, Query, Scope};
use crate::{Finding, Grant, Policy, Reason, Status};
use rusqlite::TransactionBehavior;
use serde::Deserialize;
use serde_json::{json, Value};
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

mod store;
use store::Store;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const USAGE: &str = "usage: hov-guard authority init|current|rotate|confirm|reserve|revoke|status|dispatch|settle /absolute/grants /absolute/witness [--observer /absolute/batch-trial]";

fn nonce() -> Result<String> {
    let mut bytes = [0u8; 16];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(format!("{:032x}", u128::from_be_bytes(bytes)))
}

fn now() -> Result<u64> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())
}

// No arrays, command names, receipts, supplied timestamps or checkpoints. One
// response corresponds to one committed transaction, never a prefix of a batch.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    generation: String,
    grant: Option<String>,
    approval_id: Option<String>,
    action: Option<Publication>,
    until: Option<u64>,
    policy: Option<Policy>,
    reservation: Option<String>,
}

impl Request {
    fn validate(&self, verb: &str) -> Result<()> {
        validate_stream(&self.generation)?;
        if let Some(id) = &self.grant {
            validate_stream(id)?;
        }
        if let Some(id) = &self.approval_id {
            validate_stream(id)?;
        }
        if let Some(action) = &self.action {
            action.validate()?;
        }
        if let Some(token) = &self.reservation {
            validate_stream(token)?;
        }
        let needs_action = matches!(verb, "confirm" | "reserve" | "dispatch" | "settle");
        if self.grant.is_some() != (verb != "rotate")
            || self.action.is_some() != needs_action
            || self.approval_id.is_some() != (verb == "confirm")
            || self.until.is_some() != (verb == "confirm")
            || self.policy.is_some() != matches!(verb, "reserve" | "dispatch")
            || self.reservation.is_some() != (verb == "dispatch")
        {
            return Err("wrong fields for authority operation".into());
        }
        Ok(())
    }

    // Every confirmation owns a distinct v1 stream: confirm=1, begin=2.
    fn stream(&self) -> String {
        use sha2::{Digest, Sha256};
        let spec = format!(
            "authority-v1 {} {}",
            self.generation,
            self.grant.as_deref().expect("validated grant")
        );
        format!("{:x}", Sha256::digest(spec))[..32].to_owned()
    }

    fn observe(&self, verb: &str, observer: &Path) -> bool {
        let action = self.action.as_ref().expect("validated action");
        if workspace().as_ref() != Some(&action.workspace) {
            return false;
        }
        let id = action.key(&self.stream(), 1, 2);
        match verb {
            "dispatch" => action.verify(observer, &id, "prepared", b"prepared\n"),
            "settle" => action.observed(observer, &id),
            _ => false,
        }
    }
}

#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Ready,
    Reserved { token: String },
    Dispatched,
    Spent,
    Revoked,
}

impl Phase {
    fn label(&self) -> &'static str {
        match self {
            Self::Ready => "ready",
            Self::Reserved { .. } => "reserved",
            Self::Dispatched => "dispatched",
            Self::Spent => "spent",
            Self::Revoked => "revoked",
        }
    }
}

#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    action: Publication,
    until: u64,
    phase: Phase,
}

fn answer(outcome: &str) -> Value {
    json!({"advisory":true, "version":1, "outcome":outcome})
}

fn transition(store: &mut Store<'_>, verb: &str, req: Request, observed: bool) -> Result<Value> {
    let key = req.grant.as_deref().ok_or("missing grant")?;
    let found = store.lookup(key)?;
    if verb == "confirm" {
        if found.is_some() {
            return Ok(answer("duplicate_grant"));
        }
        let action = req.action.ok_or("missing action")?;
        if workspace().as_ref() != Some(&action.workspace) {
            return Ok(answer("workspace_changed"));
        }
        let until = req.until.ok_or("missing expiry")?;
        if until <= now()? {
            return Ok(answer("expired"));
        }
        if !store.consume(req.approval_id.as_deref().ok_or("missing approval id")?)? {
            return Ok(answer("duplicate_approval"));
        }
        store.save(
            key,
            &Entry {
                action,
                until,
                phase: Phase::Ready,
            },
        )?;
        return Ok(answer("confirmed"));
    }
    let Some(mut entry) = found else {
        return Ok(answer("no_grant"));
    };
    entry.action.validate()?;
    let stream = req.stream();
    let id = entry.action.key(&stream, 1, 2);
    if verb == "status" {
        let mut reply = answer(entry.phase.label());
        reply["operation_id"] = json!(id);
        return Ok(reply);
    }
    if verb == "revoke" {
        match entry.phase {
            Phase::Dispatched | Phase::Spent => return Ok(answer("too_late")),
            Phase::Revoked => return Ok(answer("already_revoked")),
            Phase::Ready | Phase::Reserved { .. } => {
                entry.phase = Phase::Revoked;
                store.save(key, &entry)?;
                return Ok(answer("revoked"));
            }
        }
    }
    let action = req.action.ok_or("missing action")?;
    if action != entry.action {
        return Ok(answer("scope_changed"));
    }
    if workspace().as_ref() != Some(&action.workspace) {
        return Ok(answer("workspace_changed"));
    }
    match (verb, &entry.phase) {
        ("settle", Phase::Dispatched) => {
            // A positive observation accounts for an earlier effect even after expiry.
            if !observed {
                return Ok(answer("unresolved"));
            }
            entry.phase = Phase::Spent;
            store.save(key, &entry)?;
            return Ok(answer("settled"));
        }
        ("reserve", Phase::Ready) => (),
        ("dispatch", Phase::Reserved { token }) if Some(token) == req.reservation.as_ref() => (),
        ("dispatch", Phase::Reserved { .. }) => return Ok(answer("wrong_reservation")),
        _ => return Ok(answer(entry.phase.label())),
    }
    // Reuse replay's typed scope and policy check. Neither advisory prose
    // nor a recommendation is a release signal.
    let grant = Grant {
        id: 1,
        action: entry.action,
        until: entry.until,
        status: Status::Ready,
    };
    let q = Query {
        grant: 1,
        action,
        now: now()?,
        policy: req.policy.ok_or("missing policy")?,
    };
    match LiveState::inspect_grant(&q, Some(&grant))? {
        Finding::Matched(1) => (),
        Finding::Blocked => return Ok(answer("policy_blocked")),
        Finding::Withheld(Reason::PolicyUnknown) => return Ok(answer("policy_unknown")),
        Finding::Withheld(Reason::Expired) => return Ok(answer("expired")),
        _ => return Err("unmatched publication grant".into()),
    }
    entry.action = grant.action;
    match (occupied(&format!(".claim-{id}")), occupied("result")) {
        (Some(true), Some(true)) => return Ok(answer("claim_and_result_present")),
        (_, Some(true)) => return Ok(answer("occupied")),
        (Some(claimed), Some(false)) => {
            if verb == "reserve" && claimed {
                return Ok(answer("existing_claim"));
            }
            if verb == "dispatch" && !(claimed && observed) {
                return Ok(answer("not_prepared"));
            }
        }
        _ => return Ok(answer("slot_unobserved")),
    }
    if verb == "reserve" {
        let token = nonce()?;
        let mut reply = answer("reserved_once");
        reply["operation_id"] = json!(id);
        reply["reservation"] = json!(token);
        entry.phase = Phase::Reserved { token };
        store.save(key, &entry)?;
        Ok(reply)
    } else {
        entry.phase = Phase::Dispatched;
        store.save(key, &entry)?;
        let mut reply = answer("dispatch_once");
        reply["operation_id"] = json!(id);
        Ok(reply)
    }
}

pub(super) fn run(args: &[String]) -> Result<()> {
    let [verb, db, witness, opts @ ..] = args else {
        return Err(USAGE.into());
    };
    let verb = verb.as_str();
    let (opts, expected) = match (verb, opts) {
        ("dispatch", [options @ .., flag, id]) if flag == "--expect" => {
            validate_stream(id)?;
            (options, Some(id))
        }
        _ => (opts, None),
    };
    let observer = match (verb, opts) {
        ("dispatch" | "settle", [flag, path])
            if flag == "--observer" && Path::new(path).is_absolute() =>
        {
            Some(Path::new(path))
        }
        ("init" | "current" | "rotate" | "confirm" | "revoke" | "status" | "reserve", []) => None,
        _ => return Err(USAGE.into()),
    };
    let request = if matches!(verb, "init" | "current") {
        None
    } else {
        let mut input = Vec::new();
        io::stdin().lock().take(16385).read_to_end(&mut input)?;
        if input.len() > 16384 {
            return Err("oversized authority request".into());
        }
        if input.iter().find(|b| !b.is_ascii_whitespace()) != Some(&b'{') {
            return Err("expected authority request object".into());
        }
        let req: Request =
            serde_json::from_slice(&input).map_err(|_| "invalid authority request")?;
        req.validate(verb)?;
        if let Some(id) = expected {
            let action = req.action.as_ref().ok_or("missing action")?;
            if &action.key(&req.stream(), 1, 2) != id {
                return Err("publisher operation mismatch".into());
            }
        }
        Some(req)
    };
    // Never wait for a child with the SQLite writer lock held. The transaction
    // reloads the grant, generation, cancellation and expiry after observation.
    let observed = request
        .as_ref()
        .zip(observer)
        .is_some_and(|(r, p)| r.observe(verb, p));
    let mut conn = store::open(Path::new(db), Path::new(witness), verb == "init")?;
    let behavior = match verb {
        "current" | "status" => TransactionBehavior::Deferred,
        _ => TransactionBehavior::Immediate,
    };
    let tx = conn.transaction_with_behavior(behavior)?;
    let reply = store::execute(&tx, verb, request, observed)?;
    tx.commit()?;
    let mut out = io::stdout().lock();
    crate::emit(&mut out, &reply)?;
    out.flush()?;
    Ok(())
}
