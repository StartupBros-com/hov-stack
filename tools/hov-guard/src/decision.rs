//! Single-slot, create-only publication in a trusted, quiescent fixture.
//! Only CLI arguments select the observer. Publication records cannot name a
//! path or command; `inspect` accepts one literal directory entry name.
#[cfg(target_os = "linux")]
mod authority;
#[cfg(target_os = "linux")]
mod inspect;

use super::{Check, Finding, LiveState, Query, Reason, Scope, Status, Trace};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::{self, ErrorKind, Write};
use std::path::Path;
use std::process::Command;
use std::time::Instant;

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Workspace {
    device: u64,
    inode: u64,
}

pub(crate) fn hex(digest: &[u8]) -> String {
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

// State-changing requests and native inspections use one bounded object, not
// the unbounded JSONL replay stream. Read to EOF before doing any work.
#[cfg(target_os = "linux")]
fn read_object(kind: &str) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let mut input = Vec::new();
    io::stdin()
        .lock()
        .take(16385)
        .read_to_end(&mut input)
        .map_err(|_| format!("cannot read {kind} request"))?;
    if input.len() > 16384 {
        return Err(format!("oversized {kind} request"));
    }
    if input.iter().find(|b| !b.is_ascii_whitespace()) != Some(&b'{') {
        return Err(format!("expected {kind} request object"));
    }
    Ok(input)
}

fn workspace() -> Option<Workspace> {
    #[cfg(target_os = "linux")]
    {
        use std::os::unix::fs::MetadataExt;
        let m = fs::metadata(".").ok()?;
        Some(Workspace {
            device: m.dev(),
            inode: m.ino(),
        })
    }
    #[cfg(not(target_os = "linux"))]
    None
}

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Workload {
    Ok,
    Large,
}

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub(super) struct Publication {
    workspace: Workspace,
    count: u8,
    mode: Workload,
    writer: u8,
}

impl Scope for Publication {
    const ACCEPT_RECEIPTS: bool = false;

    fn validate(&self) -> Check<()> {
        if !(1..=20).contains(&self.count) || !(1..=8).contains(&self.writer) {
            return Err("invalid batch scope");
        }
        Ok(())
    }
}

impl Publication {
    fn mode(&self) -> &'static str {
        match self.mode {
            Workload::Ok => "ok",
            Workload::Large => "large",
        }
    }

    // The publisher stores a 128-bit key. Every field is canonical and space-free.
    fn key(&self, stream: &str, grant: u64, attempt: u64) -> String {
        let spec = format!(
            "batch-v1 {stream} {} {} {grant} {attempt} {} {} {}",
            self.workspace.device,
            self.workspace.inode,
            self.count,
            self.mode(),
            self.writer
        );
        hex(&Sha256::digest(spec))[..32].to_owned()
    }

    fn observed(&self, observer: &Path, key: &str) -> bool {
        self.verify(observer, key, "observe", b"applied\n")
    }

    fn verify(&self, observer: &Path, key: &str, verb: &str, expected: &[u8]) -> bool {
        Command::new(observer)
            .args([
                verb,
                key,
                &self.count.to_string(),
                self.mode(),
                &self.writer.to_string(),
            ])
            .env_clear()
            .output()
            .is_ok_and(|o| o.status.success() && o.stdout == expected && o.stderr.is_empty())
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    version: u8,
    publication: Trace<Publication>,
    baseline: Option<Baseline>,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Baseline {
    Allow,
    Deny,
}

#[derive(Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Decision {
    Allow,
    Deny,
    Review,
    Constrain,
    Reconcile,
    Unknown,
}

#[derive(Serialize)]
struct Advice {
    version: u8,
    advisory: bool,
    decision: Decision,
    reason: &'static str,
    grant: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    attempt: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    operation_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    explanation: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    settled: Option<super::Checkpoint<Publication>>,
}

fn occupied(path: &str) -> Option<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Some(true),
        Err(e) if e.kind() == ErrorKind::NotFound => Some(false),
        Err(_) => None,
    }
}

fn decide(
    mut state: LiveState<Publication>,
    q: Query<Publication>,
    observer: Option<&Path>,
    explain: bool,
) -> Check<Advice> {
    use Decision::*;
    let answer = |decision, reason, msg| Advice {
        version: 1,
        advisory: true,
        decision,
        reason,
        grant: q.grant,
        attempt: None,
        operation_id: None,
        explanation: explain.then_some(msg),
        settled: None,
    };
    q.action.validate()?;
    let finding = state.inspect(&q)?;
    match finding {
        Finding::Blocked => {
            return Ok(answer(
                Deny,
                "policy_blocked",
                "Policy forbids this publication.",
            ))
        }
        Finding::Withheld(Reason::PolicyUnknown) => {
            return Ok(answer(
                Unknown,
                "policy_unknown",
                "Resolve the missing policy evidence.",
            ))
        }
        Finding::Withheld(Reason::NoOpenGrant) => {
            return Ok(answer(
                Review,
                "no_open_grant",
                "No open confirmation covers this request. Do not retry from a missing grant.",
            ))
        }
        Finding::Withheld(Reason::Expired) => {
            return Ok(answer(Review, "expired", "The confirmation has expired."))
        }
        Finding::Matched(_)
        | Finding::Withheld(Reason::UnresolvedAttempt | Reason::ScopeChanged) => {}
    }
    let grant = state.open.get(&q.grant).ok_or("missing grant")?;
    // Inspect intentionally reports 'pending' even for a different action. Never look
    // up the original publication on behalf of a mismatched query.
    if q.action != grant.action {
        return Ok(answer(
            Deny,
            "scope_changed",
            "The proposed writer, workspace or payload differs from the confirmation.",
        ));
    }
    match workspace() {
        None => {
            return Ok(answer(
                Unknown,
                "workspace_unavailable",
                "Cannot establish the identity of the fixture directory.",
            ))
        }
        Some(w) if w != q.action.workspace => {
            return Ok(answer(
                Deny,
                "workspace_changed",
                "The working directory is not the confirmed publication workspace.",
            ))
        }
        _ => {}
    }
    let attempt = match grant.status {
        Status::Pending { attempt } => attempt,
        Status::Ready => state.through.checked_add(1).ok_or("sequence exhausted")?,
    };
    let id = q.action.key(&state.stream, q.grant, attempt);
    let mut advice = match grant.status {
        Status::Pending { .. } => {
            if observer.is_some_and(|path| q.action.observed(path, &id)) {
                // Produce a branch of the supplied history, not a write to a live log.
                state.apply(super::Record {
                    seq: state.through.checked_add(1).ok_or("sequence exhausted")?,
                    event: super::Event::Receipt {
                        grant: q.grant,
                        attempt,
                        effect: super::Effect::Applied,
                    },
                })?;
                let mut result = answer(
                    Deny,
                    "already_published",
                    "This attempt published the verified result. Do not execute it again.",
                );
                result.settled = Some(state.into_checkpoint());
                result
            } else {
                answer(
                    Reconcile,
                    "unresolved_attempt",
                    "Publication unverified. A missing result does not establish that nothing happened.",
                )
            }
        }
        Status::Ready => {
            if !matches!(finding, Finding::Matched(_)) {
                return Err("unresolved confirmation");
            }
            match (occupied(&format!(".claim-{id}")), occupied("result")) {
                (Some(true), Some(true)) => answer(
                    Deny,
                    "claim_and_result_present",
                    "Check the previous attempt before proposing another publication.",
                ),
                (Some(true), _) => answer(
                    Reconcile,
                    "existing_claim",
                    "An earlier attempt claimed this operation. Recover its history first.",
                ),
                (_, Some(true)) => answer(
                    Constrain,
                    "occupied",
                    "Keep the existing result and submit a separate candidate.",
                ),
                (Some(false), Some(false)) => answer(
                    Allow,
                    "fresh_slot",
                    "The confirmation matches an unused slot. Only exclusive creation is in scope.",
                ),
                _ => answer(
                    Unknown,
                    "slot_unobserved",
                    "Cannot establish that both names are unused.",
                ),
            }
        }
    };
    advice.attempt = Some(attempt);
    advice.operation_id = Some(id);
    Ok(advice)
}

pub(super) fn validate_stream(stream: &str) -> Check<()> {
    if stream.len() != 32 || !stream.bytes().all(|c| matches!(c, b'0'..=b'9'|b'a'..=b'f')) {
        return Err("expected 32 lowercase hex stream digits");
    }
    Ok(())
}

const USAGE: &str = "usage: hov-guard check|explain|compare|bench|doctor [--observer /absolute/batch-trial] or replay|checkpoint [--batch] or inspect (Linux)";

pub(super) fn run(args: &[String]) -> Result<(), String> {
    let Some((cmd, options)) = args.split_first() else {
        return Err(USAGE.into());
    };
    #[cfg(target_os = "linux")]
    if cmd == "inspect" && options.is_empty() {
        return inspect::run();
    }
    #[cfg(target_os = "linux")]
    if cmd == "authority" {
        return authority::run(options).map_err(|e| e.to_string());
    }
    #[cfg(target_os = "linux")]
    if cmd == "terraform" {
        return authority::terraform(options).map_err(|e| e.to_string());
    }
    #[cfg(target_os = "linux")]
    if cmd == "modify" {
        return authority::modify(options).map_err(|e| e.to_string());
    }
    let observer = match options {
        [] => None,
        [flag, path] if flag == "--observer" && Path::new(path).is_absolute() => {
            Some(Path::new(path))
        }
        _ => return Err(USAGE.into()),
    };
    let mut out = io::BufWriter::new(io::stdout().lock());
    match cmd.as_str() {
        "doctor" => {
            super::emit(
                &mut out,
                &serde_json::json!({"version":1, "advisory":true,
                "workspace":workspace(), "observer_file":observer.is_some_and(Path::is_file),
                "result_occupied":occupied("result")}),
            )?;
            return out.flush().map_err(|_| "cannot flush results".into());
        }
        "check" | "explain" | "compare" | "bench" => (),
        _ => return Err(USAGE.into()),
    }
    let mut allowed = 0;
    let start = Instant::now();
    let count = super::read_lines(|line| {
        let request: Request = super::parse(line)?;
        if request.version != 1 {
            return Err("unsupported decision version");
        }
        validate_stream(&request.publication.stream)?;
        let (state, query) = request.publication.replay()?;
        let result = decide(
            state,
            query.ok_or("missing query")?,
            observer,
            cmd == "explain",
        )?;
        if result.decision == Decision::Allow {
            allowed += 1;
        }
        match cmd.as_str() {
            "compare" => {
                let baseline = request.baseline.ok_or("missing baseline")?;
                let agrees = match result.decision {
                    Decision::Allow => Some(matches!(baseline, Baseline::Allow)),
                    Decision::Deny => Some(matches!(baseline, Baseline::Deny)),
                    _ => None,
                };
                super::emit(
                    &mut out,
                    &serde_json::json!({"baseline":baseline,"agrees":agrees,"native":result}),
                )
            }
            "bench" => Ok(()),
            _ => super::emit(&mut out, &result),
        }
    })?;
    if cmd == "bench" {
        super::emit(
            &mut out,
            &serde_json::json!({"records": count, "allow":allowed,
            "elapsed_us":start.elapsed().as_micros()}),
        )?;
    }
    out.flush().map_err(|_| "cannot flush results".into())
}
