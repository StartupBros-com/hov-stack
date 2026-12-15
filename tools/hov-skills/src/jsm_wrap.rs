use crate::config::{CompiledTool, ManifestFile};
use std::collections::BTreeSet;
use std::process::{Command, ExitCode};

/// Policy boundary guard for `jsm`:
/// - Intercepts `jsm install <skills...>` and skips any retired skill with a teaching hint.
/// - Runs real `jsm` binary against the immutable upstream store.
/// - Auto-invokes `compile_all` after mutating verbs (`install`, `upgrade`, `uninstall`, `sync`).
pub fn run_jsm_wrap(
    real_jsm: &str,
    jsm_args: &[String],
    manifest: &ManifestFile,
    tools: &[CompiledTool],
    retired: &BTreeSet<String>,
    dry_run_only: bool,
) -> Result<ExitCode, String> {
    let subcmd = jsm_args
        .iter()
        .find(|a| !a.starts_with('-'))
        .map(|s| s.as_str())
        .unwrap_or("");

    let mut filtered_args: Vec<String> = Vec::with_capacity(jsm_args.len());
    if subcmd == "install" {
        let mut saw_subcmd = false;
        let mut kept_targets = 0usize;
        let mut blocked_any = false;
        let mut skip_next_val = false;
        for arg in jsm_args {
            if !saw_subcmd {
                if arg == "install" {
                    saw_subcmd = true;
                }
                filtered_args.push(arg.clone());
                continue;
            }
            if skip_next_val {
                filtered_args.push(arg.clone());
                skip_next_val = false;
                continue;
            }
            if arg.starts_with('-') {
                // Flags that take a following value
                if matches!(arg.as_str(), "--version" | "-V" | "--dir" | "--target") {
                    skip_next_val = true;
                }
                filtered_args.push(arg.clone());
                continue;
            }
            if retired.contains(arg) {
                blocked_any = true;
                let hint = tools
                    .iter()
                    .find(|t| t.spec.retired_skills.iter().any(|r| r == arg))
                    .map(|t| t.redirect_for("claude"))
                    .filter(|s| !s.is_empty())
                    .unwrap_or("listed in retired-skills.txt on this host");
                eprintln!("hov-skills jsm-wrap: skipped retired skill '{arg}' ({hint})");
            } else {
                kept_targets += 1;
                filtered_args.push(arg.clone());
            }
        }
        if blocked_any && kept_targets == 0 {
            return Ok(ExitCode::SUCCESS);
        }
    } else {
        filtered_args.extend(jsm_args.iter().cloned());
    }

    if dry_run_only {
        println!(
            "DRY-RUN would exec: {} {}",
            real_jsm,
            filtered_args.join(" ")
        );
        return Ok(ExitCode::SUCCESS);
    }

    let status = Command::new(real_jsm)
        .args(&filtered_args)
        .status()
        .map_err(|e| format!("failed to run {real_jsm}: {e}"))?;

    if status.success() && matches!(subcmd, "install" | "upgrade" | "uninstall" | "sync") {
        let _ = crate::compiler::compile_all(manifest, tools, retired, false, false)?;
    }

    Ok(ExitCode::from(status.code().unwrap_or(1) as u8))
}
