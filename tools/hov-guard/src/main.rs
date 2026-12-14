//! Offline evidence replay. No shell, filesystem or permission-hook interface.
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

impl Action {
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
enum Event {
    Confirm {
        action: Action,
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
struct Record {
    seq: u64,
    event: Event,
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
struct Query {
    grant: u64,
    action: Action,
    now: u64,
    policy: Policy,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Trace {
    stream: String,
    checkpoint: Option<Checkpoint>,
    events: Vec<Record>,
    through: u64,
    query: Option<Query>,
}

#[derive(Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Status {
    Ready,
    Pending { attempt: u64 },
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Grant {
    id: u64,
    action: Action,
    until: u64,
    status: Status,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Checkpoint {
    stream: String,
    through: u64,
    open: Vec<Grant>,
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Finding {
    Matched(u64),
    Withheld(&'static str),
    Blocked,
}

struct LiveState {
    stream: String,
    through: u64,
    open: BTreeMap<u64, Grant>,
}

impl LiveState {
    fn from_checkpoint(cp: Checkpoint, stream: &str) -> Check<Self> {
        cp.validate(stream)?;
        let open = cp.open.into_iter().map(|g| (g.id, g)).collect();
        Ok(Self {
            stream: cp.stream,
            through: cp.through,
            open,
        })
    }

    fn into_checkpoint(self) -> Checkpoint {
        Checkpoint {
            stream: self.stream,
            through: self.through,
            open: self.open.into_values().collect(),
        }
    }

    fn apply(&mut self, Record { seq, event }: Record) -> Check<()> {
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

    fn inspect(&self, q: Query) -> Check<Finding> {
        match q.policy {
            Policy::Blocked => return Ok(Finding::Blocked),
            Policy::Unknown => return Ok(Finding::Withheld("policy_unknown")),
            Policy::Clear => {}
        }
        q.action.validate()?;
        let Some(g) = self.open.get(&q.grant) else {
            return Ok(Finding::Withheld("no_open_grant"));
        };
        Ok(if g.status != Status::Ready {
            Finding::Withheld("unresolved_attempt")
        } else if q.now >= g.until {
            Finding::Withheld("expired")
        } else if q.action != g.action {
            Finding::Withheld("scope_changed")
        } else {
            Finding::Matched(g.id)
        })
    }
}

impl Checkpoint {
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

#[derive(Clone, Copy)]
enum Mode {
    Replay,
    Checkpoint,
}

fn evaluate_into<W: Write>(line: &str, mode: Mode, out: &mut W) -> Check<()> {
    let trace: Trace = serde_json::from_str(line).map_err(|_| "invalid trace format")?;
    let cp = trace.checkpoint.unwrap_or_else(|| Checkpoint {
        stream: trace.stream.clone(),
        through: 0,
        open: Vec::new(),
    });
    let mut state = LiveState::from_checkpoint(cp, &trace.stream)?;
    for record in trace.events {
        state.apply(record)?;
    }
    if state.through != trace.through {
        return Err("missing or excess events");
    }
    match (mode, trace.query) {
        (Mode::Checkpoint, None) => serde_json::to_writer(&mut *out, &state.into_checkpoint()),
        (Mode::Replay, Some(query)) => serde_json::to_writer(&mut *out, &state.inspect(query)?),
        _ => return Err("provide a query only for replay"),
    }
    .map_err(|_| "cannot encode result")?;
    out.write_all(b"\n").map_err(|_| "cannot write result")
}

fn run() -> Result<(), String> {
    let mut args = std::env::args().skip(1);
    let mode = match (args.next().as_deref(), args.next()) {
        (Some("checkpoint"), None) => Mode::Checkpoint,
        (Some("replay"), None) => Mode::Replay,
        _ => return Err("usage: hov-guard checkpoint|replay < traces.jsonl".into()),
    };
    let mut out = BufWriter::new(io::stdout().lock());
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
        let trimmed = line
            .strip_suffix('\n')
            .unwrap_or(&line);
        let trimmed = trimmed.strip_suffix('\r').unwrap_or(trimmed);
        evaluate_into(trimmed, mode, &mut out).map_err(|e| format!("line {count}: {e}"))?;
    }
    if count == 0 {
        return Err("expected at least one trace".into());
    }
    out.flush().map_err(|_| "cannot flush results".into())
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
