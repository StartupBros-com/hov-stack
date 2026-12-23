use clap::{Parser, Subcommand};
use hov_skills::compiler;
use hov_skills::config::{
    expand_tilde, load_retired_skills, load_tooling_map, resolve_manifest_paths, ManifestFile,
};
use hov_skills::doctor;
use hov_skills::jsm_wrap;
use std::fs;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Instant;

#[derive(Parser)]
#[command(
    name = "hov-skills",
    version,
    about = "Immutable-upstream skill compiler, policy guard, and self-auditing doctor"
)]
struct Cli {
    /// Path to skills-manifest.toml (defaults to ~/.config/hov-stack/skills-manifest.toml or <repo>/tools/hov-skills/skills-manifest.toml)
    #[arg(long, global = true)]
    manifest: Option<PathBuf>,

    /// Optional hov-stack repository root used to expand `${REPO}` inside manifest paths
    #[arg(long, global = true)]
    repo: Option<PathBuf>,

    /// One or more tooling-map.toml files (later files override earlier)
    #[arg(long = "tooling-map", global = true)]
    tooling_maps: Vec<PathBuf>,

    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Show dynamically probed tool capabilities on this host
    Probe {
        #[arg(long)]
        json: bool,
    },
    /// Compile all immutable upstream skill sources into target harness trees
    Compile {
        #[arg(long)]
        dry_run: bool,
        #[arg(long)]
        adopt: bool,
        #[arg(long)]
        json: bool,
    },
    /// Verify compiled target trees are in sync without modifying disk (exit 0 OK, 1 drifted)
    Check {
        #[arg(long)]
        json: bool,
    },
    /// Audit compiled skills, scripts, overlays, version lag, orphans, and plugin collisions
    Doctor {
        #[arg(long)]
        json: bool,
        /// Comma-separated categories that cause a non-zero exit when non-empty
        /// (unredirected-markdown,unguarded-scripts,stale-overlays,version-lag,unmanaged-orphans,plugin-collisions,jsm-installer-scripts,all)
        #[arg(long = "fail-on")]
        fail_on: Option<String>,
    },
    /// Policy wrapper around real jsm binary (blocks retired installs + auto-compiles)
    JsmWrap {
        #[arg(long, default_value = "~/.local/bin/jsm")]
        real_jsm: String,
        #[arg(long)]
        dry_run: bool,
        #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
        args: Vec<String>,
    },
}

fn load_manifest(path: &PathBuf) -> Result<ManifestFile, String> {
    let raw = fs::read_to_string(path)
        .map_err(|e| format!("failed reading manifest {}: {e}", path.display()))?;
    toml::from_str(&raw).map_err(|e| format!("failed parsing manifest {}: {e}", path.display()))
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match run(cli) {
        Ok(code) => code,
        Err(e) => {
            eprintln!("hov-skills: error: {e}");
            ExitCode::FAILURE
        }
    }
}

fn resolve_repo_dir(explicit: Option<PathBuf>) -> Option<PathBuf> {
    if let Some(p) = explicit {
        return Some(p);
    }
    if let Some(p) = std::env::var_os("HOV_STACK_REPO") {
        if !p.is_empty() {
            return Some(PathBuf::from(p));
        }
    }
    let scripts_link = expand_tilde("~/.claude/scripts");
    if let Ok(target) = fs::canonicalize(&scripts_link) {
        if let Some(parent) = target.parent() {
            if parent.join("tools/hov-skills/skills-manifest.toml").is_file() {
                return Some(parent.to_path_buf());
            }
        }
    }
    None
}

fn resolve_default_manifest_and_maps(
    cli_manifest: Option<PathBuf>,
    cli_maps: Vec<PathBuf>,
    repo_dir: Option<&PathBuf>,
) -> Result<(PathBuf, Vec<PathBuf>), String> {
    if let Some(m) = cli_manifest {
        return Ok((m, cli_maps));
    }
    let host_dir = std::env::var_os("HOV_SKILLS_HOST_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            std::env::var_os("XDG_CONFIG_HOME")
                .map(|x| PathBuf::from(x).join("hov-stack"))
                .unwrap_or_else(|| expand_tilde("~/.config/hov-stack"))
        });

    let manifest = if let Some(env_m) = std::env::var_os("HOV_SKILLS_MANIFEST") {
        PathBuf::from(env_m)
    } else if host_dir.join("skills-manifest.toml").is_file() {
        host_dir.join("skills-manifest.toml")
    } else if let Some(r) = repo_dir {
        r.join("tools/hov-skills/skills-manifest.toml")
    } else {
        return Err(
            "could not locate skills-manifest.toml; pass --manifest <path> or set HOV_STACK_REPO"
                .to_string(),
        );
    };

    let maps = if !cli_maps.is_empty() {
        cli_maps
    } else {
        let mut auto_maps = Vec::new();
        if let Some(r) = repo_dir {
            let rm = r.join("tools/hov-skills/tooling-map.toml");
            if rm.is_file() {
                auto_maps.push(rm);
            }
        }
        let hm = host_dir.join("tooling-map.toml");
        if hm.is_file() {
            auto_maps.push(hm);
        }
        auto_maps
    };

    Ok((manifest, maps))
}

fn run(cli: Cli) -> Result<ExitCode, String> {
    let repo_dir = resolve_repo_dir(cli.repo);
    let (manifest_path, tooling_maps) =
        resolve_default_manifest_and_maps(cli.manifest, cli.tooling_maps, repo_dir.as_ref())?;
    let mut manifest = load_manifest(&manifest_path)?;
    resolve_manifest_paths(&mut manifest, repo_dir.as_deref());
    let tools = load_tooling_map(&tooling_maps)?;
    let retired = load_retired_skills(&manifest.retired_files, &tools)?;

    match cli.command {
        Commands::Probe { json } => {
            if json {
                let rows: Vec<_> = tools
                    .iter()
                    .map(|t| {
                        serde_json::json!({
                            "id": t.id,
                            "present": t.present,
                            "binaries": t.spec.binaries,
                            "retired_skills": t.spec.retired_skills,
                        })
                    })
                    .collect();
                println!("{}", serde_json::to_string_pretty(&rows).unwrap());
            } else {
                println!(
                    "Probed {} tool families (retired skills total: {}):",
                    tools.len(),
                    retired.len()
                );
                for t in &tools {
                    let st = if t.present { "PRESENT" } else { "ABSENT " };
                    println!("  [{st}] {:26} bins={:?}", t.id, t.spec.binaries);
                }
            }
            Ok(ExitCode::SUCCESS)
        }
        Commands::Compile {
            dry_run,
            adopt,
            json,
        } => {
            let t0 = Instant::now();
            let stats = compiler::compile_all(&manifest, &tools, &retired, dry_run, adopt)?;
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&serde_json::json!({
                        "elapsed_ms": (elapsed_ms * 100.0).round() / 100.0,
                        "stats": stats,
                    }))
                    .unwrap()
                );
            } else {
                println!(
                    "hov-skills compile ({:.1}ms): targets={} compiled={} unchanged={} symlinked={} removed={} retired_skipped={} skill_mds_localized={} subagents_localized={} tier1={} tier2={} tier3={} (fast={} merged={} conflicts={})",
                    elapsed_ms,
                    stats.targets_processed,
                    stats.skills_compiled,
                    stats.skills_unchanged,
                    stats.skills_symlinked,
                    stats.skills_removed,
                    stats.skills_skipped_retired,
                    stats.skill_mds_localized,
                    stats.subagents_localized,
                    stats.tier1_applied,
                    stats.tier2_applied,
                    stats.tier3_applied,
                    stats.tier3_fast_path,
                    stats.tier3_merged,
                    stats.tier3_conflicts.len(),
                );
                for err in &stats.anchor_errors {
                    eprintln!("  ANCHOR ERROR: {err}");
                }
                for c in &stats.tier3_conflicts {
                    eprintln!("  MERGE CONFLICT (kept ours): {c}");
                }
                for col in &stats.collisions {
                    eprintln!("  COLLISION: {col}");
                }
            }
            if !stats.anchor_errors.is_empty() {
                return Ok(ExitCode::from(2));
            }
            Ok(ExitCode::SUCCESS)
        }
        Commands::Check { json } => {
            let t0 = Instant::now();
            let stats = compiler::compile_all(&manifest, &tools, &retired, true, false)?;
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            let in_sync = stats.drifted.is_empty()
                && stats.anchor_errors.is_empty()
                && stats.refused.is_empty();
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&serde_json::json!({
                        "in_sync": in_sync,
                        "elapsed_ms": (elapsed_ms * 100.0).round() / 100.0,
                        "drifted": stats.drifted,
                        "anchor_errors": stats.anchor_errors,
                        "collisions": stats.collisions,
                        "refused": stats.refused,
                    }))
                    .unwrap()
                );
            } else if in_sync {
                println!(
                    "hov-skills check ({:.1}ms): OK ({} skills in sync across {} targets)",
                    elapsed_ms, stats.skills_unchanged, stats.targets_processed
                );
            } else {
                println!(
                    "hov-skills check ({:.1}ms): DRIFT ({} drifted, {} anchor errors, {} refused)",
                    elapsed_ms,
                    stats.drifted.len(),
                    stats.anchor_errors.len(),
                    stats.refused.len()
                );
                for d in stats.drifted.iter().chain(&stats.refused) {
                    println!("  DRIFT: {d}");
                }
                for err in &stats.anchor_errors {
                    eprintln!("  ANCHOR ERROR: {err}");
                }
            }
            Ok(if in_sync {
                ExitCode::SUCCESS
            } else {
                ExitCode::FAILURE
            })
        }
        Commands::Doctor { json, fail_on } => {
            let t0 = Instant::now();
            let report = doctor::run_doctor(&manifest, &tools, &retired)?;
            let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
            if json {
                println!(
                    "{}",
                    serde_json::to_string_pretty(&serde_json::json!({
                        "elapsed_ms": (elapsed_ms * 100.0).round() / 100.0,
                        "report": report,
                    }))
                    .unwrap()
                );
            } else {
                println!("hov-skills doctor ({:.1}ms):", elapsed_ms);
                println!(
                    "  unredirected_markdown : {}",
                    report.unredirected_markdown.len()
                );
                println!("  unguarded_scripts     : {}", report.unguarded_scripts.len());
                println!(
                    "  jsm_installer_scripts : {}",
                    report.jsm_installer_scripts.len()
                );
                println!("  stale_overlays        : {}", report.stale_overlays.len());
                println!("  version_lag           : {}", report.version_lag.len());
                println!("  unmanaged_orphans     : {}", report.unmanaged_orphans.len());
                println!(
                    "  first_party_symlinks  : {} (informational)",
                    report.first_party_symlinks.len()
                );
                println!("  plugin_collisions     : {}", report.plugin_collisions.len());
            }
            if let Some(cats) = fail_on {
                let mut failed = false;
                for raw_cat in cats.split(',') {
                    let cat = raw_cat.trim();
                    if cat.is_empty() {
                        continue;
                    }
                    let count = report.count_for(cat)?;
                    if count > 0 {
                        eprintln!("hov-skills doctor: gate failed on {cat} ({count} finding(s))");
                        failed = true;
                    }
                }
                if failed {
                    return Ok(ExitCode::FAILURE);
                }
            }
            Ok(ExitCode::SUCCESS)
        }
        Commands::JsmWrap {
            real_jsm,
            dry_run,
            args,
        } => {
            let real = expand_tilde(&real_jsm).display().to_string();
            jsm_wrap::run_jsm_wrap(&real, &args, &manifest, &tools, &retired, dry_run)
        }
    }
}
