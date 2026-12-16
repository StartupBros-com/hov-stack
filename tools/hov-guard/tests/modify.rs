#![cfg(target_os = "linux")]

use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Output, Stdio};
use tempfile::TempDir;

const A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const B: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const C: &str = "cccccccccccccccccccccccccccccccc";
const D: &str = "dddddddddddddddddddddddddddddddd";

fn limits(default: u32, ceiling: u32) -> String {
    format!("default={default}\nunit=jobs\nmode=batch\nceiling={ceiling}\n")
}

struct Fixture {
    root: TempDir,
    generation: Value,
    base: Value,
}

impl Fixture {
    fn new() -> Self {
        let mut f = Self {
            root: tempfile::tempdir().unwrap(),
            generation: Value::Null,
            base: Value::Null,
        };
        let init = f.invoke("authority", "init", None);
        assert!(init.status.success(), "{init:?}");
        f.generation = serde_json::from_slice::<Value>(&init.stdout).unwrap()["generation"].take();
        f.base = f.call(
            "seed",
            json!({"validator":"limits","text":limits(40,100)}),
            "seeded",
        )["revision"]
            .take();
        f
    }

    fn invoke(&self, cmd: &str, verb: &str, data: Option<Value>) -> Output {
        let root = self.root.path();
        let mut child = Command::new(env!("CARGO_BIN_EXE_hov-guard"))
            .args([cmd, verb])
            .arg(root.join("db"))
            .arg(root.join("anchor"))
            .current_dir(root)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        if let Some(input) = data {
            child
                .stdin
                .take()
                .unwrap()
                .write_all(input.to_string().as_bytes())
                .unwrap();
        }
        child.wait_with_output().unwrap()
    }

    fn request(&self, verb: &str, mut data: Value) -> Value {
        data["generation"] = self.generation.clone();
        let out = self.invoke("modify", verb, Some(data));
        assert!(out.status.success(), "{verb}: {out:?}");
        serde_json::from_slice(&out.stdout).unwrap()
    }

    fn call(&self, verb: &str, data: Value, expected: &str) -> Value {
        let reply = self.request(verb, data);
        assert_eq!(reply["outcome"], expected, "{verb}: {reply}");
        reply
    }

    fn propose(&self, id: &str, text: String) {
        let snapshot = self.call("read", json!({"proposal":id}), "snapshot");
        assert_eq!(snapshot["revision"], self.base);
        self.call(
            "propose",
            json!({"proposal":id,"base":self.base,"text":text}),
            "proposed",
        );
    }

    fn prepare(&self, id: &str) -> Value {
        self.call("prepare", json!({"proposal":id}), "prepared")
    }

    fn permit(&self, plan: &Value, approval: &str) -> Value {
        self.call(
            "confirm",
            json!({"plan":plan["plan"],"approval_id":approval,"until":4102444800_u64}),
            "confirmed",
        );
        json!({"plan":plan["plan"],"approval_id":approval,"policy":"clear"})
    }
}

#[test]
fn a_peer_receipt_cannot_replace_the_snapshot_read_for_an_edit() {
    let f = Fixture::new();
    f.call(
        "propose",
        json!({"proposal":A,"base":f.base,"text":limits(80,100)}),
        "read_required",
    );
    let a = f.call("read", json!({"proposal":A}), "snapshot");
    assert_eq!(a["revision"], f.base);
    assert_eq!(a["text"], limits(40, 100));
    let candidate = a["text"]
        .as_str()
        .unwrap()
        .replace("default=40", "default=80");
    f.propose(B, limits(40, 60));
    let peer = f.call("apply", f.permit(&f.prepare(B), B), "applied");
    f.call(
        "propose",
        json!({"proposal":A,"base":peer["revision"],"text":candidate}),
        "base_mismatch",
    );
    f.call("prepare", json!({"proposal":A}), "no_proposal");
    f.call("status", json!({"proposal":A}), "no_proposal");
    assert_eq!(f.call("read", json!({"proposal":A}), "snapshot"), a);
    f.call(
        "propose",
        json!({"proposal":A,"base":a["revision"],"text":candidate}),
        "proposed",
    );
    let refusal = f.call("prepare", json!({"proposal":A}), "invalid_result");
    assert!(refusal.get("plan").is_none());
    assert_eq!(
        f.call("status", json!({"proposal":A}), "pending")["text"],
        candidate
    );
    let head = f.call("head", json!({}), "current");
    assert_eq!(head["revision"], peer["revision"]);
    assert_eq!(head["text"], limits(40, 60));
}

#[test]
fn simultaneous_edits_publish_once_then_reconcile() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    f.propose(B, limits(40, 90));
    let requests = [f.permit(&f.prepare(A), A), f.permit(&f.prepare(B), B)];
    let start = std::sync::Barrier::new(2);
    let outcomes = std::thread::scope(|scope| {
        let workers = requests.map(|request| {
            let worker = || {
                start.wait();
                f.request("apply", request)
            };
            scope.spawn(worker)
        });
        workers.map(|thread| thread.join().unwrap()["outcome"].take())
    });
    let loser = match (outcomes[0].as_str(), outcomes[1].as_str()) {
        (Some("applied"), Some("stale_head")) => B,
        (Some("stale_head"), Some("applied")) => A,
        _ => panic!("{outcomes:?}"),
    };
    let request = f.permit(&f.prepare(loser), C);
    f.call("apply", request, "applied");
    assert_eq!(f.call("head", json!({}), "current")["text"], limits(50, 90));
}

#[test]
fn interrupted_reply_is_recoverable_without_reapplying() {
    let f = Fixture::new();
    f.propose(A, limits(45, 100));
    let mut request = f.permit(&f.prepare(A), B);
    request["generation"] = f.generation.clone();
    let root = f.root.path();
    let mut child = Command::new(env!("CARGO_BIN_EXE_hov-guard"))
        .args(["modify", "apply"])
        .arg(root.join("db"))
        .arg(root.join("anchor"))
        .current_dir(root)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    drop(child.stdout.take());
    child
        .stdin
        .take()
        .unwrap()
        .write_all(request.to_string().as_bytes())
        .unwrap();
    let failed = child.wait_with_output().unwrap();
    assert!(!failed.status.success());
    let diagnostic = String::from_utf8_lossy(&failed.stderr);
    assert_eq!(diagnostic.trim(), "hov-guard: cannot write result");
    let receipt = f.call("status", json!({"proposal":A}), "applied");
    assert_eq!(receipt["approval_id"], B);
    assert_eq!(receipt["published_text"], limits(45, 100));
    f.call("apply", request, "already_applied");
    assert_eq!(
        f.call("head", json!({}), "current")["revision"],
        receipt["revision"]
    );
}

#[test]
fn stale_and_revoked_permits_cannot_cross_scopes() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    f.propose(B, limits(50, 100));
    let a = f.prepare(A);
    assert_eq!(a, f.prepare(A));
    let b = f.prepare(B);
    assert_ne!(a["plan"], b["plan"]);
    let req = f.permit(&a, C);
    f.call(
        "apply",
        json!({"plan":b["plan"],"approval_id":C,"policy":"clear"}),
        "no_grant",
    );
    for (policy, reason) in [("unknown", "policy_unknown"), ("blocked", "policy_blocked")] {
        f.call(
            "apply",
            json!({"plan":a["plan"],"approval_id":C,"policy":policy}),
            reason,
        );
    }
    f.call(
        "revoke",
        json!({"plan":a["plan"],"approval_id":C}),
        "revoked",
    );
    f.call("apply", req, "revoked");
    f.call(
        "confirm",
        json!({"plan":b["plan"],"approval_id":C,"until":4102444800_u64}),
        "duplicate_approval",
    );
    f.call(
        "confirm",
        json!({"plan":b["plan"],"approval_id":D,"until":1}),
        "expired",
    );
    assert_eq!(f.call("head", json!({}), "current")["revision"], f.base);
    f.call("apply", f.permit(&b, D), "applied");
    f.call(
        "revoke",
        json!({"plan":b["plan"],"approval_id":D}),
        "too_late",
    );
    f.call("prepare", json!({"proposal":A}), "unchanged");
    f.call("status", json!({"proposal":A}), "pending");
}

#[test]
fn preserve_original_on_reuse_and_reject_unknown_bases() {
    let f = Fixture::new();
    f.call(
        "seed",
        json!({"validator":"text","text":"different"}),
        "occupied",
    );
    f.call(
        "propose",
        json!({"proposal":A,"base":B,"text":"x"}),
        "unknown_base",
    );
    f.call("status", json!({"proposal":A}), "no_proposal");
    f.propose(A, limits(101, 100));
    f.call(
        "propose",
        json!({"proposal":A,"base":f.base,"text":limits(1,2)}),
        "duplicate_proposal",
    );
    f.call("prepare", json!({"proposal":A}), "invalid_candidate");
    assert_eq!(
        f.call("status", json!({"proposal":A}), "pending")["text"],
        limits(101, 100)
    );
    let bad = f.invoke(
        "modify",
        "head",
        Some(json!({"generation":f.generation,"path":"other"})),
    );
    assert!(!bad.status.success() && bad.stdout.is_empty());
}

#[test]
fn preparing_a_published_edit_after_a_revert_or_overwrite_reports_already_applied() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    let first = f.call("apply", f.permit(&f.prepare(A), A), "applied");
    for (id, default) in [(B, 40), (C, 55)] {
        let snapshot = f.call("read", json!({"proposal":id}), "snapshot");
        f.call(
            "propose",
            json!({"proposal":id,"base":snapshot["revision"],"text":limits(default,90)}),
            "proposed",
        );
        f.call("apply", f.permit(&f.prepare(id), id), "applied");
        let anchor = f.root.path().join("anchor");
        let before = std::fs::read(&anchor).unwrap();
        let reply = f.call("prepare", json!({"proposal":A}), "already_applied");
        assert!(reply.get("plan").is_none());
        assert_eq!(std::fs::read(&anchor).unwrap(), before);
        let saved = f.call("status", json!({"proposal":A}), "applied");
        assert_eq!(saved["revision"], first["revision"]);
        assert_eq!(
            f.call("head", json!({}), "current")["text"],
            limits(default, 90)
        );
    }
}

#[test]
fn changing_back_to_identical_bytes_does_not_revive_an_old_plan() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    f.propose(B, limits(40, 90));
    let obsolete = f.permit(&f.prepare(A), A);
    let prior = f.call("apply", f.permit(&f.prepare(B), B), "applied");
    let snapshot = f.call("read", json!({"proposal":C}), "snapshot");
    assert_eq!(snapshot["revision"], prior["revision"]);
    f.call(
        "propose",
        json!({"proposal":C,"base":prior["revision"],"text":limits(40,100)}),
        "proposed",
    );
    f.call("apply", f.permit(&f.prepare(C), C), "applied");
    f.call("apply", obsolete, "stale_head");
    let current = f.call("head", json!({}), "current");
    assert_ne!(current["revision"], f.base);
    assert_eq!(current["text"], limits(40, 100));
}

#[test]
fn restore_fence_and_rotation_cover_edits() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    let req = f.permit(&f.prepare(A), B);
    let db = f.root.path().join("db");
    let snapshot = std::fs::read(&db).unwrap();
    f.call(
        "revoke",
        json!({"plan":req["plan"],"approval_id":B}),
        "revoked",
    );
    std::fs::write(db, snapshot).unwrap();
    f.call("apply", req.clone(), "restore_required");
    let rotated = f.invoke(
        "authority",
        "rotate",
        Some(json!({"generation":f.generation})),
    );
    assert!(rotated.status.success());
    f.call("apply", req, "stale_generation");
    let next = serde_json::from_slice::<Value>(&rotated.stdout).unwrap()["generation"].take();
    let next = Fixture {
        root: f.root,
        generation: next,
        base: Value::Null,
    };
    next.call("head", json!({}), "unseeded");
    next.call("seed", json!({"validator":"text","text":"new"}), "seeded");
    next.call(
        "propose",
        json!({"proposal":A,"base":f.base,"text":"old"}),
        "unknown_base",
    );
}

#[test]
fn reconcile_against_a_new_head_and_recover_after_a_lost_reply() {
    let f = Fixture::new();
    f.propose(A, limits(50, 100));
    f.propose(B, limits(40, 90));
    let stale = f.permit(&f.prepare(B), B);
    let first = f.permit(&f.prepare(A), A);
    f.call("apply", first.clone(), "applied");
    f.call("apply", stale, "stale_head");
    let merged = f.prepare(B);
    assert_eq!(merged["text"], limits(50, 90));
    let second = f.permit(&merged, C);
    let receipt = f.call("apply", second.clone(), "applied");
    let recovered = f.call("status", json!({"proposal":B}), "applied");
    assert_eq!(recovered["revision"], receipt["revision"]);
    assert_eq!(recovered["text"], limits(40, 90));
    f.call("apply", first, "already_applied");
    f.call("apply", second, "already_applied");
    let head = f.call("head", json!({}), "current");
    assert_eq!(head["revision"], receipt["revision"]);
    assert_eq!(head["text"], limits(50, 90));
}

#[test]
fn retain_both_text_and_semantic_conflicts() {
    let f = Fixture::new();
    f.propose(A, limits(80, 100));
    f.propose(B, limits(70, 100));
    f.propose(C, limits(40, 60));
    let permit = f.permit(&f.prepare(A), D);
    f.call("apply", permit, "applied");
    for (id, text, reason) in [
        (B, limits(70, 100), "conflict"),
        (C, limits(40, 60), "invalid_result"),
    ] {
        let refusal = f.call("prepare", json!({"proposal":id}), reason);
        assert!(refusal.get("plan").is_none());
        let saved = f.call("status", json!({"proposal":id}), "pending");
        assert_eq!(saved["base"], f.base);
        assert_eq!(saved["text"], text);
    }
    assert_eq!(
        f.call("head", json!({}), "current")["text"],
        limits(80, 100)
    );
}
