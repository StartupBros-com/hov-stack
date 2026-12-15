use hov_skills::compiler::{
    compile_all, insert_after_frontmatter, split_frontmatter, synthesize_scoped_note,
};
use hov_skills::config::{load_retired_skills, load_tooling_map, ManifestFile, SourceSpec, TargetSpec};
use hov_skills::doctor::run_doctor;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

struct TempDir(PathBuf);

impl TempDir {
    fn new(tag: &str) -> Self {
        let p = std::env::temp_dir().join(format!(
            "hov-skills-it-{}-{}-{}",
            tag,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&p).unwrap();
        Self(p)
    }
    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn write(path: &Path, content: &str) {
    if let Some(p) = path.parent() {
        fs::create_dir_all(p).unwrap();
    }
    fs::write(path, content).unwrap();
}

fn default_map(root: &Path) -> PathBuf {
    let p = root.join("tooling-map.toml");
    write(
        &p,
        r#"
[tools.beads]
binaries = ["br", "bv"]
force_absent = true
retired_skills = ["beads", "br", "bv"]
match_regex = '\bbr (create|list|close)\b|\bbeads\b'
script_regex = '\b(br|bv)\s+(create|list|--robot)'
redirect_all = 'Work tracking (`br`/`bv`): use `gh issue`.'

[tools.cass]
binaries = ["cass"]
force_absent = true
retired_skills = ["cass", "cm"]
match_regex = '\bcass search\b|\bcass-mine\b'
script_regex = '\bcass\s+search\b'
redirect_claude = 'Past-session search (`cass`): use `hov-search` (claude).'
redirect_codex = 'Past-session search (`cass`): use `hov-search` (codex).'

[tools.ubs]
binaries = ["ubs"]
force_absent = true
retired_skills = ["ubs"]
match_regex = '\bubs\b'
script_regex = '\bubs\s+--ci\b'
redirect_all = 'Static analysis (`ubs`): use native linters.'
"#,
    );
    p
}

#[test]
fn frontmatter_split_and_insert_preserve_yaml() {
    let md = "---\nname: demo\ndescription: hi\n---\n\n# Title\n\n---\nBody rule.\n";
    let (fm, body) = split_frontmatter(md);
    assert_eq!(fm, Some("---\nname: demo\ndescription: hi\n---\n"));
    assert!(body.contains("# Title"));
    let out = insert_after_frontmatter(md, "> **Note:** hello");
    assert!(out.starts_with("---\nname: demo\ndescription: hi\n---\n\n> **Note:** hello\n\n# Title"));

    let no_fm = "# Plain\nBody\n";
    let out2 = insert_after_frontmatter(no_fm, "> **Note:** top");
    assert!(out2.starts_with("> **Note:** top\n\n# Plain"));
}

#[test]
fn scoped_note_only_emits_referenced_absent_tools_and_is_idempotent() {
    let tmp = TempDir::new("scoped");
    let map_path = default_map(tmp.path());
    let tools = load_tooling_map(&[map_path]).unwrap();
    let absent: Vec<_> = tools.iter().filter(|t| !t.present).collect();

    let only_ubs = "---\nname: linter\n---\nRun ubs on the repo.\n";
    let note = synthesize_scoped_note(only_ubs, &absent, "claude").unwrap();
    assert!(note.starts_with("> **Local tooling on this machine.**"));
    assert!(note.contains("Static analysis"));
    assert!(!note.contains("hov-search"));
    assert!(!note.contains("gh issue"));

    let with_note = insert_after_frontmatter(only_ubs, &note);
    assert!(synthesize_scoped_note(&with_note, &absent, "claude").is_none());

    let both = "Use br create and cass search.";
    let note_codex = synthesize_scoped_note(both, &absent, "codex").unwrap();
    assert!(note_codex.contains("(codex)"));
    assert!(note_codex.contains("gh issue"));
    assert!(!note_codex.contains("Static analysis"));
}

#[test]
fn compile_multi_source_tiers_subagents_ownership_and_check_roundtrip() {
    let tmp = TempDir::new("compile");
    let up_jsm = tmp.path().join("upstream-jsm");
    let up_cli = tmp.path().join("upstream-cli");
    let ov_dir = tmp.path().join("overlays");
    let out_a = tmp.path().join("out-agent-a");
    let out_b = tmp.path().join("out-codex");
    let state = tmp.path().join("state");

    // 1. JSM skill with subagent calling cass + Tier 1 preamble + Tier 2 replace + __pycache__ noise
    write(
        &up_jsm.join("alpha/SKILL.md"),
        "---\nname: alpha\n---\n# Alpha\nReplace TARGET_OLD here.\nRun ubs.\n",
    );
    write(
        &up_jsm.join("alpha/subagents/miner.md"),
        "---\nname: miner\n---\nRun cass search for history.\n",
    );
    write(&up_jsm.join("alpha/scripts/__pycache__/junk.pyc"), "bytecode");

    // 2. JSM skill with Tier 3 3-way merge (upstream moved past .base!)
    write(
        &up_jsm.join("beta/SKILL.md"),
        "---\nname: beta\n---\nLine1\nLine2-upstream-edit\nLine3\nLine4\n",
    );
    write(
        &ov_dir.join("beta/.base/SKILL.md"),
        "---\nname: beta\n---\nLine1\nLine2\nLine3\nLine4\n",
    );
    write(
        &ov_dir.join("beta/SKILL.md"),
        "---\nname: beta\n---\nLine1\nLine2\nLine3\nLine4-overlay-edit\n",
    );
    write(&ov_dir.join("beta/extra.txt"), "host-added");

    // 3. Retired skill in upstream (must be skipped!)
    write(&up_jsm.join("ubs/SKILL.md"), "---\nname: ubs\n---\nRetired.\n");

    // 4. skills-cli lockfile-filtered source (gamma included, ghost excluded!)
    write(&up_cli.join("gamma/SKILL.md"), "---\nname: gamma\n---\nClean skill.\n");
    write(&up_cli.join("gamma/AGENTS.md"), "Run br create for tracking.\n");
    write(&up_cli.join("ghost/SKILL.md"), "---\nname: ghost\n---\nOrphan.\n");
    let lockfile = tmp.path().join("skill-lock.json");
    write(&lockfile, r#"{"skills":{"gamma":{"source":"example/skills"}}}"#);

    // Tier 1 + Tier 2 declarative overlay for alpha
    write(&ov_dir.join("alpha/preamble.md"), "> **Host rule:** always verify.");
    write(
        &ov_dir.join("alpha/overlay.toml"),
        r#"
[[replace]]
file = "SKILL.md"
find = "TARGET_OLD"
replace = "TARGET_NEW"
count = 1
"#,
    );

    // Pre-existing unmanaged local skill mentioning absent tools — MUST NEVER be
    // overwritten, deleted, or false-flagged in unredirected_markdown!
    write(&out_a.join("my-local/SKILL.md"), "handcrafted mentions ubs and br create");

    let map_path = default_map(tmp.path());
    let tools = load_tooling_map(&[map_path]).unwrap();
    let retired = load_retired_skills(&[], &tools).unwrap();

    let manifest = ManifestFile {
        sources: vec![
            SourceSpec {
                name: "jsm".into(),
                dir: up_jsm.display().to_string(),
                mode: "compile".into(),
                lockfile: None,
            },
            SourceSpec {
                name: "skills_cli".into(),
                dir: up_cli.display().to_string(),
                mode: "compile".into(),
                lockfile: Some(lockfile.display().to_string()),
            },
        ],
        targets: vec![
            TargetSpec {
                name: "primary".into(),
                dir: out_a.display().to_string(),
                flavor: "claude".into(),
                sources: vec!["jsm".into(), "skills_cli".into()],
                only: vec![],
            },
            TargetSpec {
                name: "codex".into(),
                dir: out_b.display().to_string(),
                flavor: "codex".into(),
                sources: vec!["jsm".into()],
                only: vec![],
            },
        ],
        overlay_dirs: vec![ov_dir.display().to_string()],
        retired_files: vec![],
        state_dir: Some(state.display().to_string()),
        jsm_db: None,
        plugins_cache: None,
    };

    // Cold compile
    let stats = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert_eq!(stats.skills_skipped_retired, 1);
    assert_eq!(stats.skills_compiled, 5); // alpha, beta, gamma in primary + alpha, beta in codex
    assert_eq!(stats.tier1_applied, 2);
    assert_eq!(stats.tier2_applied, 2);
    assert_eq!(stats.tier3_merged, 2);
    assert!(stats.anchor_errors.is_empty());
    assert!(stats.tier3_conflicts.is_empty());

    // Verify alpha output
    let alpha_md = fs::read_to_string(out_a.join("alpha/SKILL.md")).unwrap();
    assert!(alpha_md.contains("TARGET_NEW"));
    assert!(!alpha_md.contains("TARGET_OLD"));
    assert!(alpha_md.contains("Host rule:"));
    assert!(alpha_md.contains("Static analysis (`ubs`)"));
    assert!(!out_a.join("alpha/scripts/__pycache__").exists());

    // Verify subagent localization differs by harness flavor
    let sub_a = fs::read_to_string(out_a.join("alpha/subagents/miner.md")).unwrap();
    let sub_b = fs::read_to_string(out_b.join("alpha/subagents/miner.md")).unwrap();
    assert!(sub_a.contains("hov-search` (claude)"));
    assert!(sub_b.contains("hov-search` (codex)"));

    // Verify beta 3-way merge preserved BOTH upstream edit and overlay edit + host-added file
    let beta_md = fs::read_to_string(out_a.join("beta/SKILL.md")).unwrap();
    assert!(beta_md.contains("Line2-upstream-edit"));
    assert!(beta_md.contains("Line4-overlay-edit"));
    assert!(out_a.join("beta/extra.txt").is_file());

    // Retired & non-lockfile skills must NOT appear; gamma/SKILL.md picks up redirect from gamma/AGENTS.md
    assert!(!out_a.join("ubs").exists());
    assert!(!out_a.join("ghost").exists());
    let gamma_md = fs::read_to_string(out_a.join("gamma/SKILL.md")).unwrap();
    assert!(gamma_md.contains("> **Local tooling on this machine.**"));
    assert!(gamma_md.contains("Work tracking (`br`/`bv`)"));
    assert!(!out_b.join("gamma").exists());

    // Unmanaged local skill untouched
    assert_eq!(
        fs::read_to_string(out_a.join("my-local/SKILL.md")).unwrap(),
        "handcrafted mentions ubs and br create"
    );

    // Check mode: in sync!
    let chk = compile_all(&manifest, &tools, &retired, true, false).unwrap();
    assert!(chk.drifted.is_empty());
    assert_eq!(chk.skills_unchanged, 5);

    // Out-of-band edit in target detected by check mode!
    write(&out_a.join("gamma/SKILL.md"), "tampered");
    let chk2 = compile_all(&manifest, &tools, &retired, true, false).unwrap();
    assert_eq!(chk2.drifted.len(), 1);
    assert!(chk2.drifted[0].contains("gamma"));

    // Doctor reports 0 unredirected markdown, 1 unmanaged orphan (my-local)
    let doc = run_doctor(&manifest, &tools, &retired).unwrap();
    assert!(doc.unredirected_markdown.is_empty());
    assert_eq!(doc.unmanaged_orphans.len(), 1);
    assert_eq!(doc.unmanaged_orphans[0].skill, "my-local");

    // Removing upstream skill removes owned dir cleanly without touching my-local
    fs::remove_dir_all(up_jsm.join("beta")).unwrap();
    let stats_rm = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert_eq!(stats_rm.skills_removed, 2);
    assert!(!out_a.join("beta").exists());
    assert!(out_a.join("my-local/SKILL.md").is_file());
}

#[test]
fn unowned_collision_refuses_overwrite_without_adopt() {
    let tmp = TempDir::new("collision");
    let up = tmp.path().join("up");
    let out = tmp.path().join("out");
    let state = tmp.path().join("state");

    write(&up.join("foo/SKILL.md"), "upstream");
    write(&out.join("foo/SKILL.md"), "existing-unowned");

    let map_path = default_map(tmp.path());
    let tools = load_tooling_map(&[map_path]).unwrap();
    let retired = load_retired_skills(&[], &tools).unwrap();

    let manifest = ManifestFile {
        sources: vec![SourceSpec {
            name: "s".into(),
            dir: up.display().to_string(),
            mode: "compile".into(),
            lockfile: None,
        }],
        targets: vec![TargetSpec {
            name: "t".into(),
            dir: out.display().to_string(),
            flavor: "claude".into(),
            sources: vec!["s".into()],
            only: vec![],
        }],
        overlay_dirs: vec![],
        retired_files: vec![],
        state_dir: Some(state.display().to_string()),
        jsm_db: None,
        plugins_cache: None,
    };

    let s1 = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert_eq!(s1.skills_skipped_unowned_collision, 1);
    assert_eq!(fs::read_to_string(out.join("foo/SKILL.md")).unwrap(), "existing-unowned");

    let s2 = compile_all(&manifest, &tools, &retired, false, true).unwrap();
    assert_eq!(s2.skills_compiled, 1);
    assert_eq!(fs::read_to_string(out.join("foo/SKILL.md")).unwrap(), "upstream");
}

#[test]
fn cli_jsm_wrap_and_doctor_fail_on() {
    let bin = env!("CARGO_BIN_EXE_hov-skills");
    let tmp = TempDir::new("cli");
    let map_path = default_map(tmp.path());
    let ov_dir = tmp.path().join("overlays");
    write(&ov_dir.join("bad/scripts/run.sh"), "br create --title oops\n");
    let man_path = tmp.path().join("manifest.toml");
    write(
        &man_path,
        &format!(
            "state_dir = \"{}\"\noverlay_dirs = [\"{}\"]\n",
            tmp.path().join("state").display(),
            ov_dir.display()
        ),
    );

    // jsm-wrap skips all retired skills cleanly (exit 0, no exec printed)
    let out = Command::new(bin)
        .args([
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "jsm-wrap",
            "--dry-run",
            "--",
            "install",
            "br",
            "bv",
            "cass",
            "ubs",
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    assert!(String::from_utf8_lossy(&out.stdout).trim().is_empty());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("skipped retired skill 'br'"));
    assert!(err.contains("skipped retired skill 'cass'"));

    // jsm-wrap passes through non-retired skill while stripping retired ones
    let out2 = Command::new(bin)
        .args([
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "jsm-wrap",
            "--dry-run",
            "--",
            "install",
            "ubs",
            "rg-optimized",
        ])
        .output()
        .unwrap();
    assert!(out2.status.success());
    let s2 = String::from_utf8_lossy(&out2.stdout);
    assert!(s2.contains("install rg-optimized"));
    assert!(!s2.contains("ubs"));

    // doctor --fail-on stale-overlays ignores `find` anchors in overlay.toml
    // (removing dead upstream text) while catching dead tools inside `replace`.
    let clean_ov = tmp.path().join("overlays-clean");
    write(
        &clean_ov.join("demo/overlay.toml"),
        "[[replace]]\nfile = \"SKILL.md\"\nfind = \"br create --title old\"\nreplace = \"gh issue create --title new\"\ncount = 1\n",
    );
    let clean_man = tmp.path().join("manifest-clean.toml");
    write(
        &clean_man,
        &format!(
            "state_dir = \"{}\"\noverlay_dirs = [\"{}\"]\n",
            tmp.path().join("state-clean").display(),
            clean_ov.display()
        ),
    );
    let out_clean = Command::new(bin)
        .args([
            "--manifest",
            &clean_man.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "doctor",
            "--fail-on",
            "stale-overlays",
        ])
        .output()
        .unwrap();
    assert!(
        out_clean.status.success(),
        "find-only anchor should not trip stale-overlays: {}",
        String::from_utf8_lossy(&out_clean.stderr)
    );

    // doctor --fail-on stale-overlays exits non-zero on our planted stale overlay
    let out3 = Command::new(bin)
        .args([
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "doctor",
            "--fail-on",
            "stale-overlays",
        ])
        .output()
        .unwrap();
    assert!(!out3.status.success());
    assert!(String::from_utf8_lossy(&out3.stderr).contains("gate failed on stale-overlays"));
}

#[test]
fn repo_token_expansion_and_replaced_by_retired_parsing() {
    let bin = env!("CARGO_BIN_EXE_hov-skills");
    let tmp = TempDir::new("repo-expand");
    let fake_repo = tmp.path().join("fake-repo");
    write(
        &fake_repo.join("retired-skills.txt"),
        "# comment\nold-tool # inline comment\nplugin-skill replaced-by=some-plugin@mkt\n",
    );
    let map_path = default_map(tmp.path());
    let man_path = tmp.path().join("manifest.toml");
    write(
        &man_path,
        &format!(
            "state_dir = \"{}\"\nretired_files = [\"${{REPO}}/retired-skills.txt\"]\n",
            tmp.path().join("state").display()
        ),
    );

    let out = Command::new(bin)
        .env("HOME", tmp.path().join("isolated-home"))
        .args([
            "--repo",
            &fake_repo.display().to_string(),
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "jsm-wrap",
            "--dry-run",
            "--",
            "install",
            "old-tool",
            "plugin-skill",
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    assert!(String::from_utf8_lossy(&out.stdout).trim().is_empty());
    let err = String::from_utf8_lossy(&out.stderr);
    assert!(err.contains("skipped retired skill 'old-tool'"));
    assert!(err.contains("skipped retired skill 'plugin-skill'"));
}
