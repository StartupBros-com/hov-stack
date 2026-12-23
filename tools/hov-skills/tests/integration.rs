use hov_skills::compiler::{
    apply_scoped_note, compile_all, insert_after_frontmatter, split_frontmatter,
    synthesize_scoped_note,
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
        unmanaged_allow: vec![],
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

    // Out-of-band edit in target detected by check mode AND by doctor (since
    // gamma/AGENTS.md still mentions br create while gamma/SKILL.md lost its note).
    write(&out_a.join("gamma/SKILL.md"), "tampered");
    let chk2 = compile_all(&manifest, &tools, &retired, true, false).unwrap();
    assert_eq!(chk2.drifted.len(), 1);
    assert!(chk2.drifted[0].contains("gamma"));
    let doc_tampered = run_doctor(&manifest, &tools, &retired).unwrap();
    assert_eq!(doc_tampered.unredirected_markdown.len(), 1);
    assert_eq!(doc_tampered.unredirected_markdown[0].location, "primary:gamma/AGENTS.md");

    // Recompile restores gamma/SKILL.md; doctor now reports 0 unredirected markdown.
    let _ = compile_all(&manifest, &tools, &retired, false, false).unwrap();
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
        unmanaged_allow: vec![],
    };

    let s1 = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert_eq!(s1.skills_skipped_unowned_collision, 1);
    assert_eq!(fs::read_to_string(out.join("foo/SKILL.md")).unwrap(), "existing-unowned");

    let s2 = compile_all(&manifest, &tools, &retired, false, true).unwrap();
    assert_eq!(s2.skills_compiled, 1);
    assert_eq!(fs::read_to_string(out.join("foo/SKILL.md")).unwrap(), "upstream");
}

/// `check` used to print OK, exit 0, while a wanted skill had been refused.
#[test]
fn cli_check_fails_on_a_refused_skill_unless_it_is_deliberate() {
    let bin = env!("CARGO_BIN_EXE_hov-skills");
    let tmp = TempDir::new("check-refused");
    let map_path = default_map(tmp.path());
    let (up, up2, out) = (
        tmp.path().join("up"),
        tmp.path().join("up2"),
        tmp.path().join("out"),
    );
    write(&up.join("foo/SKILL.md"), "upstream foo");
    write(&up.join("bar/SKILL.md"), "upstream bar");
    write(&up2.join("bar/SKILL.md"), "a later source's bar");
    write(&out.join("foo/SKILL.md"), "someone else's foo");
    let man_path = tmp.path().join("manifest.toml");
    let manifest = |allow: &str| {
        write(
            &man_path,
            &format!(
                "state_dir = \"{}\"\nunmanaged_allow = [{allow}]\n\
                 [[sources]]\nname = \"s\"\ndir = \"{}\"\nmode = \"compile\"\n\
                 [[sources]]\nname = \"s2\"\ndir = \"{}\"\nmode = \"compile\"\n\
                 [[targets]]\nname = \"t\"\ndir = \"{}\"\nflavor = \"claude\"\nsources = [\"s\", \"s2\"]\n",
                tmp.path().join("state").display(),
                up.display(),
                up2.display(),
                out.display()
            ),
        )
    };
    let run = |args: &[&str]| {
        let o = Command::new(bin)
            .arg("--manifest")
            .arg(&man_path)
            .arg("--tooling-map")
            .arg(&map_path)
            .args(args)
            .output()
            .unwrap();
        (
            o.status.code(),
            String::from_utf8_lossy(&o.stdout).into_owned(),
        )
    };

    // bar compiles, foo is refused: everything hov-skills owns is in sync, foo is not built.
    manifest("");
    assert_eq!(run(&["compile"]).0, Some(0));
    let (rc, text) = run(&["check"]);
    assert_eq!(rc, Some(1), "{text}");
    assert!(text.contains("0 drifted, 0 anchor errors, 1 refused"), "{text}");
    assert!(text.contains("  DRIFT: t:foo (not built: "), "{text}");
    assert!(!text.contains("t:bar"), "a shadowed source is intended: {text}");
    let (rc, text) = run(&["check", "--json"]);
    let j: serde_json::Value = serde_json::from_str(&text).unwrap();
    assert_eq!(rc, Some(1));
    assert_eq!(j["in_sync"], false);
    assert_eq!(j["refused"].as_array().unwrap().len(), 1);
    assert_eq!(j["collisions"].as_array().unwrap().len(), 2);

    // Declared as another installer's directory: deliberate, as in doctor.
    manifest("\"foo\"");
    assert_eq!(run(&["check"]).0, Some(0));

    // A link to a folder is first-party; a dangling link, or one to a file, is not.
    manifest("");
    fs::remove_dir_all(out.join("foo")).unwrap();
    write(&tmp.path().join("mine/SKILL.md"), "my own foo");
    std::os::unix::fs::symlink(tmp.path().join("mine"), out.join("foo")).unwrap();
    assert_eq!(run(&["check"]).0, Some(0));
    fs::remove_dir_all(tmp.path().join("mine")).unwrap();
    assert_eq!(run(&["check"]).0, Some(1));
    write(&tmp.path().join("mine"), "a file");
    assert_eq!(run(&["check"]).0, Some(1));

    // The remedy the message names clears it.
    fs::remove_file(out.join("foo")).unwrap();
    assert_eq!(run(&["compile"]).0, Some(0));
    assert_eq!(run(&["check"]).0, Some(0));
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

#[test]
fn partial_note_merges_missing_bullets_idempotently() {
    let tmp = TempDir::new("partial-note");
    let map_path = default_map(tmp.path());
    let tools = load_tooling_map(&[map_path]).unwrap();
    let absent: Vec<_> = tools.iter().filter(|t| !t.present).collect();

    // Existing single-line note only covers beads, but body also runs ubs.
    let doc = "---\nname: combo\n---\n\n> **Local tooling on this machine.** Work tracking (`br`/`bv`): use `gh issue`.\n\nRun br create and ubs.\n";
    let updated = apply_scoped_note(doc, doc, &absent, "claude").unwrap();
    assert!(updated.contains("> **Local tooling on this machine.**\n> - Work tracking (`br`/`bv`)"));
    assert!(updated.contains("> - Static analysis (`ubs`): use native linters."));
    // Re-running is a no-op (idempotent).
    assert!(apply_scoped_note(&updated, &updated, &absent, "claude").is_none());
}

#[test]
fn host_overlay_overrides_repo_tier3_and_conflicts_persist_and_doctor_scans_refs() {
    let tmp = TempDir::new("precedence");
    let up = tmp.path().join("up");
    let repo_ov = tmp.path().join("repo-ov");
    let host_ov = tmp.path().join("host-ov");
    let out = tmp.path().join("out");
    let state = tmp.path().join("state");

    write(&up.join("demo/SKILL.md"), "---\nname: demo\n---\n# Demo\n");
    write(&up.join("demo/extra.txt"), "upstream\n");
    write(&repo_ov.join("demo/extra.txt"), "from-repo\n");
    write(&host_ov.join("demo/extra.txt"), "from-host\n");

    // Conflict fixture: upstream and host both change line 1 differently from .base
    write(&up.join("conf/SKILL.md"), "upstream-line\n");
    write(&host_ov.join("conf/.base/SKILL.md"), "base-line\n");
    write(&host_ov.join("conf/SKILL.md"), "host-line\n");

    // Claude built-in synced dir must not be reported as an unmanaged orphan
    write(&out.join("synced/.bucket-abc"), "");
    write(&out.join("synced/abc/docs/SKILL.md"), "cloud synced");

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
            name: "claude".into(),
            dir: out.display().to_string(),
            flavor: "claude".into(),
            sources: vec!["s".into()],
            only: vec![],
        }],
        overlay_dirs: vec![repo_ov.display().to_string(), host_ov.display().to_string()],
        retired_files: vec![],
        state_dir: Some(state.display().to_string()),
        jsm_db: None,
        plugins_cache: None,
        unmanaged_allow: vec![],
    };

    let stats = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert_eq!(fs::read_to_string(out.join("demo/extra.txt")).unwrap(), "from-host\n");
    assert_eq!(stats.tier3_conflicts, vec!["claude conf/SKILL.md"]);
    let conflicts_file = fs::read_to_string(state.join("conflicts")).unwrap();
    assert!(conflicts_file.contains("claude conf/SKILL.md"));

    // Built-in synced dir is ignored by unmanaged_orphans
    let doc = run_doctor(&manifest, &tools, &retired).unwrap();
    assert!(doc.unmanaged_orphans.is_empty(), "got {:?}", doc.unmanaged_orphans);

    // Plant an unredirected reference inside references/GUIDE.md directly in output;
    // doctor must catch it now that doctor scans all non-subagent *.md files.
    write(&out.join("demo/references/GUIDE.md"), "Run ubs --ci . before commit.\n");
    let doc2 = run_doctor(&manifest, &tools, &retired).unwrap();
    assert_eq!(doc2.unredirected_markdown.len(), 1);
    assert_eq!(doc2.unredirected_markdown[0].location, "claude:demo/references/GUIDE.md");
    assert_eq!(doc2.unredirected_markdown[0].tool_id, "ubs");

    // Clearing the conflict removes <state>/conflicts on next compile
    write(&up.join("conf/SKILL.md"), "base-line\n");
    let stats2 = compile_all(&manifest, &tools, &retired, false, false).unwrap();
    assert!(stats2.tier3_conflicts.is_empty());
    assert!(!state.join("conflicts").exists());
}

#[test]
fn jsm_wrap_blocks_install_all_versioned_retired_and_honors_allow_env() {
    let bin = env!("CARGO_BIN_EXE_hov-skills");
    let tmp = TempDir::new("jsm-wrap-hardening");
    let map_path = default_map(tmp.path());
    let man_path = tmp.path().join("manifest.toml");
    write(
        &man_path,
        &format!("state_dir = \"{}\"\n", tmp.path().join("state").display()),
    );

    // 1. install-all blocked by default (exit 2)
    let out = Command::new(bin)
        .args([
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "jsm-wrap",
            "--dry-run",
            "--",
            "install-all",
        ])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&out.stderr).contains("blocked `jsm install-all`"));

    // 2. install cass@3 strips version suffix when matching retired list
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
            "cass@3",
        ])
        .output()
        .unwrap();
    assert!(out2.status.success());
    assert!(String::from_utf8_lossy(&out2.stdout).trim().is_empty());
    assert!(String::from_utf8_lossy(&out2.stderr).contains("skipped retired skill 'cass@3'"));

    // 3. HOV_SKILLS_ALLOW_RETIRED=1 allows retired install (for jsm-fork-vendor.sh)
    let out3 = Command::new(bin)
        .env("HOV_SKILLS_ALLOW_RETIRED", "1")
        .args([
            "--manifest",
            &man_path.display().to_string(),
            "--tooling-map",
            &map_path.display().to_string(),
            "jsm-wrap",
            "--dry-run",
            "--",
            "install",
            "cass",
            "--version",
            "3",
        ])
        .output()
        .unwrap();
    assert!(out3.status.success());
    assert!(String::from_utf8_lossy(&out3.stdout).contains("install cass --version 3"));
}

#[test]
fn cli_bare_subcommand_auto_resolves_manifest_and_tooling_map() {
    let bin = env!("CARGO_BIN_EXE_hov-skills");
    let tmp = TempDir::new("auto-resolve");
    let fake_repo = tmp.path().join("repo");
    let host_dir = tmp.path().join("host-cfg");
    write(
        &fake_repo.join("tools/hov-skills/tooling-map.toml"),
        &fs::read_to_string(default_map(tmp.path())).unwrap(),
    );
    write(
        &host_dir.join("skills-manifest.toml"),
        &format!("state_dir = \"{}\"\n", tmp.path().join("state").display()),
    );

    let out = Command::new(bin)
        .env("HOV_STACK_REPO", &fake_repo)
        .env("HOV_SKILLS_HOST_DIR", &host_dir)
        .args(["probe", "--json"])
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "bare `hov-skills probe --json` failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert!(stdout.contains("\"beads\""));
    assert!(stdout.contains("\"ubs\""));
}

#[test]
fn doctor_distinguishes_real_findings_from_guarded_noise_and_valid_symlinks() {
    let tmp = TempDir::new("doctor-precision");
    let up = tmp.path().join("up");
    let out = tmp.path().join("out");
    let state = tmp.path().join("state");
    let first_party = tmp.path().join("first-party/my-skill");
    write(&first_party.join("SKILL.md"), "---\nname: my-skill\n---\n");

    // 1. Clean skill with guarded commands, heredoc USAGE, dotfile probes, and "subscription" text
    write(&up.join("clean-skill/SKILL.md"), "---\nname: clean-skill\n---\n# Clean\n");
    write(
        &up.join("clean-skill/scripts/helper.sh"),
        r#"#!/usr/bin/env bash
usage() {
  cat <<USAGE
Mentions /ubs and bv --robot-triage in help text only.
USAGE
}
echo "Example: bash $0 Dicklesworthstone/mcp_agent_mail"
printf '## Heading (bv --robot-triage --diff-since)\n'
ev_unknown demo beads "blocked" "br blocked --json; bv --robot-triage --no-cache"
[[ -f "$PWD/.agent-mail-lock" ]] && echo "legacy lock"
if command -v bv >/dev/null 2>&1; then
  bv --robot-triage --no-cache
fi
if command -v ubs >/dev/null 2>&1; then
  ubs --ci .
fi
# jsm install checks subscription word (contains "ubs" substring) — must not false-positive!
reason="subscription required"
if jsm install "valid-skill"; then echo ok; fi
"#,
    );

    // 2. Bad skill with REAL unguarded invocation, else-branch leak, and retired jsm install
    write(&up.join("bad-skill/SKILL.md"), "---\nname: bad-skill\n---\n# Bad\n");
    write(
        &up.join("bad-skill/scripts/unguarded.sh"),
        "#!/usr/bin/env bash\nbv --robot-triage\n",
    );
    write(
        &up.join("bad-skill/scripts/else-leak.sh"),
        "#!/usr/bin/env bash\nif command -v ubs >/dev/null 2>&1; then\n  ubs --ci .\nelse\n  ubs --ci .\nfi\n",
    );
    write(
        &up.join("bad-skill/scripts/subst-leak.sh"),
        "#!/usr/bin/env bash\necho \"$(bv --robot-triage)\"\n",
    );
    write(
        &up.join("bad-skill/scripts/install-retired.sh"),
        "#!/usr/bin/env bash\nSKILLS=(cass)\nfor s in \"${SKILLS[@]}\"; do jsm install \"$s\"; done\n",
    );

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
            name: "claude".into(),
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
        unmanaged_allow: vec!["sbh".into()],
    };

    compile_all(&manifest, &tools, &retired, false, false).unwrap();

    // Add: valid first-party symlink, broken symlink, allowed unmanaged dir (sbh), real orphan dir
    #[cfg(unix)]
    {
        std::os::unix::fs::symlink(&first_party, out.join("my-skill")).unwrap();
        std::os::unix::fs::symlink(tmp.path().join("does-not-exist"), out.join("dangling-link"))
            .unwrap();
    }
    write(&out.join("sbh/SKILL.md"), "owned by sbh installer\n");
    write(&out.join("stray-orphan/SKILL.md"), "unexpected plain dir\n");

    let doc = run_doctor(&manifest, &tools, &retired).unwrap();

    // Valid first-party symlink is informational, not an orphan
    assert_eq!(doc.first_party_symlinks.len(), 1);
    assert_eq!(doc.first_party_symlinks[0].skill, "my-skill");

    // Broken symlink + stray plain dir ARE flagged; allowed `sbh` is NOT
    let orphan_keys: Vec<(&str, &str)> = doc
        .unmanaged_orphans
        .iter()
        .map(|o| (o.skill.as_str(), o.kind.as_str()))
        .collect();
    assert_eq!(
        orphan_keys,
        vec![("dangling-link", "broken_symlink"), ("stray-orphan", "dir")]
    );

    // Clean skill produces 0 script findings; bad skill catches both unguarded + else-leak + retired install
    let ug_locs: Vec<&str> = doc.unguarded_scripts.iter().map(|f| f.location.as_str()).collect();
    assert!(
        !ug_locs.iter().any(|l| l.starts_with("clean-skill/")),
        "clean-skill false positive: {ug_locs:?}"
    );
    assert!(ug_locs.contains(&"bad-skill/scripts/unguarded.sh"), "got {ug_locs:?}");
    assert!(ug_locs.contains(&"bad-skill/scripts/else-leak.sh"), "got {ug_locs:?}");
    assert!(ug_locs.contains(&"bad-skill/scripts/subst-leak.sh"), "got {ug_locs:?}");

    let inst_locs: Vec<&str> = doc
        .jsm_installer_scripts
        .iter()
        .map(|f| f.location.as_str())
        .collect();
    assert_eq!(inst_locs, vec!["bad-skill/scripts/install-retired.sh"]);
}

#[test]
fn doctor_plugin_collisions_skips_orphans_temp_node_modules_and_fixtures() {
    let tmp = TempDir::new("plugin-cache");
    let up = tmp.path().join("up");
    let out = tmp.path().join("out");
    let state = tmp.path().join("state");
    let pcache = tmp.path().join("plugins-cache");

    // Target has 5 compiled skills; only `real-collide` sits in an active plugin's `skills/` dir.
    for sk in [
        "real-collide",
        "orphaned-only",
        "temp-only",
        "fixture-only",
        "nodemod-only",
    ] {
        write(&up.join(format!("{sk}/SKILL.md")), &format!("---\nname: {sk}\n---\n# {sk}\n"));
    }

    // 1. Real active plugin collision (MUST be caught)
    write(
        &pcache.join("hov/my-plugin/1.0.0/skills/real-collide/SKILL.md"),
        "active plugin skill\n",
    );
    // 2. Orphaned plugin version awaiting Claude Code GC (MUST be ignored)
    write(&pcache.join("hov/old-plugin/0.9.0/.orphaned_at"), "1797377966534");
    write(
        &pcache.join("hov/old-plugin/0.9.0/skills/orphaned-only/SKILL.md"),
        "superseded plugin skill\n",
    );
    // 3. Temp clone directory during plugin install (MUST be ignored)
    write(
        &pcache.join("temp_subdir_12345.clone/my-plugin/1.0.0/skills/temp-only/SKILL.md"),
        "temp clone\n",
    );
    // 4. Experiment / test fixtures inside an active plugin (MUST be ignored)
    write(
        &pcache.join("hov/skill-tuner/0.10.1/experiments/run-1/fixture-only/SKILL.md"),
        "experiment fixture\n",
    );
    write(
        &pcache.join("hov/skill-tuner/0.10.1/tests/fixture-only/SKILL.md"),
        "test fixture\n",
    );
    // 5. node_modules inside an active plugin AND inside an overlay dir (MUST be ignored)
    write(
        &pcache.join("every-marketplace/ce/3.41.0/node_modules/nodemod-only/SKILL.md"),
        "vendored pkg\n",
    );
    let ov = tmp.path().join("overlays");
    write(&ov.join("real-collide/node_modules/pkg/run.sh"), "br create --title noise\n");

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
            name: "claude".into(),
            dir: out.display().to_string(),
            flavor: "claude".into(),
            sources: vec!["s".into()],
            only: vec![],
        }],
        overlay_dirs: vec![ov.display().to_string()],
        retired_files: vec![],
        state_dir: Some(state.display().to_string()),
        jsm_db: None,
        plugins_cache: Some(pcache.display().to_string()),
        unmanaged_allow: vec![],
    };

    compile_all(&manifest, &tools, &retired, false, false).unwrap();
    let doc = run_doctor(&manifest, &tools, &retired).unwrap();

    assert_eq!(
        doc.plugin_collisions,
        vec!["real-collide (also in plugin cache: hov/my-plugin/1.0.0/skills/real-collide/SKILL.md)"]
    );
    assert!(
        doc.stale_overlays.is_empty(),
        "node_modules under overlay_dirs should be skipped: {:?}",
        doc.stale_overlays
    );
}
