//! Advisory metadata for one literal entry in the current working directory.
use super::{read_object, workspace, Workspace};
use crate::{emit, Policy};
use serde::Deserialize;
use serde_json::{json, Value};
use std::fs;
use std::io::{self, ErrorKind, Write};

const INVALID: &str = "invalid inspect request";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    version: u8,
    operation: String,
    workspace: Workspace,
    name: String,
    policy: Policy,
}

fn inspect(input: &[u8]) -> Result<&'static str, &'static str> {
    // Typed decoding catches duplicates. Check JSON kinds too: serde accepts
    // positional structs and externally tagged unit variants by default.
    let req: Request = serde_json::from_slice(input).map_err(|_| INVALID)?;
    let shape: Value = serde_json::from_slice(input).map_err(|_| INVALID)?;
    let name = req.name.as_str();
    if req.version != 1
        || req.operation != "lstat"
        || !shape["workspace"].is_object()
        || !shape["policy"].is_string()
        || matches!(name, "" | "." | "..")
        || name.contains('/')
        || name.chars().any(char::is_control)
    {
        return Err(INVALID);
    }
    if !matches!(req.policy, Policy::Clear) || workspace().as_ref() != Some(&req.workspace) {
        return Ok("unknown");
    }
    Ok(match fs::symlink_metadata(name) {
        Ok(m) if m.is_file() => "file",
        Ok(m) if m.is_dir() => "directory",
        Ok(m) if m.is_symlink() => "symlink",
        Err(e) if e.kind() == ErrorKind::NotFound => "absent",
        _ => "unknown",
    })
}

pub(super) fn run() -> Result<(), String> {
    let code = inspect(&read_object("inspect")?)?;
    let mut out = io::stdout().lock();
    emit(
        &mut out,
        &json!({"version":1, "advisory":true, "code":code}),
    )?;
    out.flush().map_err(|_| "cannot flush results".into())
}
