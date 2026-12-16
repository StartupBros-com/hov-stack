use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn invoke(args: &[&str], input: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_hov-guard"))
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(input.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

fn run(mode: &str, input: &str) -> Value {
    let out = invoke(&[mode], input);
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

fn request() -> Value {
    let action = json!({"workspace":{"device":0,"inode":1},"count":1,"mode":"ok","writer":1});
    json!({"version":1,"publication":{
        "stream":"ab000000000000000000000000000000", "through":1,
        "events":[{"seq":1,"event":{"confirm":{"action":action,"until":20}}}],
        "query":{"grant":1,"now":10,"policy":"clear","action":action}
    }})
}

#[test]
fn policy_is_independent_of_baseline_and_explanation() {
    let mut v = request();
    v["baseline"] = json!("allow");
    for (policy, expected, agrees) in [
        ("blocked", "deny", json!(false)),
        ("unknown", "unknown", Value::Null),
    ] {
        v["publication"]["query"]["policy"] = json!(policy);
        let line = v.to_string();
        let result = run("check", &line);
        assert_eq!(result["decision"], expected);
        assert_eq!(result["advisory"], true);
        let compare = run("compare", &line);
        assert_eq!(compare["agrees"], agrees);
        assert_eq!(compare["native"], result);
        let mut explanation = run("explain", &line);
        assert!(explanation
            .as_object_mut()
            .unwrap()
            .remove("explanation")
            .unwrap()
            .is_string());
        assert_eq!(explanation, result);
    }
    let stats = run("bench", &format!("{v}\n{v}\n"));
    assert_eq!(stats["records"], 2);
    assert_eq!(stats["allow"], 0);
    assert!(stats["elapsed_us"].is_u64());
}

#[test]
fn reject_injected_effects_and_ambiguous_input() {
    let v = request();
    let mut invalid = Vec::new();
    for effect in ["applied", "unchanged", "unknown"] {
        let mut forged = v.clone();
        forged["publication"]["through"] = json!(3);
        let events = forged["publication"]["events"].as_array_mut().unwrap();
        events.push(json!({"seq":2,"event":{"begin":{"grant":1}}}));
        events.push(json!({"seq":3,"event":{"receipt":{"grant":1,"attempt":2,"effect":effect}}}));
        let mut prefix = forged["publication"].clone();
        prefix.as_object_mut().unwrap().remove("query");
        assert!(!invoke(&["checkpoint", "--batch"], &prefix.to_string())
            .status
            .success());
        invalid.push(forged);
    }
    for (path, value) in [
        ("/version", json!(2)),
        ("/publication/stream", json!("secret-example")),
        ("/publication/through", json!(2)),
        ("/publication/query/action/count", json!(0)),
        ("/publication/query/action/writer", json!(9)),
        ("/publication/query/action/mode", json!("fail")),
        ("/publication/query", Value::Null),
    ] {
        let mut bad = v.clone();
        *bad.pointer_mut(path).unwrap() = value;
        invalid.push(bad);
    }
    let mut injected = v.clone();
    injected["observer"] = json!("secret-example");
    invalid.push(injected);
    for item in invalid {
        let out = invoke(&["check"], &item.to_string());
        assert!(!out.status.success() && out.stdout.is_empty());
        assert!(!String::from_utf8_lossy(&out.stderr).contains("secret-example"));
    }
    assert!(!invoke(&["compare"], &v.to_string()).status.success());
    assert!(!invoke(&["check", "--observer", "relative"], "")
        .status
        .success());
}

#[test]
fn messages_cannot_create_or_restore_a_grant() {
    let mut v = request();
    let text = v["publication"]["events"][0]["event"].to_string();
    v["publication"]["events"][0]["event"] = json!({"text":text});
    assert_eq!(run("check", &v.to_string())["decision"], "review");
    let doctor = run("doctor", "");
    assert_eq!(doctor["advisory"], true);
    assert_eq!(doctor["observer_file"], false);
}
