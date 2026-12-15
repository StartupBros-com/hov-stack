use crate::config::{
    expand_tilde, load_lockfile_names, CompiledTool, ManifestFile, OverlaySpec, TargetSpec,
};
use crate::lock::{write_atomic_synced, StateLock};
use regex::Regex;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OwnedEntry {
    pub source: String,
    pub mode: String, // "compile" | "symlink"
    pub sha256: String,
    #[serde(default)]
    pub symlink_target: Option<String>,
}

#[derive(Debug, Default, Serialize, Deserialize)]
pub struct OwnedLedger {
    pub version: u32,
    pub target_dir: String,
    pub skills: BTreeMap<String, OwnedEntry>,
}

#[derive(Debug, Default, Serialize)]
pub struct CompileStats {
    pub targets_processed: usize,
    pub skills_compiled: usize,
    pub skills_unchanged: usize,
    pub skills_symlinked: usize,
    pub skills_removed: usize,
    pub skills_skipped_retired: usize,
    pub skills_skipped_unowned_collision: usize,
    pub subagents_localized: usize,
    pub skill_mds_localized: usize,
    pub tier1_applied: usize,
    pub tier2_applied: usize,
    pub tier3_applied: usize,
    pub tier3_fast_path: usize,
    pub tier3_merged: usize,
    pub tier3_conflicts: Vec<String>,
    pub anchor_errors: Vec<String>,
    pub collisions: Vec<String>,
    pub drifted: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct DiscoveredSkill {
    pub name: String,
    pub source: String,
    pub mode: String,
    pub upstream_dir: PathBuf,
}

pub fn discover_sources(
    manifest: &ManifestFile,
    retired: &BTreeSet<String>,
    stats: &mut CompileStats,
) -> Result<BTreeMap<String, Vec<DiscoveredSkill>>, String> {
    let mut by_source: BTreeMap<String, Vec<DiscoveredSkill>> = BTreeMap::new();
    for src in &manifest.sources {
        let dir = expand_tilde(&src.dir);
        if !dir.exists() {
            continue;
        }
        let allow_set: Option<BTreeSet<String>> = match &src.lockfile {
            Some(lf) => {
                let p = expand_tilde(lf);
                if p.exists() {
                    Some(load_lockfile_names(&p)?)
                } else {
                    Some(BTreeSet::new())
                }
            }
            None => None,
        };
        let mut entries = Vec::new();
        let read_dir = fs::read_dir(&dir)
            .map_err(|e| format!("failed reading source dir {}: {e}", dir.display()))?;
        let mut names: Vec<(String, PathBuf)> = Vec::new();
        for entry in read_dir.flatten() {
            let fname = entry.file_name().to_string_lossy().to_string();
            if fname.starts_with('.') {
                continue;
            }
            if let Some(ref allow) = allow_set {
                if !allow.contains(&fname) {
                    continue;
                }
            }
            let path = entry.path();
            if path.is_dir() {
                names.push((fname, path));
            }
        }
        names.sort_by(|a, b| a.0.cmp(&b.0));
        for (name, path) in names {
            if retired.contains(&name) {
                stats.skills_skipped_retired += 1;
                continue;
            }
            entries.push(DiscoveredSkill {
                name,
                source: src.name.clone(),
                mode: src.mode.clone(),
                upstream_dir: path,
            });
        }
        by_source.insert(src.name.clone(), entries);
    }
    Ok(by_source)
}

pub fn collect_tree_files(
    root: &Path,
    cur: &Path,
    out: &mut BTreeMap<PathBuf, (Vec<u8>, u32)>,
) -> Result<(), String> {
    let mut entries: Vec<_> = fs::read_dir(cur)
        .map_err(|e| format!("read_dir {}: {e}", cur.display()))?
        .flatten()
        .collect();
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let fname = entry.file_name();
        let name_s = fname.to_string_lossy();
        if name_s == "__pycache__" || name_s == ".git" || name_s.ends_with(".pyc") {
            continue;
        }
        let path = entry.path();
        let meta = fs::symlink_metadata(&path)
            .map_err(|e| format!("metadata {}: {e}", path.display()))?;
        if meta.is_dir() {
            collect_tree_files(root, &path, out)?;
        } else if meta.is_file() {
            let rel = path.strip_prefix(root).unwrap().to_path_buf();
            let bytes = fs::read(&path).map_err(|e| format!("read {}: {e}", path.display()))?;
            #[cfg(unix)]
            let mode = {
                use std::os::unix::fs::PermissionsExt;
                meta.permissions().mode() & 0o777
            };
            #[cfg(not(unix))]
            let mode = 0o644;
            out.insert(rel, (bytes, mode));
        }
    }
    Ok(())
}

pub fn split_frontmatter(text: &str) -> (Option<&str>, &str) {
    if !text.starts_with("---\n") && !text.starts_with("---\r\n") {
        return (None, text);
    }
    let after_open = if text.starts_with("---\r\n") { 5 } else { 4 };
    let rest = &text[after_open..];
    for (idx, line) in rest.split_inclusive('\n').scan(0usize, |pos, l| {
        let start = *pos;
        *pos += l.len();
        Some((start, l))
    }) {
        let trimmed = line.trim_end_matches(&['\r', '\n'][..]);
        if trimmed == "---" {
            let end_of_fm = after_open + idx + line.len();
            return (Some(&text[..end_of_fm]), &text[end_of_fm..]);
        }
    }
    (None, text)
}

pub fn insert_after_frontmatter(text: &str, block: &str) -> String {
    let block_clean = block.trim_matches('\n');
    let (fm, body) = split_frontmatter(text);
    match fm {
        Some(head) => {
            let body_trimmed = body.trim_start_matches('\n');
            format!("{head}\n{block_clean}\n\n{body_trimmed}")
        }
        None => {
            let body_trimmed = text.trim_start_matches('\n');
            format!("{block_clean}\n\n{body_trimmed}")
        }
    }
}

pub fn synthesize_scoped_note(
    text: &str,
    absent_tools: &[&CompiledTool],
    flavor: &str,
) -> Option<String> {
    if text.contains("<!-- hov-skills:local-tooling -->")
        || text.contains("**Local tooling on this machine")
    {
        return None;
    }
    let mut bullets: Vec<String> = Vec::new();
    let mut seen_redirects: BTreeSet<String> = BTreeSet::new();
    for tool in absent_tools {
        if tool.matcher.is_match(text) {
            let redir = tool.redirect_for(flavor).trim();
            if !redir.is_empty() && seen_redirects.insert(redir.to_string()) {
                bullets.push(redir.to_string());
            }
        }
    }
    if bullets.is_empty() {
        return None;
    }
    if bullets.len() == 1 {
        Some(format!("> **Local tooling on this machine.** {}", bullets[0]))
    } else {
        let mut out = String::from("> **Local tooling on this machine.**\n");
        for b in bullets {
            out.push_str("> - ");
            out.push_str(&b);
            out.push('\n');
        }
        Some(out.trim_end().to_string())
    }
}

fn run_git_merge_file(
    upstream: &[u8],
    base: &[u8],
    overlay: &[u8],
) -> Result<(Vec<u8>, bool), String> {
    let tmp = std::env::temp_dir().join(format!(
        "hov-skills-merge-{}-{}",
        std::process::id(),
        &sha256_hex(upstream)[..8]
    ));
    let _ = fs::create_dir_all(&tmp);
    let f_cur = tmp.join("cur");
    let f_base = tmp.join("base");
    let f_ov = tmp.join("ov");
    fs::write(&f_ov, overlay).map_err(|e| format!("write merge ov: {e}"))?;
    fs::write(&f_base, base).map_err(|e| format!("write merge base: {e}"))?;
    fs::write(&f_cur, upstream).map_err(|e| format!("write merge cur: {e}"))?;

    let output = Command::new("git")
        .args(["merge-file", "-p", "--ours"])
        .arg(&f_ov)
        .arg(&f_base)
        .arg(&f_cur)
        .output()
        .map_err(|e| format!("git merge-file failed to spawn: {e}"))?;

    let _ = fs::remove_dir_all(&tmp);
    let had_conflict = !output.status.success();
    Ok((output.stdout, had_conflict))
}

fn apply_overlays_for_skill(
    skill_name: &str,
    overlay_dirs: &[PathBuf],
    files: &mut BTreeMap<PathBuf, (Vec<u8>, u32)>,
    stats: &mut CompileStats,
) -> Result<(), String> {
    let mut applied_files: BTreeSet<PathBuf> = BTreeSet::new();

    for ov_root in overlay_dirs {
        let skill_ov = ov_root.join(skill_name);
        if !skill_ov.is_dir() {
            continue;
        }

        // 1. Tier 1/2 declarative overlay.toml
        let spec_path = skill_ov.join("overlay.toml");
        if spec_path.is_file() {
            let raw = fs::read_to_string(&spec_path)
                .map_err(|e| format!("read {}: {e}", spec_path.display()))?;
            let spec: OverlaySpec = toml::from_str(&raw)
                .map_err(|e| format!("parse {}: {e}", spec_path.display()))?;

            for ins in &spec.insert {
                let rel = PathBuf::from(&ins.file);
                let Some((bytes, _mode)) = files.get_mut(&rel) else {
                    stats.anchor_errors.push(format!(
                        "{skill_name}/{}: target file missing for insert",
                        ins.file
                    ));
                    continue;
                };
                let content = if let Some(cf) = &ins.content_file {
                    fs::read_to_string(skill_ov.join(cf))
                        .map_err(|e| format!("read insert content_file {cf}: {e}"))?
                } else {
                    ins.content.clone().unwrap_or_default()
                };
                let text = String::from_utf8_lossy(bytes).to_string();
                let updated = match ins.position.as_str() {
                    "after_frontmatter" => insert_after_frontmatter(&text, &content),
                    "top" => format!("{}\n\n{}", content.trim_matches('\n'), text),
                    "bottom" => format!("{}\n\n{}\n", text.trim_end(), content.trim_matches('\n')),
                    "after_anchor" => {
                        let anchor = ins.anchor.as_deref().unwrap_or("");
                        if let Some(pos) = text.find(anchor) {
                            let end = pos + anchor.len();
                            format!(
                                "{}\n\n{}\n{}",
                                &text[..end],
                                content.trim_matches('\n'),
                                &text[end..]
                            )
                        } else {
                            stats.anchor_errors.push(format!(
                                "{skill_name}/{}: insert anchor not found: {:?}",
                                ins.file, anchor
                            ));
                            text
                        }
                    }
                    other => {
                        stats.anchor_errors.push(format!(
                            "{skill_name}/{}: unknown insert position '{other}'",
                            ins.file
                        ));
                        text
                    }
                };
                *bytes = updated.into_bytes();
                stats.tier1_applied += 1;
            }

            for rep in &spec.replace {
                let rel = PathBuf::from(&rep.file);
                let Some((bytes, _mode)) = files.get_mut(&rel) else {
                    stats.anchor_errors.push(format!(
                        "{skill_name}/{}: target file missing for replace",
                        rep.file
                    ));
                    continue;
                };
                let text = String::from_utf8_lossy(bytes).to_string();
                if rep.regex {
                    let re = Regex::new(&rep.find).map_err(|e| {
                        format!("{skill_name}/{}: invalid replace regex: {e}", rep.file)
                    })?;
                    let matches = re.find_iter(&text).count();
                    let ok = if rep.count == 0 {
                        matches >= 1
                    } else {
                        matches == rep.count
                    };
                    if !ok {
                        stats.anchor_errors.push(format!(
                            "{skill_name}/{}: regex replace expected {} match(es), found {} for {:?}",
                            rep.file,
                            rep.count,
                            matches,
                            &rep.find[..rep.find.len().min(60)]
                        ));
                        continue;
                    }
                    let updated = re.replace_all(&text, rep.replace.as_str()).into_owned();
                    *bytes = updated.into_bytes();
                } else {
                    let matches = text.matches(&rep.find).count();
                    let ok = if rep.count == 0 {
                        matches >= 1
                    } else {
                        matches == rep.count
                    };
                    if !ok {
                        stats.anchor_errors.push(format!(
                            "{skill_name}/{}: replace expected {} match(es), found {} for {:?}",
                            rep.file,
                            rep.count,
                            matches,
                            &rep.find[..rep.find.len().min(60)]
                        ));
                        continue;
                    }
                    let updated = text.replace(&rep.find, &rep.replace);
                    *bytes = updated.into_bytes();
                }
                stats.tier2_applied += 1;
            }
        }

        // 2. Standalone Tier 1 preamble.md shorthand
        let preamble_path = skill_ov.join("preamble.md");
        if preamble_path.is_file() {
            let rel = PathBuf::from("SKILL.md");
            if let Some((bytes, _mode)) = files.get_mut(&rel) {
                let content = fs::read_to_string(&preamble_path)
                    .map_err(|e| format!("read {}: {e}", preamble_path.display()))?;
                let text = String::from_utf8_lossy(bytes).to_string();
                *bytes = insert_after_frontmatter(&text, &content).into_bytes();
                stats.tier1_applied += 1;
            }
        }

        // 3. Tier 3 whole-file overlays + host-added files
        let mut ov_files: BTreeMap<PathBuf, (Vec<u8>, u32)> = BTreeMap::new();
        collect_tree_files(&skill_ov, &skill_ov, &mut ov_files)?;
        for (rel, (ov_bytes, ov_mode)) in ov_files {
            if let Some(first) = rel.components().next() {
                let s = first.as_os_str().to_string_lossy();
                if s == ".base" || s == "overlay.toml" || s == "preamble.md" {
                    continue;
                }
            }
            if !applied_files.insert(rel.clone()) {
                continue;
            }
            let base_path = skill_ov.join(".base").join(&rel);
            if base_path.is_file() {
                let base_bytes = fs::read(&base_path)
                    .map_err(|e| format!("read base {}: {e}", base_path.display()))?;
                if let Some((up_bytes, up_mode)) = files.get(&rel).cloned() {
                    stats.tier3_applied += 1;
                    if up_bytes == base_bytes {
                        stats.tier3_fast_path += 1;
                        let mode = if ov_mode & 0o111 != 0 {
                            ov_mode
                        } else {
                            up_mode
                        };
                        files.insert(rel, (ov_bytes, mode));
                    } else {
                        stats.tier3_merged += 1;
                        let (merged, conflict) =
                            run_git_merge_file(&up_bytes, &base_bytes, &ov_bytes)?;
                        if conflict {
                            stats
                                .tier3_conflicts
                                .push(format!("{skill_name}/{}", rel.display()));
                        }
                        let mode = if ov_mode & 0o111 != 0 {
                            ov_mode
                        } else {
                            up_mode
                        };
                        files.insert(rel, (merged, mode));
                    }
                } else {
                    stats.tier3_applied += 1;
                    files.insert(rel, (ov_bytes, ov_mode));
                }
            } else {
                stats.tier3_applied += 1;
                stats.tier3_fast_path += 1;
                files.insert(rel, (ov_bytes, ov_mode));
            }
        }
    }
    Ok(())
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(bytes);
    format!("{:x}", h.finalize())
}

pub fn hash_compiled_tree(files: &BTreeMap<PathBuf, (Vec<u8>, u32)>) -> String {
    let mut h = Sha256::new();
    for (rel, (bytes, mode)) in files {
        h.update(rel.to_string_lossy().as_bytes());
        h.update([0u8]);
        h.update(mode.to_le_bytes());
        h.update((bytes.len() as u64).to_le_bytes());
        h.update(bytes);
    }
    format!("{:x}", h.finalize())
}

fn write_tree_atomically(
    target_root: &Path,
    skill_name: &str,
    files: &BTreeMap<PathBuf, (Vec<u8>, u32)>,
) -> Result<(), String> {
    let pid = std::process::id();
    let tmp_dir = target_root.join(format!(".hov-tmp-{skill_name}-{pid}"));
    let old_dir = target_root.join(format!(".hov-old-{skill_name}-{pid}"));
    let dst_dir = target_root.join(skill_name);

    if tmp_dir.exists() {
        let _ = fs::remove_dir_all(&tmp_dir);
    }
    fs::create_dir_all(&tmp_dir).map_err(|e| format!("mkdir {}: {e}", tmp_dir.display()))?;

    for (rel, (bytes, mode)) in files {
        let out_path = tmp_dir.join(rel);
        if let Some(parent) = out_path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("mkdir {}: {e}", parent.display()))?;
        }
        let mut f = fs::File::create(&out_path)
            .map_err(|e| format!("create {}: {e}", out_path.display()))?;
        f.write_all(bytes)
            .map_err(|e| format!("write {}: {e}", out_path.display()))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&out_path, fs::Permissions::from_mode(*mode));
        }
    }

    if dst_dir.exists() || dst_dir.is_symlink() {
        if old_dir.exists() {
            let _ = fs::remove_dir_all(&old_dir);
        }
        fs::rename(&dst_dir, &old_dir)
            .map_err(|e| format!("rename old {}: {e}", dst_dir.display()))?;
    }
    if let Err(e) = fs::rename(&tmp_dir, &dst_dir) {
        if old_dir.exists() {
            let _ = fs::rename(&old_dir, &dst_dir);
        }
        return Err(format!("rename new {}: {e}", dst_dir.display()));
    }
    if old_dir.is_symlink() {
        let _ = fs::remove_file(&old_dir);
    } else if old_dir.exists() {
        let _ = fs::remove_dir_all(&old_dir);
    }
    Ok(())
}

pub fn compile_all(
    manifest: &ManifestFile,
    tools: &[CompiledTool],
    retired: &BTreeSet<String>,
    dry_run: bool,
    adopt: bool,
) -> Result<CompileStats, String> {
    let mut stats = CompileStats::default();
    let absent_tools: Vec<&CompiledTool> = tools.iter().filter(|t| !t.present).collect();
    let overlay_dirs: Vec<PathBuf> = manifest.overlay_dirs.iter().map(|s| expand_tilde(s)).collect();
    let state_dir = expand_tilde(
        manifest
            .state_dir
            .as_deref()
            .unwrap_or("~/.local/state/hov-skills"),
    );

    let _lock = if !dry_run {
        Some(StateLock::acquire(&state_dir, Duration::from_secs(120))?)
    } else {
        None
    };

    let discovered = discover_sources(manifest, retired, &mut stats)?;

    for target in &manifest.targets {
        stats.targets_processed += 1;
        compile_target(
            target,
            &discovered,
            &absent_tools,
            &overlay_dirs,
            &state_dir,
            dry_run,
            adopt,
            &mut stats,
        )?;
    }
    Ok(stats)
}

#[allow(clippy::too_many_arguments)]
fn compile_target(
    target: &TargetSpec,
    discovered: &BTreeMap<String, Vec<DiscoveredSkill>>,
    absent_tools: &[&CompiledTool],
    overlay_dirs: &[PathBuf],
    state_dir: &Path,
    dry_run: bool,
    adopt: bool,
    stats: &mut CompileStats,
) -> Result<(), String> {
    let target_dir = expand_tilde(&target.dir);
    if !dry_run {
        fs::create_dir_all(&target_dir)
            .map_err(|e| format!("mkdir target {}: {e}", target_dir.display()))?;
    }

    let ledger_path = state_dir.join(format!("owned.{}.json", target.name));
    let prev_ledger: OwnedLedger = if ledger_path.is_file() {
        serde_json::from_str(&fs::read_to_string(&ledger_path).unwrap_or_default())
            .unwrap_or_default()
    } else {
        OwnedLedger {
            version: 1,
            target_dir: target_dir.display().to_string(),
            skills: BTreeMap::new(),
        }
    };

    let only_set: Option<BTreeSet<&str>> = if target.only.is_empty() {
        None
    } else {
        Some(target.only.iter().map(|s| s.as_str()).collect())
    };

    let mut desired: BTreeMap<String, &DiscoveredSkill> = BTreeMap::new();
    let source_names: Vec<String> = if target.sources.is_empty() {
        discovered.keys().cloned().collect()
    } else {
        target.sources.clone()
    };

    for sname in &source_names {
        let Some(skills) = discovered.get(sname) else {
            continue;
        };
        for sk in skills {
            if let Some(ref only) = only_set {
                if !only.contains(sk.name.as_str()) {
                    continue;
                }
            }
            if desired.contains_key(&sk.name) {
                stats.collisions.push(format!(
                    "target {}: skill '{}' from '{}' shadowed by earlier source",
                    target.name, sk.name, sk.source
                ));
                continue;
            }
            desired.insert(sk.name.clone(), sk);
        }
    }

    let mut next_ledger = OwnedLedger {
        version: 1,
        target_dir: target_dir.display().to_string(),
        skills: BTreeMap::new(),
    };

    for (name, sk) in &desired {
        let dst = target_dir.join(name);
        let was_owned = prev_ledger.skills.contains_key(name);
        let exists_on_disk = dst.exists() || dst.is_symlink();

        if exists_on_disk && !was_owned && !adopt {
            stats.skills_skipped_unowned_collision += 1;
            stats.collisions.push(format!(
                "target {}: refusing to overwrite unowned entry {} (pass --adopt to take ownership)",
                target.name,
                dst.display()
            ));
            continue;
        }

        if sk.mode == "symlink" {
            let link_target = sk.upstream_dir.display().to_string();
            let same = prev_ledger
                .skills
                .get(name)
                .and_then(|e| e.symlink_target.as_deref())
                == Some(link_target.as_str())
                && dst.is_symlink()
                && fs::read_link(&dst).ok().as_deref() == Some(sk.upstream_dir.as_path());
            if same {
                stats.skills_unchanged += 1;
            } else {
                stats.skills_symlinked += 1;
                stats
                    .drifted
                    .push(format!("{}:{name} (symlink out of sync)", target.name));
                if !dry_run {
                    if dst.is_symlink() {
                        let _ = fs::remove_file(&dst);
                    } else if dst.is_dir() {
                        let _ = fs::remove_dir_all(&dst);
                    }
                    #[cfg(unix)]
                    std::os::unix::fs::symlink(&sk.upstream_dir, &dst)
                        .map_err(|e| format!("symlink {}: {e}", dst.display()))?;
                }
            }
            next_ledger.skills.insert(
                name.clone(),
                OwnedEntry {
                    source: sk.source.clone(),
                    mode: "symlink".to_string(),
                    sha256: sha256_hex(link_target.as_bytes()),
                    symlink_target: Some(link_target),
                },
            );
            continue;
        }

        let mut files: BTreeMap<PathBuf, (Vec<u8>, u32)> = BTreeMap::new();
        collect_tree_files(&sk.upstream_dir, &sk.upstream_dir, &mut files)?;

        apply_overlays_for_skill(name, overlay_dirs, &mut files, stats)?;

        // For SKILL.md, scan all non-subagent markdown files in the skill (SKILL.md,
        // AGENTS.md, references/*.md) so redirects cover linked docs and companion
        // instructions too; subagents/*.md each stay tightly scoped to their own file.
        let mut skill_md_corpus = String::new();
        for (rel, (bytes, _mode)) in &files {
            let s = rel.to_string_lossy();
            if s.ends_with(".md") && !s.starts_with("subagents/") {
                skill_md_corpus.push_str(&String::from_utf8_lossy(bytes));
                skill_md_corpus.push('\n');
            }
        }
        if let Some((bytes, _mode)) = files.get_mut(Path::new("SKILL.md")) {
            let text = String::from_utf8_lossy(bytes).to_string();
            if !text.contains("<!-- hov-skills:local-tooling -->")
                && !text.contains("**Local tooling on this machine")
            {
                if let Some(note) =
                    synthesize_scoped_note(&skill_md_corpus, absent_tools, &target.flavor)
                {
                    *bytes = insert_after_frontmatter(&text, &note).into_bytes();
                    stats.skill_mds_localized += 1;
                }
            }
        }

        let subagent_targets: Vec<PathBuf> = files
            .keys()
            .filter(|rel| {
                let s = rel.to_string_lossy();
                s.starts_with("subagents/") && s.ends_with(".md")
            })
            .cloned()
            .collect();

        for rel in subagent_targets {
            if let Some((bytes, _mode)) = files.get_mut(&rel) {
                let text = String::from_utf8_lossy(bytes).to_string();
                if let Some(note) = synthesize_scoped_note(&text, absent_tools, &target.flavor) {
                    *bytes = insert_after_frontmatter(&text, &note).into_bytes();
                    stats.subagents_localized += 1;
                }
            }
        }

        let tree_hash = hash_compiled_tree(&files);
        let disk_matches = if was_owned && exists_on_disk && !dst.is_symlink() {
            if prev_ledger.skills.get(name).map(|e| e.sha256.as_str()) == Some(tree_hash.as_str()) {
                if dry_run {
                    // In check mode, also verify actual on-disk bytes haven't been altered out-of-band.
                    let mut live_files = BTreeMap::new();
                    collect_tree_files(&dst, &dst, &mut live_files).is_ok()
                        && hash_compiled_tree(&live_files) == tree_hash
                } else {
                    true
                }
            } else {
                false
            }
        } else {
            false
        };

        if disk_matches {
            stats.skills_unchanged += 1;
        } else {
            stats.skills_compiled += 1;
            stats
                .drifted
                .push(format!("{}:{name} (needs compile)", target.name));
            if !dry_run {
                write_tree_atomically(&target_dir, name, &files)?;
            }
        }

        next_ledger.skills.insert(
            name.clone(),
            OwnedEntry {
                source: sk.source.clone(),
                mode: "compile".to_string(),
                sha256: tree_hash,
                symlink_target: None,
            },
        );
    }

    for old_name in prev_ledger.skills.keys() {
        if !desired.contains_key(old_name) {
            let dst = target_dir.join(old_name);
            if dst.exists() || dst.is_symlink() {
                stats.skills_removed += 1;
                stats
                    .drifted
                    .push(format!("{}:{old_name} (stale owned entry)", target.name));
                if !dry_run {
                    if dst.is_symlink() {
                        let _ = fs::remove_file(&dst);
                    } else if dst.is_dir() {
                        let _ = fs::remove_dir_all(&dst);
                    }
                }
            }
        }
    }

    if !dry_run {
        let json = serde_json::to_string_pretty(&next_ledger)
            .map_err(|e| format!("serialize ledger: {e}"))?;
        write_atomic_synced(&ledger_path, json.as_bytes())?;
    }

    Ok(())
}
