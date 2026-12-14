use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn invoke(mode: &str, line: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_hov-guard"))
        .arg(mode)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(line.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

fn run(mode: &str, trace: &Value) -> Value {
    let output = invoke(mode, &trace.to_string());
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
}

fn refused(trace: &Value) {
    let output = invoke("replay", &trace.to_string());
    assert!(!output.status.success(), "accepted {trace}");
    assert!(output.stdout.is_empty());
}

fn action() -> Value {
    json!({"actor":"one","target":"item","version":"original","payload":"abc","op":"append"})
}

fn trace(events: &[Value]) -> Value {
    let records: Vec<_> = events
        .iter()
        .enumerate()
        .map(|(i, e)| json!({"seq": i+1, "event": e}))
        .collect();
    json!({"stream":"a", "through":records.len(), "events":records,
        "query":{"grant":1,"action":action(),"now":40,"policy":"clear"}})
}

fn confirm() -> Value {
    json!({"confirm":{"action":action(),"until":41}})
}
fn begin() -> Value {
    json!({"begin":{"grant":1}})
}
fn unchanged() -> Value {
    json!({"receipt":{"grant":1,"attempt":2,"effect":"unchanged"}})
}

#[test]
fn policy_is_not_overruled_by_a_grant() {
    let mut t = trace(&[confirm()]);
    assert_eq!(run("replay", &t), json!({"matched":1}));
    t["query"]["policy"] = json!("blocked");
    assert_eq!(run("replay", &t), json!("blocked"));
    t["query"]["policy"] = json!("unknown");
    assert_eq!(run("replay", &t), json!({"withheld":"policy_unknown"}));
    t["query"].as_object_mut().unwrap().remove("policy");
    refused(&t);
}

#[test]
fn only_the_exact_attempt_can_be_retried() {
    let ok = trace(&[confirm(), begin(), unchanged()]);
    assert_eq!(run("replay", &ok), json!({"matched":1}));
    refused(&trace(&[confirm(), begin(), begin()]));
    refused(&trace(&[
        confirm(),
        begin(),
        unchanged(),
        begin(),
        unchanged(),
    ]));
    refused(&trace(&[confirm(), unchanged()]));
    refused(&trace(&[
        confirm(),
        json!({"revoke":{"grant":3}}),
        confirm(),
    ]));
    refused(&trace(&[
        confirm(),
        json!({"receipt":{"grant":3,"attempt":4,"effect":"applied"}}),
    ]));
}

#[test]
fn restart_preserves_an_in_flight_attempt_but_not_text() {
    let mut prefix = trace(&[confirm(), begin(), json!({"text":"not retained"})]);
    prefix.as_object_mut().unwrap().remove("query");
    let state = run("checkpoint", &prefix);
    assert!(!state.to_string().contains("not retained"));
    let mut t = trace(&[]);
    t["checkpoint"] = state;
    t["through"] = json!(3);
    assert_eq!(run("replay", &t), json!({"withheld":"unresolved_attempt"}));
    t["events"] = json!([{"seq":4,"event":unchanged()}]);
    t["through"] = json!(4);
    assert_eq!(run("replay", &t), json!({"matched":1}));
    t["stream"] = json!("b");
    refused(&t);
    t["stream"] = json!("a");
    t["checkpoint"]["open"][0]["status"]["pending"]["attempt"] = json!(4);
    refused(&t);
}

#[test]
fn replay_rejects_missing_reordered_and_ambiguous_evidence() {
    let mut t = trace(&[confirm(), begin()]);
    t["events"][1]["seq"] = json!(1);
    refused(&t);
    t["events"][1]["seq"] = json!(3);
    refused(&t);
    t["events"].as_array_mut().unwrap().pop();
    refused(&t);
    t["through"] = json!(1);
    t["query"]["action"]["version"] = json!("");
    refused(&t);
    t["query"]["action"] = action();
    t["events"][0]["event"]["confirm"]["extra_constraint"] = json!(true);
    refused(&t);
    for bad in ["", "{", "null", "{\"secret-example\":42}"] {
        let out = invoke("replay", bad);
        assert!(!out.status.success() && out.stdout.is_empty());
        assert!(!String::from_utf8_lossy(&out.stderr).contains("secret-example"));
    }
    // Event::Text must still reject non-string values despite zero-alloc deserialization.
    refused(&trace(&[confirm(), json!({"text": 123})]));
    refused(&trace(&[confirm(), json!({"text": {"nested": "x"}})]));
}

#[test]
fn btreemap_open_grants_preserve_sorted_checkpoint_order_at_scale() {
    let n = 1000u64;
    let mut events = Vec::with_capacity((n + n / 2) as usize);
    for _ in 0..n {
        events.push(confirm());
    }
    // Revoke every odd grant ID (1, 3, 5, ..., 999).
    for g in (1..=n).step_by(2) {
        events.push(json!({"revoke": {"grant": g}}));
    }
    let mut cp_trace = trace(&events);
    cp_trace.as_object_mut().unwrap().remove("query");
    let cp = run("checkpoint", &cp_trace);
    let open = cp["open"].as_array().unwrap();
    assert_eq!(open.len(), (n / 2) as usize);
    let ids: Vec<u64> = open.iter().map(|g| g["id"].as_u64().unwrap()).collect();
    let expected: Vec<u64> = (2..=n).step_by(2).collect();
    assert_eq!(ids, expected);
}
