use crate::config::{CompiledTool, ManifestFile};
use std::collections::BTreeSet;
use std::env;
use std::process::{Command, ExitCode};

/// Policy boundary guard for `jsm`:
/// - Intercepts `jsm install <skills...>` (including `name@version`) and skips any retired skill
///   with a teaching hint unless `HOV_SKILLS_ALLOW_RETIRED=1` is set.
/// - Blocks `jsm install-all` / `jsm ia` unless `HOV_SKILLS_ALLOW_RETIRED=1` (since it pulls
///   retired skills into the upstream store; use `jsm upgrade` for existing skills instead).
/// - Runs real `jsm` binary against the immutable upstream store.
/// - Auto-invokes `compile_all` after mutating verbs (`install`, `install-all`, `ia`, `upgrade`,
///   `uninstall`, `sync`, `packs`, `rollback`, `prune`) and surfaces anchor/conflict errors.
pub fn run_jsm_wrap(
    real_jsm: &str,
    jsm_args: &[String],
    manifest: &ManifestFile,
    tools: &[CompiledTool],
    retired: &BTreeSet<String>,
    dry_run_only: bool,
) -> Result<ExitCode, String> {
    let allow_retired = env::var("HOV_SKILLS_ALLOW_RETIRED").as_deref() == Ok("1");

    let subcmd = jsm_args
        .iter()
        .find(|a| !a.starts_with('-'))
        .map(|s| s.as_str())
        .unwrap_or("");

    if matches!(subcmd, "install-all" | "ia") && !allow_retired {
        eprintln!(
            "hov-skills jsm-wrap: blocked `jsm {subcmd}` (it installs retired skills into the upstream store). \
Use `jsm upgrade` to update installed skills, `jsm install <name>` for new ones, or set HOV_SKILLS_ALLOW_RETIRED=1 to bypass."
        );
        return Ok(ExitCode::from(2));
    }

    let mut filtered_args: Vec<String> = Vec::with_capacity(jsm_args.len());
    if subcmd == "install" && !allow_retired {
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
            let base_name = arg.split('@').next().unwrap_or(arg.as_str());
            if retired.contains(base_name) {
                blocked_any = true;
                let hint = tools
                    .iter()
                    .find(|t| t.spec.retired_skills.iter().any(|r| r == base_name))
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
        if allow_retired && matches!(subcmd, "install" | "install-all" | "ia") {
            eprintln!("hov-skills jsm-wrap: HOV_SKILLS_ALLOW_RETIRED=1 set; bypassing retired-skill filter");
        }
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

    if status.success()
        && matches!(
            subcmd,
            "install"
                | "install-all"
                | "ia"
                | "upgrade"
                | "uninstall"
                | "sync"
                | "packs"
                | "rollback"
                | "prune"
        )
    {
        let stats = crate::compiler::compile_all(manifest, tools, retired, false, false)?;
        for err in &stats.anchor_errors {
            eprintln!("hov-skills jsm-wrap: ANCHOR ERROR: {err}");
        }
        for c in &stats.tier3_conflicts {
            eprintln!("hov-skills jsm-wrap: MERGE CONFLICT (kept ours): {c}");
        }
        for col in &stats.collisions {
            eprintln!("hov-skills jsm-wrap: COLLISION: {col}");
        }
        if !stats.anchor_errors.is_empty() {
            return Ok(ExitCode::from(2));
        }
    }

    Ok(ExitCode::from(status.code().unwrap_or(1) as u8))
}
