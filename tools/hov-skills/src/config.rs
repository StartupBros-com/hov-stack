use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Deserialize, Serialize, Default)]
pub struct ToolingMapFile {
    #[serde(default)]
    pub tools: BTreeMap<String, ToolSpec>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct ToolSpec {
    #[serde(default)]
    pub binaries: Vec<String>,
    #[serde(default)]
    pub force_absent: bool,
    #[serde(default)]
    pub force_present: bool,
    #[serde(default)]
    pub retired_skills: Vec<String>,
    pub match_regex: String,
    #[serde(default)]
    pub script_regex: Option<String>,
    #[serde(default)]
    pub redirect_all: Option<String>,
    #[serde(default)]
    pub redirect_claude: Option<String>,
    #[serde(default)]
    pub redirect_codex: Option<String>,
}

#[derive(Debug, Clone)]
pub struct CompiledTool {
    pub id: String,
    pub spec: ToolSpec,
    pub present: bool,
    pub matcher: Regex,
    pub script_matcher: Option<Regex>,
}

impl CompiledTool {
    pub fn redirect_for(&self, flavor: &str) -> &str {
        match flavor {
            "codex" => self
                .spec
                .redirect_codex
                .as_deref()
                .or(self.spec.redirect_all.as_deref())
                .or(self.spec.redirect_claude.as_deref())
                .unwrap_or(""),
            _ => self
                .spec
                .redirect_claude
                .as_deref()
                .or(self.spec.redirect_all.as_deref())
                .or(self.spec.redirect_codex.as_deref())
                .unwrap_or(""),
        }
    }
}

#[derive(Debug, Clone, Deserialize, Serialize, Default)]
pub struct ManifestFile {
    #[serde(default)]
    pub sources: Vec<SourceSpec>,
    #[serde(default)]
    pub targets: Vec<TargetSpec>,
    #[serde(default)]
    pub overlay_dirs: Vec<String>,
    #[serde(default)]
    pub retired_files: Vec<String>,
    #[serde(default)]
    pub state_dir: Option<String>,
    #[serde(default)]
    pub jsm_db: Option<String>,
    #[serde(default)]
    pub plugins_cache: Option<String>,
    /// Unmanaged top-level skill directories explicitly owned by external tool installers
    /// (e.g. `sbh` written by `sbh`'s own installer), excluded from `unmanaged_orphans`.
    #[serde(default)]
    pub unmanaged_allow: Vec<String>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct SourceSpec {
    pub name: String,
    pub dir: String,
    /// "compile" (copy + transform into target) or "symlink" (pass-through symlink)
    #[serde(default = "default_mode")]
    pub mode: String,
    /// Optional path to .skill-lock.json filtering which subdirectories belong to this source
    #[serde(default)]
    pub lockfile: Option<String>,
}

fn default_mode() -> String {
    "compile".to_string()
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct TargetSpec {
    pub name: String,
    pub dir: String,
    /// "claude" or "codex"
    #[serde(default = "default_flavor")]
    pub flavor: String,
    /// Which source names feed this target (empty = all)
    #[serde(default)]
    pub sources: Vec<String>,
    /// Optional explicit allowlist of skill names (empty = all from selected sources)
    #[serde(default)]
    pub only: Vec<String>,
}

fn default_flavor() -> String {
    "claude".to_string()
}

/// Tier 1 & Tier 2 declarative overlay (`<overlay>/<skill>/overlay.toml`)
#[derive(Debug, Clone, Deserialize, Serialize, Default)]
pub struct OverlaySpec {
    #[serde(default)]
    pub insert: Vec<InsertRule>,
    #[serde(default)]
    pub replace: Vec<ReplaceRule>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct InsertRule {
    /// Relative path inside skill (e.g. "SKILL.md")
    pub file: String,
    /// "after_frontmatter" | "top" | "bottom" | "after_anchor"
    #[serde(default = "default_position")]
    pub position: String,
    /// Required when position == "after_anchor"
    #[serde(default)]
    pub anchor: Option<String>,
    /// Inline text OR path relative to overlay dir
    #[serde(default)]
    pub content: Option<String>,
    #[serde(default)]
    pub content_file: Option<String>,
}

fn default_position() -> String {
    "after_frontmatter".to_string()
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct ReplaceRule {
    pub file: String,
    pub find: String,
    pub replace: String,
    /// Expected exact occurrence count (default 1; 0 = at least 1)
    #[serde(default = "default_count")]
    pub count: usize,
    /// If true, treat `find` as a regex and `replace` as a regex replacement
    #[serde(default)]
    pub regex: bool,
}

fn default_count() -> usize {
    1
}

pub fn expand_tilde(raw: &str) -> PathBuf {
    expand_path(raw, None)
}

pub fn expand_path(raw: &str, repo: Option<&Path>) -> PathBuf {
    let replaced = match repo {
        Some(r) => raw.replace("${REPO}", &r.display().to_string()),
        None => raw.to_string(),
    };
    if replaced == "~" {
        if let Ok(home) = env::var("HOME") {
            return PathBuf::from(home);
        }
    }
    if let Some(rest) = replaced.strip_prefix("~/") {
        if let Ok(home) = env::var("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    PathBuf::from(replaced)
}

pub fn resolve_manifest_paths(manifest: &mut ManifestFile, repo: Option<&Path>) {
    let map = |s: &str| expand_path(s, repo).display().to_string();
    for s in &mut manifest.sources {
        s.dir = map(&s.dir);
        if let Some(ref lf) = s.lockfile {
            s.lockfile = Some(map(lf));
        }
    }
    for t in &mut manifest.targets {
        t.dir = map(&t.dir);
    }
    for d in &mut manifest.overlay_dirs {
        *d = map(d);
    }
    for rf in &mut manifest.retired_files {
        *rf = map(rf);
    }
    if let Some(ref sd) = manifest.state_dir {
        manifest.state_dir = Some(map(sd));
    }
    if let Some(ref db) = manifest.jsm_db {
        manifest.jsm_db = Some(map(db));
    }
    if let Some(ref pc) = manifest.plugins_cache {
        manifest.plugins_cache = Some(map(pc));
    }
}

pub fn binary_on_path(bin: &str) -> bool {
    let Ok(path_var) = env::var("PATH") else {
        return false;
    };
    for dir in env::split_paths(&path_var) {
        let candidate = dir.join(bin);
        if candidate.is_file() {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                if let Ok(meta) = fs::metadata(&candidate) {
                    if meta.permissions().mode() & 0o111 != 0 {
                        return true;
                    }
                }
            }
            #[cfg(not(unix))]
            return true;
        }
    }
    false
}

pub fn load_tooling_map(paths: &[PathBuf]) -> Result<Vec<CompiledTool>, String> {
    let mut merged = BTreeMap::<String, ToolSpec>::new();
    for p in paths {
        if !p.exists() {
            continue;
        }
        let raw = fs::read_to_string(p)
            .map_err(|e| format!("failed to read tooling map {}: {e}", p.display()))?;
        let parsed: ToolingMapFile = toml::from_str(&raw)
            .map_err(|e| format!("failed to parse tooling map {}: {e}", p.display()))?;
        for (k, v) in parsed.tools {
            merged.insert(k, v);
        }
    }
    let mut out = Vec::with_capacity(merged.len());
    for (id, spec) in merged {
        let present = if spec.force_absent {
            false
        } else if spec.force_present {
            true
        } else if spec.binaries.is_empty() {
            false
        } else {
            spec.binaries.iter().any(|b| binary_on_path(b))
        };
        let matcher = Regex::new(&spec.match_regex)
            .map_err(|e| format!("invalid match_regex for tool '{id}': {e}"))?;
        let script_matcher = match &spec.script_regex {
            Some(r) => Some(
                Regex::new(r)
                    .map_err(|e| format!("invalid script_regex for tool '{id}': {e}"))?,
            ),
            None => None,
        };
        out.push(CompiledTool {
            id,
            spec,
            present,
            matcher,
            script_matcher,
        });
    }
    Ok(out)
}

pub fn load_retired_skills(
    retired_files: &[String],
    tools: &[CompiledTool],
) -> Result<BTreeSet<String>, String> {
    let installed_plugins = load_installed_plugins();
    let mut retired = BTreeSet::new();
    for rf in retired_files {
        let p = expand_tilde(rf);
        if !p.exists() {
            continue;
        }
        let raw = fs::read_to_string(&p)
            .map_err(|e| format!("failed to read retired list {}: {e}", p.display()))?;
        for line in raw.lines() {
            let trimmed = line.split('#').next().unwrap_or("").trim();
            if trimmed.is_empty() {
                continue;
            }
            let mut parts = trimmed.split_whitespace();
            let Some(skill_name) = parts.next() else {
                continue;
            };
            // Honor `<skill> replaced-by=<plugin>@<marketplace>`: only retire if the
            // replacement plugin is installed (when installed_plugins.json exists).
            if let Some(clause) = parts.next() {
                if let Some(plugin_id) = clause.strip_prefix("replaced-by=") {
                    if let Some(ref plugins) = installed_plugins {
                        if !plugins.contains(plugin_id) {
                            continue;
                        }
                    }
                }
            }
            retired.insert(skill_name.to_string());
        }
    }
    for t in tools {
        if !t.present {
            for sk in &t.spec.retired_skills {
                retired.insert(sk.clone());
            }
        }
    }
    Ok(retired)
}

fn load_installed_plugins() -> Option<BTreeSet<String>> {
    let path = expand_tilde("~/.claude/plugins/installed_plugins.json");
    let raw = fs::read_to_string(path).ok()?;
    let val: serde_json::Value = serde_json::from_str(&raw).ok()?;
    let obj = val.get("plugins").and_then(|v| v.as_object()).or_else(|| val.as_object())?;
    Some(obj.keys().cloned().collect())
}

pub fn load_lockfile_names(lockfile: &Path) -> Result<BTreeSet<String>, String> {
    let raw = fs::read_to_string(lockfile)
        .map_err(|e| format!("failed to read lockfile {}: {e}", lockfile.display()))?;
    let val: serde_json::Value = serde_json::from_str(&raw)
        .map_err(|e| format!("failed to parse lockfile {}: {e}", lockfile.display()))?;
    let mut names = BTreeSet::new();
    if let Some(obj) = val.get("skills").and_then(|v| v.as_object()) {
        for k in obj.keys() {
            names.insert(k.clone());
        }
    }
    Ok(names)
}
