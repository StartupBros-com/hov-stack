use crate::compiler::OwnedLedger;
use crate::config::{expand_tilde, CompiledTool, ManifestFile, OverlaySpec};
use regex::Regex;
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;

#[derive(Debug, Default, Serialize)]
pub struct DoctorReport {
    pub unredirected_markdown: Vec<Finding>,
    pub unguarded_scripts: Vec<Finding>,
    pub stale_overlays: Vec<Finding>,
    pub version_lag: Vec<VersionLag>,
    pub unmanaged_orphans: Vec<OrphanFinding>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub first_party_symlinks: Vec<OrphanFinding>,
    pub plugin_collisions: Vec<String>,
    pub jsm_installer_scripts: Vec<Finding>,
}

impl DoctorReport {
    pub fn count_for(&self, category: &str) -> Result<usize, String> {
        match category {
            "unredirected-markdown" => Ok(self.unredirected_markdown.len()),
            "unguarded-scripts" => Ok(self.unguarded_scripts.len()),
            "stale-overlays" => Ok(self.stale_overlays.len()),
            "version-lag" => Ok(self.version_lag.len()),
            "unmanaged-orphans" => Ok(self.unmanaged_orphans.len()),
            "plugin-collisions" => Ok(self.plugin_collisions.len()),
            "jsm-installer-scripts" => Ok(self.jsm_installer_scripts.len()),
            "all" => Ok(self.unredirected_markdown.len()
                + self.unguarded_scripts.len()
                + self.stale_overlays.len()
                + self.version_lag.len()
                + self.unmanaged_orphans.len()
                + self.plugin_collisions.len()
                + self.jsm_installer_scripts.len()),
            other => Err(format!("unknown --fail-on category '{other}'")),
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Finding {
    pub location: String,
    pub tool_id: String,
    pub sample: String,
}

#[derive(Debug, Serialize)]
pub struct VersionLag {
    pub skill: String,
    pub overlay_version: i64,
    pub installed_version: i64,
}

#[derive(Debug, Serialize)]
pub struct OrphanFinding {
    pub target: String,
    pub skill: String,
    pub kind: String,
}

fn is_caveat_or_ignored(line: &str) -> bool {
    let lower = line.to_ascii_lowercase();
    lower.contains("hov-skills:ignore")
        || lower.contains("not installed")
        || lower.contains("replaced by")
        || lower.contains("instead of")
        || lower.contains("upstream this")
        || lower.contains("upstream ends")
        || lower.contains("lost capability")
}

fn is_dual_engine_cass_fallback(text: &str) -> bool {
    text.contains("hov-search") && text.contains("command -v cass")
}

fn is_pure_print_line(trimmed: &str) -> bool {
    let starts_print = trimmed.starts_with("echo ")
        || trimmed == "echo"
        || trimmed.starts_with("printf ")
        || trimmed.starts_with("log ");
    starts_print && !trimmed.contains("$(") && !trimmed.contains('`')
}

fn is_dotfile_existence_probe(trimmed: &str) -> bool {
    // Checks like `[ -f .agent-mail-project-id ]` or `[[ -f "$DIR/.agent-mail-lock" ]]`
    // only detect whether a repo contains a legacy lock/state marker; they never invoke the tool.
    (trimmed.contains("[ -f ") || trimmed.contains("[ -e ") || trimmed.contains("[ -d "))
        && trimmed.contains(".agent-mail")
}

/// Strip literal single-quoted and double-quoted strings from a shell line while preserving
/// command substitutions (`$(...)` and backticks) and keeping full lines for `eval`/`sh -c`/`bash -c`.
fn strip_non_exec_shell_quotes(line: &str) -> String {
    if line.contains("bash -c") || line.contains("sh -c") || line.contains("eval ") {
        return line.to_string();
    }
    let bytes = line.as_bytes();
    let mut out = String::with_capacity(line.len());
    let mut i = 0;
    let mut in_single = false;
    let mut in_double = false;
    let mut subst_depth: usize = 0;
    let mut in_backtick = false;
    while i < bytes.len() {
        let b = bytes[i];
        if in_single {
            if b == b'\'' {
                in_single = false;
            }
            i += 1;
            continue;
        }
        if in_double && subst_depth == 0 && !in_backtick {
            if b == b'\\' && i + 1 < bytes.len() {
                i += 2;
                continue;
            }
            if b == b'"' {
                in_double = false;
                out.push(' ');
                i += 1;
                continue;
            }
            if b == b'$' && i + 1 < bytes.len() && bytes[i + 1] == b'(' {
                subst_depth = 1;
                out.push_str("$(");
                i += 2;
                continue;
            }
            if b == b'`' {
                in_backtick = true;
                out.push('`');
                i += 1;
                continue;
            }
            i += 1;
            continue;
        }
        if in_backtick {
            out.push(b as char);
            if b == b'`' {
                in_backtick = false;
            }
            i += 1;
            continue;
        }
        if subst_depth > 0 {
            if b == b'(' {
                subst_depth += 1;
            } else if b == b')' {
                subst_depth -= 1;
            }
            out.push(b as char);
            i += 1;
            continue;
        }
        if b == b'\'' {
            in_single = true;
            out.push(' ');
            i += 1;
            continue;
        }
        if b == b'"' {
            in_double = true;
            out.push(' ');
            i += 1;
            continue;
        }
        out.push(b as char);
        i += 1;
    }
    out
}

struct ExecLine {
    text: String,
    guarded_bins: BTreeSet<String>,
}

/// Extract non-comment, non-heredoc lines from a script along with any binaries guarded
/// by enclosing `if/elif command -v <bin>` (or inline `command -v <bin> && ...`) checks.
fn executable_script_lines(text: &str, ext: &str) -> Vec<ExecLine> {
    static HEREDOC_RE: OnceLock<Regex> = OnceLock::new();
    static GUARD_BIN_RE: OnceLock<Regex> = OnceLock::new();
    let is_shell = matches!(ext, "sh" | "bash");
    let heredoc_re = HEREDOC_RE.get_or_init(|| {
        Regex::new(r#"(?:^|[^<])<<-?\s*['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?"#).unwrap()
    });
    let guard_bin_re = GUARD_BIN_RE.get_or_init(|| {
        Regex::new(r"\b(?:command\s+-v|which|type\s+-P|hash)\s+([A-Za-z0-9_.-]+)").unwrap()
    });

    let mut out = Vec::new();
    let mut heredoc_end: Option<String> = None;
    let mut guard_stack: Vec<Vec<String>> = Vec::new();

    for raw_line in text.lines() {
        let trimmed = raw_line.trim();
        if let Some(ref delim) = heredoc_end {
            if trimmed == delim {
                heredoc_end = None;
            }
            continue;
        }
        if trimmed.is_empty() || trimmed.starts_with('#') {
            continue;
        }

        if is_shell {
            let line_bins: Vec<String> = if trimmed.contains("! command -v")
                || trimmed.starts_with("if !")
                || trimmed.starts_with("elif !")
            {
                Vec::new()
            } else {
                guard_bin_re
                    .captures_iter(trimmed)
                    .filter_map(|c| c.get(1).map(|m| m.as_str().to_string()))
                    .collect()
            };

            let starts_if = trimmed.starts_with("if ") || trimmed.starts_with("if\t");
            let starts_elif = trimmed.starts_with("elif ") || trimmed.starts_with("elif\t");
            let starts_else =
                trimmed == "else" || trimmed.starts_with("else ") || trimmed.starts_with("else;");
            let ends_fi = trimmed == "fi"
                || trimmed.starts_with("fi ")
                || trimmed.starts_with("fi;")
                || trimmed.ends_with("; fi")
                || trimmed.ends_with(";fi");

            if starts_if && !ends_fi {
                guard_stack.push(line_bins.clone());
            } else if starts_elif {
                if let Some(top) = guard_stack.last_mut() {
                    *top = line_bins.clone();
                } else {
                    guard_stack.push(line_bins.clone());
                }
            } else if starts_else {
                if let Some(top) = guard_stack.last_mut() {
                    top.clear();
                }
            }

            let mut guarded_bins: BTreeSet<String> = guard_stack
                .iter()
                .flat_map(|v| v.iter().cloned())
                .collect();
            for b in &line_bins {
                guarded_bins.insert(b.clone());
            }

            out.push(ExecLine {
                text: trimmed.to_string(),
                guarded_bins,
            });

            if ends_fi && !starts_if {
                guard_stack.pop();
            }

            if let Some(cap) = heredoc_re.captures(trimmed) {
                if let Some(m) = cap.get(1) {
                    heredoc_end = Some(m.as_str().to_string());
                }
            }
        } else {
            out.push(ExecLine {
                text: trimmed.to_string(),
                guarded_bins: BTreeSet::new(),
            });
        }
    }
    out
}

fn build_retired_token_regex(retired: &BTreeSet<String>) -> Option<Regex> {
    if retired.is_empty() {
        return None;
    }
    let mut names: Vec<&str> = retired.iter().map(|s| s.as_str()).collect();
    names.sort_by(|a, b| b.len().cmp(&a.len()).then_with(|| a.cmp(b)));
    let alts: Vec<String> = names.into_iter().map(regex::escape).collect();
    Regex::new(&format!(
        r"(?:^|[^A-Za-z0-9_-])(?:{})(?:$|[^A-Za-z0-9_-])",
        alts.join("|")
    ))
    .ok()
}

fn is_claude_synced_dir(name: &str, dir: &Path) -> bool {
    if name != "synced" || !dir.is_dir() {
        return false;
    }
    fs::read_dir(dir)
        .ok()
        .map(|rd| {
            rd.flatten()
                .any(|e| e.file_name().to_string_lossy().starts_with(".bucket-"))
        })
        .unwrap_or(false)
}

fn scan_markdown_unredirected(
    root: &Path,
    label: &str,
    flavor: &str,
    ledger: &OwnedLedger,
    absent_tools: &[&CompiledTool],
    out: &mut Vec<Finding>,
) {
    let Ok(rd) = fs::read_dir(root) else {
        return;
    };
    let mut entries: Vec<_> = rd.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        let skill_dir = entry.path();
        if !skill_dir.is_dir() || skill_dir.is_symlink() {
            continue;
        }
        // Only audit skills owned and compiled by hov-skills (when a ledger exists);
        // unmanaged first-party symlinks/dirs are reported under unmanaged_orphans.
        if !ledger.skills.is_empty() && !ledger.skills.contains_key(&name) {
            continue;
        }

        // 1. Audit SKILL.md against all non-subagent *.md files in the skill (matching compiler.rs).
        let mut all_files = Vec::new();
        walk_files(&skill_dir, &mut all_files);
        let mut non_sub_md = Vec::new();
        let mut sub_md = Vec::new();
        for f in all_files {
            if f.extension().and_then(|s| s.to_str()) != Some("md") {
                continue;
            }
            let rel = f.strip_prefix(&skill_dir).unwrap();
            let rel_s = rel.to_string_lossy();
            if rel_s.starts_with("subagents/") {
                sub_md.push(f);
            } else {
                non_sub_md.push(f);
            }
        }

        let skill_md_path = skill_dir.join("SKILL.md");
        if let Ok(skill_text) = fs::read_to_string(&skill_md_path) {
            let has_note = skill_text.contains("**Local tooling on this machine")
                || skill_text.contains("<!-- hov-skills:local-tooling -->");
            let mut corpus_docs: Vec<(String, String)> = Vec::new();
            for mf in &non_sub_md {
                if let Ok(t) = fs::read_to_string(mf) {
                    let rel = mf.strip_prefix(&skill_dir).unwrap().display().to_string();
                    corpus_docs.push((rel, t));
                }
            }
            for tool in absent_tools {
                let first_match = corpus_docs.iter().find_map(|(rel, t)| {
                    if tool.matcher.is_match(t) {
                        let sample: String = t
                            .lines()
                            .find(|l| tool.matcher.is_match(l))
                            .unwrap_or("")
                            .trim()
                            .chars()
                            .take(90)
                            .collect();
                        Some((rel.clone(), sample))
                    } else {
                        None
                    }
                });
                let Some((matched_rel, sample)) = first_match else {
                    continue;
                };
                let covered = has_note && {
                    let redir = tool.redirect_for(flavor);
                    let key = redir.split(':').next().unwrap_or("").trim();
                    !key.is_empty() && skill_text.contains(key)
                };
                if !covered {
                    out.push(Finding {
                        location: format!("{label}:{name}/{matched_rel}"),
                        tool_id: tool.id.clone(),
                        sample,
                    });
                }
            }
        }

        // 2. Audit each subagents/*.md tightly against itself.
        for md in sub_md {
            let Ok(text) = fs::read_to_string(&md) else {
                continue;
            };
            let has_note = text.contains("**Local tooling on this machine")
                || text.contains("<!-- hov-skills:local-tooling -->");
            for tool in absent_tools {
                if tool.matcher.is_match(&text) {
                    let covered = has_note && {
                        let redir = tool.redirect_for(flavor);
                        let key = redir.split(':').next().unwrap_or("").trim();
                        !key.is_empty() && text.contains(key)
                    };
                    if !covered {
                        let sample = text
                            .lines()
                            .find(|l| tool.matcher.is_match(l))
                            .unwrap_or("")
                            .trim()
                            .chars()
                            .take(90)
                            .collect();
                        out.push(Finding {
                            location: format!(
                                "{label}:{}/{}",
                                name,
                                md.strip_prefix(&skill_dir).unwrap().display()
                            ),
                            tool_id: tool.id.clone(),
                            sample,
                        });
                    }
                }
            }
        }
    }
}

fn walk_files(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<_> = rd.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for e in entries {
        let n = e.file_name().to_string_lossy().to_string();
        if n == ".base" || n == ".git" || n == "__pycache__" || n == "node_modules" {
            continue;
        }
        let p = e.path();
        if p.is_dir() {
            walk_files(&p, out);
        } else if p.is_file() {
            out.push(p);
        }
    }
}

/// Enumerate active plugin skills under `<plugins_cache>/<marketplace>/<plugin>/<version>/skills/<name>/SKILL.md`.
///
/// Deliberately avoids a recursive walk of the entire plugin cache: plugin versions ship
/// `node_modules/`, `tests/`, `experiments/` fixtures with non-skill `SKILL.md` files, temp
/// clone directories (`temp_*`), and superseded `.orphaned_at` versions awaiting Claude Code's
/// own GC. Checking the fixed plugin layout touches ~dozens of dirs instead of tens of thousands
/// of files and prevents false collision alerts.
fn collect_plugin_cache_skills(pc: &Path) -> Vec<(String, String)> {
    let mut out = Vec::new();
    let sorted_dirs = |dir: &Path| -> Vec<PathBuf> {
        let Ok(rd) = fs::read_dir(dir) else {
            return Vec::new();
        };
        let mut entries: Vec<_> = rd.flatten().collect();
        entries.sort_by_key(|e| e.file_name());
        entries
            .into_iter()
            .filter_map(|e| {
                let name = e.file_name().to_string_lossy().to_string();
                if name.starts_with('.') || name.starts_with("temp_") {
                    return None;
                }
                let p = e.path();
                p.is_dir().then_some(p)
            })
            .collect()
    };

    for mp_dir in sorted_dirs(pc) {
        for plugin_dir in sorted_dirs(&mp_dir) {
            for ver_dir in sorted_dirs(&plugin_dir) {
                if ver_dir.join(".orphaned_at").exists() {
                    continue;
                }
                let skills_dir = ver_dir.join("skills");
                if !skills_dir.is_dir() {
                    continue;
                }
                for sk_dir in sorted_dirs(&skills_dir) {
                    let sk_md = sk_dir.join("SKILL.md");
                    if sk_md.is_file() {
                        if let Some(sk_name) = sk_dir.file_name().and_then(|s| s.to_str()) {
                            let rel = sk_md
                                .strip_prefix(pc)
                                .unwrap_or(&sk_md)
                                .display()
                                .to_string();
                            out.push((sk_name.to_string(), rel));
                        }
                    }
                }
            }
        }
    }
    out
}

pub fn run_doctor(
    manifest: &ManifestFile,
    tools: &[CompiledTool],
    retired: &BTreeSet<String>,
) -> Result<DoctorReport, String> {
    let mut report = DoctorReport::default();
    let absent_tools: Vec<&CompiledTool> = tools.iter().filter(|t| !t.present).collect();
    let state_dir = expand_tilde(
        manifest
            .state_dir
            .as_deref()
            .unwrap_or("~/.local/state/hov-skills"),
    );
    let jsm_install_re = Regex::new(r"\bjsm\s+install\b").unwrap();
    let retired_token_re = build_retired_token_regex(retired);
    let unmanaged_allow: BTreeSet<String> = manifest.unmanaged_allow.iter().cloned().collect();

    let mut target_skill_names: BTreeSet<String> = BTreeSet::new();
    let first_target = manifest.targets.first().map(|t| t.name.as_str()).unwrap_or("");

    for target in &manifest.targets {
        let tdir = expand_tilde(&target.dir);
        if !tdir.exists() {
            continue;
        }
        let ledger_path = state_dir.join(format!("owned.{}.json", target.name));
        let ledger: OwnedLedger = if ledger_path.is_file() {
            serde_json::from_str(&fs::read_to_string(&ledger_path).unwrap_or_default())
                .unwrap_or_default()
        } else {
            OwnedLedger::default()
        };

        scan_markdown_unredirected(
            &tdir,
            &target.name,
            &target.flavor,
            &ledger,
            &absent_tools,
            &mut report.unredirected_markdown,
        );

        if let Ok(rd) = fs::read_dir(&tdir) {
            let mut entries: Vec<_> = rd.flatten().collect();
            entries.sort_by_key(|e| e.file_name());
            for entry in entries {
                let name = entry.file_name().to_string_lossy().to_string();
                if name.starts_with('.') {
                    continue;
                }
                let p = entry.path();
                if is_claude_synced_dir(&name, &p) {
                    continue;
                }
                target_skill_names.insert(name.clone());
                if !ledger.skills.contains_key(&name) {
                    if p.is_symlink() {
                        if p.exists() {
                            report.first_party_symlinks.push(OrphanFinding {
                                target: target.name.clone(),
                                skill: name.clone(),
                                kind: "symlink".to_string(),
                            });
                        } else {
                            report.unmanaged_orphans.push(OrphanFinding {
                                target: target.name.clone(),
                                skill: name.clone(),
                                kind: "broken_symlink".to_string(),
                            });
                        }
                    } else if !unmanaged_allow.contains(&name) {
                        let kind = if p.is_dir() {
                            "dir".to_string()
                        } else {
                            "file".to_string()
                        };
                        report.unmanaged_orphans.push(OrphanFinding {
                            target: target.name.clone(),
                            skill: name.clone(),
                            kind,
                        });
                    }
                }

                if target.name == first_target && p.is_dir() {
                    let scripts_dir = p.join("scripts");
                    if scripts_dir.is_dir() {
                        let mut sfiles = Vec::new();
                        walk_files(&scripts_dir, &mut sfiles);
                        for sf in sfiles {
                            let ext = sf.extension().and_then(|s| s.to_str()).unwrap_or("");
                            if !matches!(ext, "sh" | "bash" | "py") {
                                continue;
                            }
                            let Ok(text) = fs::read_to_string(&sf) else {
                                continue;
                            };
                            let rel = sf.strip_prefix(&p).unwrap().display().to_string();
                            let exec_lines = executable_script_lines(&text, ext);

                            let mut dynamic_jsm_install = false;
                            let mut direct_retired_install: Option<String> = None;
                            for l in &exec_lines {
                                if jsm_install_re.is_match(&l.text)
                                    && !is_pure_print_line(&l.text)
                                    && !l.text.contains("grep ")
                                    && !is_caveat_or_ignored(&l.text)
                                {
                                    if let Some(ref rre) = retired_token_re {
                                        if rre.is_match(&l.text) {
                                            direct_retired_install = Some(l.text.clone());
                                            break;
                                        }
                                    }
                                    if l.text.contains('$') {
                                        dynamic_jsm_install = true;
                                    }
                                }
                            }
                            if let Some(sample) = direct_retired_install {
                                report.jsm_installer_scripts.push(Finding {
                                    location: format!("{name}/{rel}"),
                                    tool_id: "jsm-install-retired".to_string(),
                                    sample: sample.chars().take(90).collect(),
                                });
                            } else if dynamic_jsm_install {
                                if let Some(ref rre) = retired_token_re {
                                    if let Some(hit) = exec_lines.iter().find(|l| {
                                        !is_pure_print_line(&l.text)
                                            && !is_caveat_or_ignored(&l.text)
                                            && !is_dotfile_existence_probe(&l.text)
                                            && l.guarded_bins.is_empty()
                                            && rre.is_match(&l.text)
                                    }) {
                                        report.jsm_installer_scripts.push(Finding {
                                            location: format!("{name}/{rel}"),
                                            tool_id: "jsm-install-retired".to_string(),
                                            sample: hit.text.chars().take(90).collect(),
                                        });
                                    }
                                }
                            }
                            for tool in &absent_tools {
                                let Some(ref sre) = tool.script_matcher else {
                                    continue;
                                };
                                if tool.id == "cass" && is_dual_engine_cass_fallback(&text) {
                                    continue;
                                }
                                if let Some(hit) = exec_lines.iter().find(|l| {
                                    let guarded = tool
                                        .spec
                                        .binaries
                                        .iter()
                                        .any(|b| l.guarded_bins.contains(b));
                                    if guarded
                                        || is_caveat_or_ignored(&l.text)
                                        || is_pure_print_line(&l.text)
                                        || (tool.id == "agent_mail"
                                            && is_dotfile_existence_probe(&l.text))
                                    {
                                        return false;
                                    }
                                    let candidate = if matches!(ext, "sh" | "bash") {
                                        strip_non_exec_shell_quotes(&l.text)
                                    } else {
                                        l.text.clone()
                                    };
                                    sre.is_match(&candidate)
                                }) {
                                    report.unguarded_scripts.push(Finding {
                                        location: format!("{name}/{rel}"),
                                        tool_id: tool.id.clone(),
                                        sample: hit.text.chars().take(90).collect(),
                                    });
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // 2. Overlay self-hygiene: scan our own overlays for stale absent-tool commands
    for ov_raw in &manifest.overlay_dirs {
        let ov_root = expand_tilde(ov_raw);
        if !ov_root.is_dir() {
            continue;
        }
        let mut files = Vec::new();
        walk_files(&ov_root, &mut files);
        for f in files {
            let Ok(text) = fs::read_to_string(&f) else {
                continue;
            };
            let rel = f.strip_prefix(&ov_root).unwrap().display().to_string();
            // For declarative overlay.toml files, scan ONLY inserted/replacement content
            // (never `find = ...` anchors that are removing dead upstream text!).
            let scan_text: String = if f.file_name().and_then(|s| s.to_str()) == Some("overlay.toml") {
                match toml::from_str::<OverlaySpec>(&text) {
                    Ok(spec) => {
                        let mut buf = String::new();
                        for ins in &spec.insert {
                            if let Some(c) = &ins.content {
                                buf.push_str(c);
                                buf.push('\n');
                            }
                        }
                        for rep in &spec.replace {
                            buf.push_str(&rep.replace);
                            buf.push('\n');
                        }
                        buf
                    }
                    Err(_) => text,
                }
            } else {
                text
            };
            for tool in &absent_tools {
                let Some(ref sre) = tool.script_matcher else {
                    continue;
                };
                if tool.id == "cass" && is_dual_engine_cass_fallback(&scan_text) {
                    continue;
                }
                if let Some(line) = scan_text.lines().find(|l| {
                    let t = l.trim();
                    !t.starts_with('#') && !is_caveat_or_ignored(t) && sre.is_match(t)
                }) {
                    report.stale_overlays.push(Finding {
                        location: format!("overlay:{rel}"),
                        tool_id: tool.id.clone(),
                        sample: line.trim().chars().take(90).collect(),
                    });
                }
            }
        }
    }

    // 3. Version lag check against jsm.db (read-only sqlite3 query)
    if let Some(db_raw) = &manifest.jsm_db {
        let db_path = expand_tilde(db_raw);
        if db_path.is_file() {
            if let Ok(out) = Command::new("sqlite3")
                .args([
                    "-readonly",
                    "-separator",
                    "\t",
                    &db_path.display().to_string(),
                    "SELECT name, version_number FROM installed_skills;",
                ])
                .output()
            {
                let mut installed_vers: BTreeMap<String, i64> = BTreeMap::new();
                for line in String::from_utf8_lossy(&out.stdout).lines() {
                    let mut parts = line.split('\t');
                    if let (Some(n), Some(v)) = (parts.next(), parts.next()) {
                        if let Ok(vn) = v.trim().parse::<i64>() {
                            installed_vers.insert(n.to_string(), vn);
                        }
                    }
                }
                for ov_raw in &manifest.overlay_dirs {
                    let ov_root = expand_tilde(ov_raw);
                    let Ok(rd) = fs::read_dir(&ov_root) else {
                        continue;
                    };
                    let mut entries: Vec<_> = rd.flatten().collect();
                    entries.sort_by_key(|e| e.file_name());
                    for e in entries {
                        let sk = e.file_name().to_string_lossy().to_string();
                        let vf = e.path().join(".base/VERSION");
                        if vf.is_file() {
                            if let Ok(ov_v) = fs::read_to_string(&vf)
                                .unwrap_or_default()
                                .trim()
                                .parse::<i64>()
                            {
                                if let Some(&inst_v) = installed_vers.get(&sk) {
                                    if inst_v > ov_v {
                                        report.version_lag.push(VersionLag {
                                            skill: sk,
                                            overlay_version: ov_v,
                                            installed_version: inst_v,
                                        });
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // 4. Read-only plugin collision audit (active plugin skills only)
    if let Some(pc_raw) = &manifest.plugins_cache {
        let pc = expand_tilde(pc_raw);
        if pc.is_dir() {
            let mut seen = BTreeSet::new();
            for (sk_name, rel) in collect_plugin_cache_skills(&pc) {
                if target_skill_names.contains(&sk_name) && seen.insert(sk_name.clone()) {
                    report
                        .plugin_collisions
                        .push(format!("{sk_name} (also in plugin cache: {rel})"));
                }
            }
        }
    }

    Ok(report)
}
