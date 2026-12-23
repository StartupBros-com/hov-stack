import { withTempDirectory, write } from "./helpers/fixtures.mjs";
import assert from "node:assert/strict";
import { mkdirSync, rmSync, symlinkSync } from "node:fs";
import { dirname, join } from "node:path";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

const posturePath = join(dirname(fileURLToPath(import.meta.url)), "..", "src", "posture.mjs");

const withRoot = (run) => withTempDirectory("dd-posture-", run);


const posture = (root, ...flags) =>
  spawnSync(process.execPath, [posturePath, root, "--json", ...flags], { encoding: "utf8" });

const GOOD_DESIGN = `---\nname: "x"\ncolors:\n  primary: "#182c56"\n---\n\n## Overview\nok\n`;

function seedWorkspace(root) {
  write(root, "pnpm-workspace.yaml", `packages:\n  - "apps/*"\n`);
  // healthy: system + wiring + UI
  write(root, "apps/healthy/package.json", `{"name":"healthy"}`);
  write(root, "apps/healthy/styles/x.css", `.a{}`);
  write(root, "apps/healthy/design/DESIGN.md", GOOD_DESIGN);
  write(root, "apps/healthy/AGENTS.md", "## Design system\nRead design/DESIGN.md first.\n");
  write(root, "apps/healthy/CLAUDE.md", "@AGENTS.md\n");
  // naked: UI, no system, no wiring
  write(root, "apps/naked/package.json", `{"name":"naked"}`);
  write(root, "apps/naked/components/a.tsx", `export const A = () => <a className="text-blue-600" />;`);
  write(root, "apps/naked/AGENTS.md", "no design here\n");
  // api-only: no UI — exempt entirely
  write(root, "apps/api-only/package.json", `{"name":"api"}`);
  write(root, "apps/api-only/src/server.ts", `export {};`);
  // enforcement at repo root
  write(root, ".github/workflows/design.yml", "run: node scan.mjs . --fail-on=color=10\n");
}

test("workspace posture: healthy passes, naked fails the right rows, api-only is exempt", () => {
  withRoot((root) => {
    seedWorkspace(root);
    const r = posture(root);
    assert.equal(r.status, 1, "one failing app fails the run");
    const d = JSON.parse(r.stdout);
    const apps = Object.fromEntries(d.results.map((x) => [x.app, Object.fromEntries(x.rows.map((row) => [row.check, row]))]));

    assert.ok(apps["apps/healthy"], "healthy app checked");
    for (const c of ["exists", "valid", "wired", "enforced"]) {
      assert.equal(apps["apps/healthy"][c].pass, true, `healthy ${c}`);
    }
    assert.equal(apps["apps/healthy"].followed.pass, null, "followed is INFO, never pass/fail");

    assert.equal(apps["apps/naked"].exists.pass, false);
    assert.equal(apps["apps/naked"].wired.pass, false);
    assert.match(apps["apps/naked"].wired.note, /inert/, "the wired failure explains the stake");

    assert.ok(!apps["apps/api-only"], "an app with no UI is exempt, not failed");
  });
});

test("enforced recognizes the pinned-npx invocation, not just scan.mjs", () => {
  // Found by dogfooding: the reference monorepo switched its gate to
  // `npx github:…design-rails#<sha>" scan . --fail-on=…` and posture reported
  // every app unenforced — the tool called its own gate missing.
  withRoot((root) => {
    seedWorkspace(root);
    write(
      root,
      ".github/workflows/design.yml",
      [
        "env:",
        "  DESIGN_RAILS_REF: 0123456789abcdef0123456789abcdef01234567",
        "run: |",
        '  npx -y "github:StartupBros-com/design-rails#${DESIGN_RAILS_REF}" scan . \\',
        "    --fail-on=color=10",
      ].join("\n"),
    );
    const d = JSON.parse(posture(root).stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    assert.equal(healthy.rows.find((r) => r.check === "enforced").pass, true);
  });
});

test("a design-rails mention without a scan verb is not enforcement", () => {
  withRoot((root) => {
    seedWorkspace(root);
    write(
      root,
      ".github/workflows/design.yml",
      "run: echo design-rails is great # --fail-on=color=10 in prose\n",
    );
    const d = JSON.parse(posture(root).stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    assert.equal(healthy.rows.find((r) => r.check === "enforced").pass, false);
  });
});

test("a root-level blend is itself a posture failure at a workspace root", () => {
  withRoot((root) => {
    seedWorkspace(root);
    write(root, "design/DESIGN.md", GOOD_DESIGN);
    const d = JSON.parse(posture(root).stdout);
    const rootResult = d.results.find((x) => x.app === ".");
    assert.ok(rootResult, "root checked");
    assert.equal(rootResult.rows[0].pass, false);
    assert.match(rootResult.rows[0].note, /no app owns/);
  });
});

test("the empty-frontmatter trap fails valid even when the file exists", () => {
  withRoot((root) => {
    seedWorkspace(root);
    write(root, "apps/healthy/design/DESIGN.md", `---\nname: "x"\n---\n\n## Overview\nprose only\n`);
    const d = JSON.parse(posture(root).stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    const valid = healthy.rows.find((r) => r.check === "valid");
    assert.equal(valid.pass, false);
    assert.match(valid.note, /lint-clean-but-empty/);
  });
});

// Claude Code 2.1.277+ reads AGENTS.md directly when no CLAUDE.md sits on the
// path — so an app that mentions the system in AGENTS.md alone is wired.
test("wired: an AGENTS.md with no CLAUDE.md anywhere on its path loads directly (Claude Code 2.1.277+)", () => {
  withRoot((root) => {
    seedWorkspace(root);
    rmSync(join(root, "apps/healthy/CLAUDE.md"));
    const d = JSON.parse(posture(root).stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    const wired = healthy.rows.find((r) => r.check === "wired");
    assert.equal(wired.pass, true);
    assert.match(wired.note, /loads AGENTS\.md directly/);
  });
});

// The user-scope ~/.claude/CLAUDE.md sits on the walk for every repo under
// $HOME, and Claude Code exempts it. Without the exemption the pass path above
// is reachable only from /tmp fixtures.
test("wired: the user-scope ~/.claude/CLAUDE.md is not a blocker for a repo under HOME", () => {
  withRoot((home) => {
    write(home, ".claude/CLAUDE.md", "# personal rules\n");
    const root = join(home, "SITES", "repo");
    seedWorkspace(root);
    rmSync(join(root, "apps/healthy/CLAUDE.md"));
    const env = { ...process.env, HOME: home };
    delete env.CLAUDE_CONFIG_DIR;
    const r = spawnSync(process.execPath, [posturePath, root, "--json"], { encoding: "utf8", env });
    const d = JSON.parse(r.stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    const wired = healthy.rows.find((r) => r.check === "wired");
    assert.equal(wired.pass, true, wired.note);
    // ...while a real ancestor CLAUDE.md in that same HOME still blocks.
    write(home, "CLAUDE.md", "@AGENTS.md\n");
    const r2 = spawnSync(process.execPath, [posturePath, root, "--json"], { encoding: "utf8", env });
    const wired2 = JSON.parse(r2.stdout).results.find((x) => x.app === "apps/healthy").rows.find((x) => x.check === "wired");
    assert.equal(wired2.pass, false);
    assert.match(wired2.note, /never loads/);
  });
});

// The planted negative from a real monorepo: the same app under a stub-pair
// root (CLAUDE.md = "@AGENTS.md") differs ONLY in the ancestor file, and now
// the engine attaches only nested files named CLAUDE.md — the app's AGENTS.md
// is dead content. An implementation that merely checks "AGENTS.md exists"
// passes both cases above and fails this one.
test("wired: an ancestor CLAUDE.md keeps Claude on the CLAUDE.md path, so an unstubbed nested AGENTS.md never loads", () => {
  withRoot((root) => {
    seedWorkspace(root);
    rmSync(join(root, "apps/healthy/CLAUDE.md"));
    write(root, "CLAUDE.md", "@AGENTS.md\n");
    const d = JSON.parse(posture(root).stdout);
    const healthy = d.results.find((x) => x.app === "apps/healthy");
    const wired = healthy.rows.find((r) => r.check === "wired");
    assert.equal(wired.pass, false);
    assert.match(wired.note, /never loads/);
    assert.match(wired.note, /CLAUDE\.md/);
  });
});

test("multi-brand posture: blend-suspect fails, brand rows judge each system (#9)", () => {
  const SHELL_DESIGN = `---\nname: "shell"\ncolors:\n  surface.canvas: "#0f0d15"\n---\n\n## Overview\nshell only\n`;
  withRoot((root) => {
    seedWorkspace(root);
    write(root, "apps/healthy/design/brands.json", JSON.stringify({
      neo: { surfaces: ["src/neo"], system: "design/neo/DESIGN.md" },
      ttr: { surfaces: ["src/shared/TtrHero.tsx"], system: null },
    }));
    // App-level file still claims a primary -> the funnels blend, caught.
    let d = JSON.parse(posture(root).stdout);
    let healthy = d.results.find((x) => x.app === "apps/healthy");
    const brandsRow = healthy.rows.find((r) => r.check === "brands");
    assert.equal(brandsRow.pass, false);
    assert.match(brandsRow.note, /one brand crowned over the others/);
    // Shell-only app file + derived, referenced brand system -> all green.
    write(root, "apps/healthy/design/DESIGN.md", SHELL_DESIGN);
    write(root, "apps/healthy/design/neo/DESIGN.md", GOOD_DESIGN);
    write(root, "apps/healthy/design/README.md", "registry: design/neo/DESIGN.md is neo's system\n");
    d = JSON.parse(posture(root).stdout);
    healthy = d.results.find((x) => x.app === "apps/healthy");
    assert.equal(healthy.rows.find((r) => r.check === "brands").pass, true);
    assert.equal(healthy.rows.find((r) => r.check === "brand:neo").pass, true);
    const ttr = healthy.rows.find((r) => r.check === "brand:ttr");
    assert.equal(ttr.pass, null, "registered-underived is INFO, not failure");
    assert.match(ttr.note, /registered, underived/);
    // An unreferenced brand system is unreachable -> that brand fails.
    write(root, "apps/healthy/design/README.md", "registry mentions nothing\n");
    d = JSON.parse(posture(root).stdout);
    healthy = d.results.find((x) => x.app === "apps/healthy");
    const neo = healthy.rows.find((r) => r.check === "brand:neo");
    assert.equal(neo.pass, false);
    assert.match(neo.note, /unreachable/);
  });
});

test("@brand budget keys without a parent floor get flagged in enforced (adversarial)", () => {
  withRoot((root) => {
    seedWorkspace(root);
    write(root, "apps/healthy/design/brands.json", JSON.stringify({
      neo: { surfaces: ["styles"], system: null },
    }));
    write(root, ".github/workflows/design.yml",
      "run: node scan.mjs . --fail-on=color=10,apps/healthy@neo:color=5\n");
    let d = JSON.parse(posture(root).stdout);
    let healthy = d.results.find((x) => x.app === "apps/healthy");
    assert.match(healthy.rows.find((r) => r.check === "enforced").note, /no apps\/healthy:<detector> parent floor/);
    // With the floor present, no flag.
    write(root, ".github/workflows/design.yml",
      "run: node scan.mjs . --fail-on=color=10,apps/healthy:color=8,apps/healthy@neo:color=5\n");
    d = JSON.parse(posture(root).stdout);
    healthy = d.results.find((x) => x.app === "apps/healthy");
    const note = healthy.rows.find((r) => r.check === "enforced").note;
    assert.doesNotMatch(note, /parent floor/);
  });
});

// ---- what was looked at (#1282) ----

const WORKSPACE = `packages:\n  - "apps/*"\n`;

/** A pnpm workspace holding `files` and symlinks `links`, run both ways. */
function run(files, globs = WORKSPACE, links = {}) {
  return withRoot((root) => {
    write(root, "pnpm-workspace.yaml", globs);
    for (const [path, body] of Object.entries(files)) write(root, path, body);
    for (const [path, target] of Object.entries(links)) {
      mkdirSync(dirname(join(root, path)), { recursive: true });
      symlinkSync(target, join(root, path));
    }
    const json = posture(root);
    const plain = spawnSync(process.execPath, [posturePath, root], { encoding: "utf8" });
    assert.equal(plain.status, json.status, "both forms agree on the exit code");
    return { status: json.status, d: JSON.parse(json.stdout), text: plain.stdout };
  });
}

const PKG = { "apps/web/package.json": "{}" };
const API = { "apps/api/package.json": "{}", "apps/api/src/server.ts": "export {};" };

for (const file of ["src/App.vue", "app.vue", "pages/index.vue", "src/pages/index.astro", "src/routes/+page.svelte", "src/App.tsx", "frontend/main.jsx"]) {
  test(`UI in ${file} is checked, not passed unseen`, () => {
    const { status, d, text } = run({ ...PKG, [`apps/web/${file}`]: "<div />" });
    assert.equal(status, 1);
    assert.deepEqual(d.checked, ["apps/web"]);
    assert.equal(d.verdict, "fail");
    assert.match(text, /checked: apps\/web/);
    assert.match(text, /posture: FAIL/);
  });
}

test("an API-only workspace needs no check, and is not called a PASS", () => {
  const { status, d, text } = run({ ...API, "apps/api/dist/admin.css": "a{}" });
  assert.equal(status, 0);
  assert.equal(d.failed, false);
  assert.equal(d.verdict, "nothing-to-check");
  assert.deepEqual(d.noUi, ["apps/api"]);
  assert.match(text, /nothing needed checking — no UI found in apps\/api/);
  assert.doesNotMatch(text, /PASS/);
});

test("a mixed workspace names what it checked and what had no UI", () => {
  const { status, d, text } = run({ ...PKG, ...API, "apps/web/src/App.vue": "<template />" });
  assert.equal(status, 1);
  assert.deepEqual(d.checked, ["apps/web"]);
  assert.deepEqual(d.noUi, ["apps/api"]);
  assert.match(text, /no UI found: apps\/api/);
});

for (const [name, files, globs] of [
  ["an empty workspace", {}, WORKSPACE],
  ["a UI only in packages/", { "packages/ui/package.json": "{}", "packages/ui/src/b.tsx": "" }, `packages:\n  - "packages/*"\n`],
  ["a UI under a glob outside apps/", { "sites/www/package.json": "{}", "sites/www/src/a.astro": "" }, `packages:\n  - 'sites/*' # marketing\n`],
  ["a UI beside API-only apps", { ...API, "packages/ui/package.json": "{}", "packages/ui/b.vue": "" }, WORKSPACE],
  ["a UI in an apps/ folder with no package.json", { ...API, "apps/web/index.svelte": "" }, WORKSPACE],
]) {
  test(`${name} is not a pass`, () => {
    const { status, d, text } = run(files, globs);
    assert.equal(status, 1);
    assert.equal(d.failed, true);
    assert.equal(d.verdict, "nothing-examined");
    assert.deepEqual(d.results, []);
    assert.match(text, /posture: NOTHING CHECKED — /);
    assert.doesNotMatch(text, /PASS/);
  });
}

test("folders that were not looked at are named, flow-style globs included", () => {
  const files = { ...API, "services/pay/package.json": "{}", "packages/ui/package.json": "{}", "packages/ui/b.tsx": "" };
  const { d, text } = run(files, `packages: ["apps/*", "services/*"]\n`);
  assert.deepEqual(d.notLookedAt, [
    { path: "packages/ui", ui: true },
    { path: "services/pay", ui: false },
  ]);
  assert.match(text, /not checked: packages\/ui \(has UI files\), services\/pay \(no UI found\)/);
});

test("a PASS with a UI package left unchecked says so", () => {
  const { status, text } = run({
    ...PKG,
    "apps/web/src/App.vue": "",
    "apps/web/design/DESIGN.md": GOOD_DESIGN,
    "apps/web/CLAUDE.md": "Read design/DESIGN.md.",
    ".github/workflows/d.yml": "run: node scan.mjs . --fail-on=color=1",
    "packages/ui/package.json": "{}",
    "packages/ui/b.tsx": "",
  });
  assert.equal(status, 0);
  assert.match(text, /PASS for the apps checked only — UI may also sit in packages\/ui/);
});

test("a walk that hits its limit is 'could not tell', not 'no UI'", () => {
  const files = { ...API, "apps/api/data/sub/x.ts": "" };
  for (let i = 0; i < 20000; i++) files[`apps/api/data/${i}.json`] = "";
  const { status, d, text } = run(files);
  assert.equal(status, 1);
  assert.equal(d.verdict, "incomplete");
  assert.deepEqual(d.unknown, ["apps/api"]);
  assert.deepEqual(d.noUi, []);
  assert.match(text, /could not tell whether apps\/api has UI/);
});

for (const [name, workspaces] of [["array", ["apps/*"]], ["object", { packages: ["apps/*"] }]]) {
  test(`npm, Yarn and Bun workspaces (${name} form in package.json) are workspaces too`, () => {
    withRoot((root) => {
      write(root, "package.json", JSON.stringify({ workspaces }));
      write(root, "apps/web/package.json", "{}");
      write(root, "apps/web/src/App.vue", "");
      // Everything the root needs to pass as a single app.
      write(root, "design/DESIGN.md", GOOD_DESIGN);
      write(root, "CLAUDE.md", "Read design/DESIGN.md first.\n");
      write(root, ".git/HEAD", "");
      write(root, ".github/workflows/design.yml", "run: node scan.mjs . --fail-on=color=10\n");
      const r = posture(root);
      assert.equal(r.status, 1);
      assert.deepEqual(JSON.parse(r.stdout).checked, [".", "apps/web"]);
    });
  });
}

test("a settings-only pnpm-workspace.yaml over one package checks that package", () => {
  const settings = "onlyBuiltDependencies:\n  - esbuild\n";
  const ui = run({ "package.json": "{}", "src/App.vue": "" }, settings);
  assert.equal(ui.status, 1);
  assert.deepEqual(ui.d.checked, ["."]);
  const api = run({ "package.json": "{}", "src/server.ts": "" }, settings);
  assert.equal(api.status, 0);
  assert.equal(api.d.verdict, "nothing-to-check");
});

// ---- wired means loaded ----

const wiredRow = (files) =>
  run({ ...PKG, "apps/web/src/App.tsx": "", ...Object.fromEntries(Object.entries(files).map(([k, v]) => [`apps/web/${k}`, v])) })
    .d.results[0].rows.find((r) => r.check === "wired");

const AGENTS = "Read design/DESIGN.md first.\n";
const IMPORT = "@AGENTS.md"; // after an escaped newline it scans as an email address

for (const [name, files, note] of [
  ["CLAUDE.md alone", { "CLAUDE.md": AGENTS }, /^CLAUDE\.md names it$/],
  [".claude/CLAUDE.md alone", { ".claude/CLAUDE.md": AGENTS }, /^\.claude\/CLAUDE\.md names it$/],
  ["an @AGENTS.md pointer", { "AGENTS.md": AGENTS, "CLAUDE.md": "@AGENTS.md\n" }, /^AGENTS\.md names it; CLAUDE\.md imports it$/],
  ["a pointer from .claude/", { "AGENTS.md": AGENTS, ".claude/CLAUDE.md": "@../AGENTS.md\n" }, /AGENTS\.md names it; \.claude\/CLAUDE\.md imports it/],
  ["a two-hop import", { "AGENTS.md": AGENTS, "CLAUDE.md": "@docs/r.md\n", "docs/r.md": "@../AGENTS.md\n" }, /AGENTS\.md names it/],
]) {
  test(`wired by ${name}, and the note names the right file`, () => {
    const row = wiredRow(files);
    assert.equal(row.pass, true, row.note);
    assert.match(row.note, note);
  });
}

for (const [name, claude] of [
  ["says nothing about it", "Use local tools.\n"],
  ["only mentions AGENTS.md", "See AGENTS.md.\n"],
  ["imports it inside a code block", `\`\`\`\n${IMPORT}\n\`\`\`\n`],
  ["imports it inside a code span", "Write `@AGENTS.md` here.\n"],
  ["imports it inside a comment", `<!--\n${IMPORT}\n-->\n`],
]) {
  test(`not wired when the sibling CLAUDE.md ${name}`, () => {
    const row = wiredRow({ "AGENTS.md": AGENTS, "CLAUDE.md": claude });
    assert.equal(row.pass, false, row.note);
    assert.match(row.note, /AGENTS\.md names it but CLAUDE\.md never imports it/);
  });
}

test("brand scopes without an AGENTS.md report rows instead of crashing", () => {
  const { d } = run({
    ...PKG,
    "apps/web/src/App.tsx": "",
    "apps/web/design/brands.json": `{"neo":{"surfaces":["src"],"system":"design/neo/DESIGN.md"}}`,
    "apps/web/design/neo/DESIGN.md": GOOD_DESIGN,
  });
  assert.equal(d.results[0].rows.find((r) => r.check === "brand:neo").pass, false);
});

test("a member outside the root is named, and a stray backtick does not hide a later import", () => {
  const { status, d } = run(API, `packages:\n  - "apps/*"\n  - "../shared"\n`);
  assert.equal(status, 1);
  assert.deepEqual(d.notLookedAt, [{ path: "../shared", ui: null }]);
  assert.equal(wiredRow({ "AGENTS.md": AGENTS, "CLAUDE.md": `a stray \` tick\n\n${IMPORT}\n\nand \`code\`\n` }).pass, true);
});

// ---- UI that is not in a .tsx, .vue or stylesheet ----

const dep = (name, key = "dependencies") => JSON.stringify({ [key]: { [name]: "1" } });

for (const [name, files] of [
  ["a Next app written in .js", { "apps/web/package.json": dep("next"), "apps/web/pages/index.js": "export default () => <a />;" }],
  ["a lit app with a devDependency", { "apps/web/package.json": dep("lit", "devDependencies"), "apps/web/src/a.ts": "" }],
  ["an index.html app", { ...PKG, "apps/web/index.html": "<h1>hi</h1>", "apps/web/main.js": "" }],
]) {
  test(`${name} is checked`, () => {
    const { status, d } = run(files);
    assert.equal(status, 1);
    assert.deepEqual(d.checked, ["apps/web"]);
  });
}

test("an API app with plain .js files stays exempt, whatever the root depends on", () => {
  const { status, d } = run({
    "package.json": dep("react"),
    "apps/api/package.json": dep("express"),
    "apps/api/server.js": "",
  });
  assert.equal(status, 0);
  assert.equal(d.verdict, "nothing-to-check");
  assert.deepEqual(d.noUi, ["apps/api"]);
});

test("a .js package under packages/ with a UI dependency is named as unchecked UI", () => {
  const { status, d } = run({ ...API, "packages/ui/package.json": dep("react"), "packages/ui/index.js": "" });
  assert.equal(status, 1);
  assert.deepEqual(d.notLookedAt, [{ path: "packages/ui", ui: true }]);
});

test("a .js member outside apps/ and packages/ with a UI dependency is unchecked UI", () => {
  const files = { ...API, "sites/www/package.json": dep("react"), "sites/www/index.js": "" };
  const { status, d } = run(files, `packages:\n  - "apps/*"\n  - "sites/*"\n`);
  assert.equal(status, 1);
  assert.deepEqual(d.notLookedAt, [{ path: "sites/www", ui: true }]);
});

// ---- UI at the workspace root ----

for (const [name, extra] of [
  ["beside packages/*", { "packages/util/package.json": "{}" }],
  ["beside apps/api", API],
]) {
  test(`a root app ${name} is checked as an app, its own DESIGN.md included`, () => {
    const { status, d, text } = run({
      "package.json": "{}",
      "src/App.tsx": "",
      "design/DESIGN.md": GOOD_DESIGN,
      "CLAUDE.md": "Read design/DESIGN.md.",
      ".github/workflows/d.yml": "run: node scan.mjs . --fail-on=color=1",
      ...extra,
    });
    assert.equal(status, 0, text);
    assert.deepEqual(d.checked, ["."]);
    assert.equal(d.results.length, 1);
    assert.equal(d.results[0].rows.find((r) => r.check === "exists").pass, true);
    assert.equal(d.verdict, "pass");
  });
}

test("a root package with its own index.html beside apps/api is checked as an app", () => {
  const { status, d } = run({ "package.json": "{}", "index.html": "", "src/main.js": "", ...API });
  assert.equal(status, 1);
  assert.deepEqual(d.checked, ["."]);
  assert.deepEqual(d.noUi, ["apps/api"]);
});

test("a root design/DESIGN.md beside a real app is still a blend", () => {
  const { d } = run({ "package.json": "{}", "src/App.tsx": "", ...PKG, "apps/web/src/App.tsx": "", "design/DESIGN.md": GOOD_DESIGN });
  assert.deepEqual(d.checked, [".", "apps/web"]);
  assert.match(d.results[0].rows[0].note, /no app owns/);
  assert.deepEqual(d.notLookedAt, [{ path: "src", ui: true }]);
});

test("an API-only workspace with a stray docs stylesheet names it and exits 0", () => {
  const { status, d, text } = run({ "package.json": "{}", ...API, "docs/theme.css": "a{}" });
  assert.equal(status, 0, text);
  assert.equal(d.verdict, "nothing-to-check");
  assert.deepEqual(d.notLookedAt, [{ path: "docs", ui: true }]);
  assert.match(text, /not checked: docs \(has UI files\)/);
  assert.match(text, /nothing needed checking — no UI found in apps\/api; not checked: docs/);
  assert.doesNotMatch(text, /PASS/);
});

test("root source UI without a root package is named by folder, never as '.'", () => {
  const { d } = run({ ...API, "src/App.tsx": "", "theme.css": "" });
  assert.deepEqual(d.notLookedAt.map((n) => n.path), ["src", "theme.css"]);
});

// ---- symlinks ----

test("a symlinked app is checked", () => {
  const { status, d } = run({ "web/package.json": "{}", "web/src/App.vue": "" }, WORKSPACE, { "apps/web": "../web" });
  assert.equal(status, 1);
  assert.deepEqual(d.checked, ["apps/web"]);
  assert.deepEqual(d.notLookedAt, [], "the link's target is not named a second time");
});

test("a symlinked package is named", () => {
  const { d } = run({ ...API, "ui/package.json": "{}", "ui/b.vue": "" }, WORKSPACE, { "packages/ui": "../ui" });
  assert.deepEqual(d.notLookedAt[0], { path: "packages/ui", ui: true });
});

test("a broken or looping symlink does not crash the run", () => {
  const { status, d } = run(API, WORKSPACE, { "apps/gone": "../nowhere", "apps/loop": "loop" });
  assert.equal(status, 0);
  assert.deepEqual(d.noUi, ["apps/api"]);
});

// ---- imports inside code blocks ----

for (const [name, claude] of [
  ["an indented code block", "Example:\n\n    @AGENTS.md\n"],
  ["a later line of an indented code block", "Example:\n\n    x\n\n    @AGENTS.md\n"],
  ["a fence holding a ```bash line", `\`\`\`\n\`\`\`bash\n${IMPORT}\n\`\`\`\n`],
]) {
  test(`not wired when the @AGENTS.md sits in ${name}`, () => {
    const row = wiredRow({ "AGENTS.md": AGENTS, "CLAUDE.md": claude });
    assert.equal(row.pass, false, row.note);
  });
}

for (const [name, claude] of [
  ["indented inside a list item", "- Rules:\n\n    @AGENTS.md\n"],
  ["indented under a paragraph line", "Rules:\n    @AGENTS.md\n"],
  ["after a closed fence", `\`\`\`bash\nls\n\`\`\`  \n${IMPORT}\n`],
]) {
  test(`wired when the @AGENTS.md is ${name}`, () => {
    const row = wiredRow({ "AGENTS.md": AGENTS, "CLAUDE.md": claude });
    assert.equal(row.pass, true, row.note);
  });
}
