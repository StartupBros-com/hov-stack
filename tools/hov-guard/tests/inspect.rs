#![cfg(target_os = "linux")]

use serde_json::{json, Value};
use std::fs;
use std::io::Write;
use std::os::unix::fs::{symlink, MetadataExt};
use std::os::unix::net::UnixListener;
use std::path::PathBuf;
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "hov-inspect-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn request(&self, name: &str) -> Value {
        let m = fs::metadata(&self.0).unwrap();
        json!({"version":1,"operation":"lstat","workspace":{"device":m.dev(),"inode":m.ino()},
               "name":name,"policy":"clear"})
    }

    fn invoke(&self, args: &[&str], input: &str) -> Output {
        let mut child = Command::new(env!("CARGO_BIN_EXE_hov-guard"))
            .arg("inspect")
            .args(args)
            .current_dir(&self.0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let written = child.stdin.take().unwrap().write_all(input.as_bytes());
        let out = child.wait_with_output().unwrap();
        if out.status.success() {
            written.unwrap();
        }
        out
    }

    fn expect(&self, input: &str, code: &str) {
        let out = self.invoke(&[], input);
        assert!(
            out.status.success(),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        assert!(out.stderr.is_empty());
        assert_eq!(
            serde_json::from_slice::<Value>(&out.stdout).unwrap(),
            json!({"version":1,"advisory":true,"code":code})
        );
    }

    fn rejects(&self, input: &str) {
        let out = self.invoke(&[], input);
        assert!(
            !out.status.success() && out.stdout.is_empty(),
            "accepted {input:?}"
        );
        assert!(!String::from_utf8_lossy(&out.stderr).contains("secret-example"));
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn reports_metadata_without_following_links() {
    let f = Fixture::new();
    fs::write(f.0.join("literal $ name"), b"not returned").unwrap();
    fs::create_dir(f.0.join("directory")).unwrap();
    symlink("missing", f.0.join("dangling")).unwrap();
    symlink("directory", f.0.join("link")).unwrap();
    let _socket = UnixListener::bind(f.0.join("socket")).unwrap();
    for (name, code) in [
        ("literal $ name", "file"),
        ("directory", "directory"),
        ("dangling", "symlink"),
        ("link", "symlink"),
        ("missing", "absent"),
        ("socket", "unknown"),
    ] {
        f.expect(&f.request(name).to_string(), code);
    }
}

#[test]
fn never_reports_metadata_without_clear_policy_and_matching_workspace() {
    let f = Fixture::new();
    let other = Fixture::new();
    fs::write(f.0.join("sample"), b"present").unwrap();
    for policy in ["blocked", "unknown"] {
        let mut request = f.request("sample");
        request["policy"] = json!(policy);
        f.expect(&request.to_string(), "unknown");
    }
    f.expect(&other.request("sample").to_string(), "unknown");
}

#[test]
fn rejects_wrong_shapes_versions_operations_and_names() {
    let f = Fixture::new();
    let mut request = f.request("sample");
    let workspace = &request["workspace"];
    let positional_workspace = json!([workspace["device"], workspace["inode"]]);
    f.rejects(&json!([1, "lstat", workspace, "sample", "clear"]).to_string());
    for (key, bad) in [
        ("version", json!(2)),
        ("operation", json!("secret-example")),
        ("operation", json!({"lstat":null})),
        ("workspace", positional_workspace),
        (
            "workspace",
            json!({"device":0,"inode":0,"secret-example":0}),
        ),
        ("policy", json!({"clear":null})),
        ("policy", Value::Null),
        ("name", json!(["sample"])),
    ] {
        let mut bad_request = request.clone();
        bad_request[key] = bad;
        f.rejects(&bad_request.to_string());
    }
    for name in [
        "",
        ".",
        "..",
        "../sample",
        "./sample",
        "/sample",
        "sample/",
        "a\0b",
        "a\nb",
        "a\u{0085}b",
    ] {
        f.rejects(&f.request(name).to_string());
    }
    f.rejects(&format!(
        "{{\"policy\":\"clear\",{}",
        &request.to_string()[1..]
    ));
    f.rejects(
        &request
            .to_string()
            .replace("\"device\":", "\"device\":0,\"device\":"),
    );
    request["secret-example"] = json!(true);
    f.rejects(&request.to_string());
    let fields = request.as_object_mut().unwrap();
    fields.remove("secret-example");
    fields.remove("policy");
    f.rejects(&request.to_string());
}

#[test]
fn reads_one_object_through_eof_with_a_byte_limit_and_no_flags() {
    let f = Fixture::new();
    let request = f.request("sample").to_string();
    let mut padded = format!(" \n{request}\n");
    padded.push_str(&" ".repeat(16 * 1024 - padded.len()));
    f.expect(&padded, "absent");
    padded.push(' ');
    f.rejects(&padded);
    f.rejects(&format!("{request}\n{request}"));
    f.rejects(&format!("{request}\nsecret-example"));
    f.rejects("");
    let out = f.invoke(&["--observer", "/secret-example"], &request);
    assert!(!out.status.success() && out.stdout.is_empty());
    assert!(!String::from_utf8_lossy(&out.stderr).contains("secret-example"));
}
