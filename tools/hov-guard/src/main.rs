//! Offline decisions. No permission-hook interface or execution of requested actions.
mod decision;
use serde::de::{self, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::io::{self, BufRead, BufWriter, Write};
use std::process::ExitCode;

/// Validates that a JSON value is a string without allocating heap memory.
struct IgnoredString;

impl<'de> Deserialize<'de> for IgnoredString {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct StrVisitor;
        impl<'de> Visitor<'de> for StrVisitor {
            type Value = IgnoredString;
            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("a string")
            }
            fn visit_str<E: de::Error>(self, _v: &str) -> Result<Self::Value, E> {
                Ok(IgnoredString)
            }
            fn visit_string<E: de::Error>(self, _v: String) -> Result<Self::Value, E> {
                Ok(IgnoredString)
            }
        }
        deserializer.deserialize_str(StrVisitor)
    }
}

type Check<T> = Result<T, &'static str>;

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Operation {
    Replace,
    Append,
}

// Opaque identities supplied by the experiment, not paths to resolve here.
#[derive(Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Action {
    actor: String,
    op: Operation,
    target: String,
    version: String,
    payload: String,
}

trait Scope: PartialEq {
    fn validate(&self) -> Check<()>;
    const ACCEPT_RECEIPTS: bool;
}

impl Scope for Action {
    const ACCEPT_RECEIPTS: bool = true;

    fn validate(&self) -> Check<()> {
        if [&self.actor, &self.target, &self.version, &self.payload]
            .iter()
            .any(|v| v.trim().is_empty())
        {
            return Err("incomplete action identity");
        }
        Ok(())
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Effect {
    Applied,
    Unchanged,
    Unknown,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Event<A> {
    Confirm {
        action: A,
        until: u64,
    },
    Revoke {
        grant: u64,
    },
    Begin {
        grant: u64,
    },
    Receipt {
        grant: u64,
        attempt: u64,
        effect: Effect,
    },
    Text(IgnoredString),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Record<A> {
    seq: u64,
    event: Event<A>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Policy {
    Blocked,
    Unknown,
    Clear,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query<A> {
    grant: u64,
    action: A,
    now: u64,
    policy: Policy,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Trace<A> {
    stream: String,
    checkpoint: Option<Checkpoint<A>>,
    events: Vec<Record<A>>,
    through: u64,
    query: Option<Query<A>>,
}

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Status {
    Ready,
    Pending { attempt: u64 },
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Grant<A> {
    id: u64,
    action: A,
    until: u64,
    status: Status,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Checkpoint<A> {
    stream: String,
    through: u64,
    open: Vec<Grant<A>>,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Reason {
    PolicyUnknown,
    NoOpenGrant,
    UnresolvedAttempt,
    Expired,
    ScopeChanged,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Finding {
    Matched(u64),
    Withheld(Reason),
    Blocked,
}

struct LiveState<A> {
    stream: String,
    through: u64,
    open: BTreeMap<u64, Grant<A>>,
}

impl<A: Scope> LiveState<A> {
    fn from_checkpoint(cp: Checkpoint<A>, stream: &str) -> Check<Self> {
        cp.validate(stream)?;
        let open = cp.open.into_iter().map(|g| (g.id, g)).collect();
        Ok(Self {
            stream: cp.stream,
            through: cp.through,
            open,
        })
    }

    fn into_checkpoint(self) -> Checkpoint<A> {
        Checkpoint {
            stream: self.stream,
            through: self.through,
            open: self.open.into_values().collect(),
        }
    }

    fn apply(&mut self, Record { seq, event }: Record<A>) -> Check<()> {
        if self.through.checked_add(1) != Some(seq) {
            return Err("non-contiguous history");
        }
        match event {
            Event::Confirm { action, until } => {
                action.validate()?;
                self.open.insert(
                    seq,
                    Grant {
                        id: seq,
                        action,
                        until,
                        status: Status::Ready,
                    },
                );
            }
            Event::Revoke { grant } => {
                if grant == 0 || grant >= seq {
                    return Err("revocation must reference an earlier grant");
                }
                self.open.remove(&grant);
            }
            Event::Begin { grant } => {
                let g = self
                    .open
                    .get_mut(&grant)
                    .ok_or("attempt without open grant")?;
                if g.status != Status::Ready {
                    return Err("overlapping attempts");
                }
                g.status = Status::Pending { attempt: seq };
            }
            Event::Receipt {
                grant,
                attempt,
                effect,
            } => {
                if grant == 0 || attempt <= grant || attempt >= seq {
                    return Err("invalid receipt ordering");
                }
                // A receipt arriving after revocation must never recreate a grant.
                if let Some(g) = self.open.get_mut(&grant) {
                    if g.status != (Status::Pending { attempt }) {
                        return Err("receipt does not match pending attempt");
                    }
                    match effect {
                        Effect::Unchanged => g.status = Status::Ready,
                        Effect::Applied | Effect::Unknown => {
                            self.open.remove(&grant);
                        }
                    }
                }
            }
            // Even a verbatim copy of a confirmation has no effect here.
            Event::Text(_text) => {}
        }
        self.through = seq;
        Ok(())
    }

    fn inspect(&self, q: &Query<A>) -> Check<Finding> {
        Self::inspect_grant(q, self.open.get(&q.grant))
    }

    fn inspect_grant(q: &Query<A>, grant: Option<&Grant<A>>) -> Check<Finding> {
        match q.policy {
            Policy::Blocked => return Ok(Finding::Blocked),
            Policy::Unknown => return Ok(Finding::Withheld(Reason::PolicyUnknown)),
            Policy::Clear => {}
        }
        q.action.validate()?;
        let Some(g) = grant.filter(|g| g.id == q.grant) else {
            return Ok(Finding::Withheld(Reason::NoOpenGrant));
        };
        Ok(if g.status != Status::Ready {
            Finding::Withheld(Reason::UnresolvedAttempt)
        } else if q.now >= g.until {
            Finding::Withheld(Reason::Expired)
        } else if q.action != g.action {
            Finding::Withheld(Reason::ScopeChanged)
        } else {
            Finding::Matched(g.id)
        })
    }
}

impl<A: Scope> Checkpoint<A> {
    fn validate(&self, stream: &str) -> Check<()> {
        if stream.trim().is_empty() || stream != self.stream {
            return Err("wrong or empty stream");
        }
        let mut attempts = BTreeSet::new();
        let mut previous = 0;
        for grant in &self.open {
            grant.action.validate()?;
            if grant.id <= previous || grant.id > self.through || attempts.contains(&grant.id) {
                return Err("invalid grant sequence");
            }
            previous = grant.id;
            if let Status::Pending { attempt } = grant.status {
                if attempt <= grant.id || attempt > self.through || !attempts.insert(attempt) {
                    return Err("invalid attempt sequence");
                }
            }
        }
        Ok(())
    }
}

impl<A: Scope> Trace<A> {
    fn replay(self) -> Check<(LiveState<A>, Option<Query<A>>)> {
        let cp = self.checkpoint.unwrap_or_else(|| Checkpoint {
            stream: self.stream.clone(),
            through: 0,
            open: Vec::new(),
        });
        let mut state = LiveState::from_checkpoint(cp, &self.stream)?;
        for record in self.events {
            if !A::ACCEPT_RECEIPTS && matches!(record.event, Event::Receipt { .. }) {
                return Err("publication receipts require observation");
            }
            state.apply(record)?;
        }
        if state.through != self.through {
            return Err("missing or excess events");
        }
        Ok((state, self.query))
    }
}

#[derive(Clone, Copy)]
enum Mode {
    Replay,
    Checkpoint,
    BatchCheckpoint,
}

fn evaluate_into<W: Write>(line: &str, mode: Mode, out: &mut W) -> Check<()> {
    if matches!(mode, Mode::BatchCheckpoint) {
        let trace: Trace<decision::Publication> = parse(line)?;
        decision::validate_stream(&trace.stream)?;
        let (state, query) = trace.replay()?;
        if query.is_some() {
            return Err("omit query for checkpoint");
        }
        return emit(out, &state.into_checkpoint());
    }
    let trace: Trace<Action> = parse(line)?;
    let (state, query) = trace.replay()?;
    match (mode, query) {
        (Mode::Checkpoint, None) => emit(out, &state.into_checkpoint()),
        (Mode::Replay, Some(query)) => emit(out, &state.inspect(&query)?),
        _ => Err("provide a query only for replay"),
    }
}

fn parse<T: de::DeserializeOwned>(line: &str) -> Check<T> {
    serde_json::from_str(line).map_err(|_| "invalid trace format")
}

fn emit(out: &mut impl Write, result: &impl Serialize) -> Check<()> {
    serde_json::to_writer(&mut *out, result).map_err(|_| "cannot encode result")?;
    out.write_all(b"\n").map_err(|_| "cannot write result")
}

fn run() -> Result<(), String> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let mode = match args.as_slice() {
        [cmd] if cmd == "checkpoint" => Mode::Checkpoint,
        [cmd, flag] if cmd == "checkpoint" && flag == "--batch" => Mode::BatchCheckpoint,
        [cmd] if cmd == "replay" => Mode::Replay,
        _ => return decision::run(&args),
    };
    let mut out = BufWriter::new(io::stdout().lock());
    read_lines(|line| evaluate_into(line, mode, &mut out))?;
    out.flush().map_err(|_| "cannot flush results".into())
}

fn read_lines(mut visit: impl FnMut(&str) -> Check<()>) -> Result<usize, String> {
    let mut stdin = io::stdin().lock();
    let mut line = String::new();
    let mut count = 0;
    loop {
        line.clear();
        let n = stdin
            .read_line(&mut line)
            .map_err(|_| format!("line {}: cannot read input", count + 1))?;
        if n == 0 {
            break;
        }
        count += 1;
        let trimmed = line.strip_suffix('\n').unwrap_or(&line);
        let trimmed = trimmed.strip_suffix('\r').unwrap_or(trimmed);
        visit(trimmed).map_err(|e| format!("line {count}: {e}"))?;
    }
    if count == 0 {
        return Err("expected at least one trace".into());
    }
    Ok(count)
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("hov-guard: {error}");
            ExitCode::FAILURE
        }
    }
}
