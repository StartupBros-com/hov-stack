#!/usr/bin/env node
/*
  design-drift posture — dependency-free (#272 checklist, executable form).

  The product question, as a pass/fail table: is this codebase's design-system
  posture right? Five checks per app:

    exists    design/DESIGN.md at APP scope (a monorepo-root system is a FAIL:
              a blend is a system no app owns)
    valid     frontmatter carries real colour tokens (structural; the official
              `designmd lint` is the deeper manual pass — remember it scores an
              EMPTY frontmatter clean, which is why this check exists at all)
    wired     an instruction file Claude Code actually loads names
              design/DESIGN.md: the app's CLAUDE.md or .claude/CLAUDE.md, a
              file one of those @imports (an @AGENTS.md pointer counts), or
              its AGENTS.md with no
              project CLAUDE.md anywhere on the path above it (the user-scope
              ~/.claude/CLAUDE.md is exempt), which Claude Code 2.1.277+
              reads directly. An AGENTS.md under an ancestor
              CLAUDE.md never loads (the engine attaches only nested files
              named CLAUDE.md) — a DESIGN.md no agent reads is inert; that
              exact miss survived two days of tooling work on the repo that
              motivated this tool
    followed  INFO: the app's current raw-colour / palette-utility counts —
              the trend line migrations move
    enforced  a CI workflow runs the scanner with --fail-on budgets

  At a workspace root (manifest-detected) every apps/* unit with UI is
  checked, or the root package itself when no unit has UI and the root's source
  folders or index.html do; a single app dir is checked alone. The output says what was
  checked, what has no UI, and which folders were not looked at. Exit 1 if any
  app FAILs a non-INFO check, if an app could not be read far enough to tell
  whether it has UI, or if there was nothing to examine. Stray UI files in
  other root folders are named and do not fail the run.

  Usage:
    node posture.mjs <app-or-workspace-root> [--json]
*/

import { existsSync, readFileSync, readdirSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, extname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { SKIP_DIRS, UI_EXT } from "./file-types.mjs";

const __dirname = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const root = resolve(args.find((a) => !a.startsWith("-")) || ".");
const asJson = args.includes("--json");

const read = (p) => {
  try {
    return readFileSync(p, "utf8");
  } catch {
    return null;
  }
};

const isDirectory = (p) => {
  try {
    return statSync(p).isDirectory();
  } catch {
    return false; // a broken or looping symlink
  }
};
// `links` counts a symlink to a directory too: only for the folders directly
// under apps/ and packages/. No walk follows one any deeper, so no cycles.
const subdirs = (dir, links = false) => {
  try {
    return readdirSync(dir, { withFileTypes: true })
      .filter((e) => !SKIP_DIRS.has(e.name))
      .filter((e) => e.isDirectory() || (links && e.isSymbolicLink() && isDirectory(join(dir, e.name))))
      .map((e) => join(dir, e.name));
  } catch {
    return [];
  }
};
const isPackage = (dir) => existsSync(join(dir, "package.json"));
const parseJson = (p) => {
  try {
    return JSON.parse(read(p) || "");
  } catch {
    return null;
  }
};

/** The member globs a workspace declares (pnpm, npm/yarn, lerna). */
function memberGlobs(r) {
  const yaml = (read(join(r, "pnpm-workspace.yaml")) || "").replace(/(^|\s)#.*$/gm, "");
  const block = yaml.match(/^packages:[ \t]*(\[[^\]]*\]|(?:\r?\n(?:[ \t-].*)?)*)/m)?.[1] || "";
  const pnpm = block.startsWith("[")
    ? block.slice(1, -1).split(",")
    : [...block.matchAll(/^[ \t]*-[ \t]+(.*)$/gm)].map((m) => m[1]);
  const pkg = parseJson(join(r, "package.json"))?.workspaces;
  return [pnpm, Array.isArray(pkg) ? pkg : pkg?.packages, parseJson(join(r, "lerna.json"))?.packages]
    .flatMap((list) => (Array.isArray(list) ? list : []))
    .map((g) => String(g).trim().replace(/^["']|["']$/g, "").replace(/^\.\//, "").replace(/\/$/, ""))
    .filter(Boolean);
}

const globRe = (glob) =>
  new RegExp(
    `^${glob
      .replace(/[.+^$()|[\]\\]/g, "\\$&")
      .replace(/\{([^}]*)\}/g, (_, alts) => `(?:${alts.split(",").join("|")})`)
      .replace(/\*\*\/|\*\*|\*|\?/g, (t) => ({ "**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]" })[t])}$`,
  );

/** null when `r` is not a workspace root. `units` get the checks; `others` are
 *  the folders that may hold code and do not. */
// npm, Yarn and Bun declare members in package.json alone.
const hasManifest = (r) =>
  ["pnpm-workspace.yaml", "turbo.json", "lerna.json"].some((f) => existsSync(join(r, f))) || memberGlobs(r).length > 0;

function workspace(r) {
  if (!hasManifest(r)) return null;
  const globs = memberGlobs(r);
  const appsDir = join(r, "apps");
  const packagesDir = join(r, "packages");
  // A manifest that only carries settings (pnpm 10, turbo) over one package:
  // the root is the app.
  if (!globs.length && isPackage(r) && !existsSync(appsDir) && !existsSync(packagesDir)) return null;

  const apps = subdirs(appsDir, true);
  const units = apps.filter(isPackage);
  const others = new Set([...apps, ...subdirs(packagesDir, true).filter(isPackage)]);
  const include = globs.filter((g) => !g.startsWith("!") && !g.startsWith("..")).map(globRe);
  const exclude = globs.filter((g) => g.startsWith("!")).map((g) => globRe(g.slice(1)));
  const find = (dir, depth) => {
    for (const d of subdirs(dir)) {
      const rel = relative(r, d).split(sep).join("/");
      if (isPackage(d) && include.some((re) => re.test(rel)) && !exclude.some((re) => re.test(rel))) others.add(d);
      if (depth < 5) find(d, depth + 1);
    }
  };
  if (include.length) find(r, 1);
  for (const u of units) others.delete(u);
  return {
    units,
    others: [...others].sort(),
    // Members outside the root are never walked, so their UI is unknown.
    outside: globs.filter((g) => g.startsWith("..")),
  };
}

const WALK_LIMIT = 20000;

// An app can keep all its UI in .js, .ts or .html, so these dependencies say it
// has one. Never asked of a workspace root, which may list them for tooling.
const UI_DEPS = [
  "react", "preact", "next", "vue", "nuxt", "svelte", "@sveltejs/kit",
  "astro", "solid-js", "lit", "@angular/core", "@builder.io/qwik",
];
const dependsOnUi = (dir) => {
  const pkg = parseJson(join(dir, "package.json"));
  const deps = { ...pkg?.dependencies, ...pkg?.devDependencies };
  return UI_DEPS.some((name) => Object.hasOwn(deps, name));
};

/** UI-bearing = has a styles dir or any file of a UI type the scanner reads; a
 *  `unit` (an app, package or other member, not a workspace root) also by a UI dependency or
 *  an index.html. A pure API/worker app is exempt from design posture rather
 *  than failed for lacking a system. null = could not tell: the walk stopped
 *  early. */
function bearsUi(app, { skip = [], unit = false } = {}) {
  if (existsSync(join(app, "styles")) || (unit && dependsOnUi(app))) return true;
  const stack = [app];
  let seen = 0;
  let unread = false;
  while (stack.length && seen < WALK_LIMIT) {
    const dir = stack.pop();
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      unread = true;
      continue;
    }
    for (const e of entries) {
      seen++;
      if (e.isFile() && (UI_EXT.has(extname(e.name)) || (unit && e.name === "index.html"))) return true;
      const full = join(dir, e.name);
      if (e.isDirectory() && !SKIP_DIRS.has(e.name) && !skip.includes(full)) stack.push(full);
    }
  }
  return stack.length || unread ? null : false;
}

// Claude Code 2.1.277+ reads an AGENTS.md directly only when no CLAUDE.md,
// .claude/CLAUDE.md, or CLAUDE.local.md exists in the working directory or ANY
// ancestor up to the filesystem root. One such file anywhere on the path keeps
// the engine on the CLAUDE.md path for the whole project, and the engine then
// attaches nested instruction files named CLAUDE.md only — so a nested
// AGENTS.md with no sibling pointer is dead content. Returns the nearest such
// file at or above `dir`, or null.
//
// The one file on that walk that does NOT count is the user-scope
// ~/.claude/CLAUDE.md (or $CLAUDE_CONFIG_DIR/CLAUDE.md): the engine loads it
// as personal instructions in every session, and the plugin exempts it from
// the check. Without this exemption every repo under $HOME reads as blocked,
// because the walk passes $HOME and finds $HOME/.claude/CLAUDE.md there.
const CLAUDE_MD_NAMES = ["CLAUDE.md", join(".claude", "CLAUDE.md"), "CLAUDE.local.md"];
const USER_CLAUDE_MD = resolve(process.env.CLAUDE_CONFIG_DIR || join(homedir(), ".claude"), "CLAUDE.md");
function claudeMdOnPath(dir) {
  let d = dir;
  for (;;) {
    for (const name of CLAUDE_MD_NAMES) {
      const p = join(d, name);
      if (resolve(p) === USER_CLAUDE_MD) continue;
      if (existsSync(p)) return p;
    }
    const parent = dirname(d);
    if (parent === d) return null;
    d = parent;
  }
}

/** Markdown as Claude Code parses it for @imports and mentions: code blocks
 *  (fenced or indented) and spans dropped for imports, block-level HTML comments
 *  stripped. */
const uncommented = (md) => md.replace(/^[ \t]*<!--[\s\S]*?-->/gm, "");
function prose(md) {
  let fence = null;
  let comment = false;
  let indented = false;
  let list = false;
  let blank = true;
  const kept = md.split("\n").filter((line) => {
    const mark = line.match(/^\s*(`{3,}|~{3,})(.*)$/s);
    if (fence) {
      // A closing fence carries nothing but whitespace: ```bash is content.
      if (mark && mark[1].startsWith(fence) && !mark[2].trim()) fence = null;
      return false;
    }
    if (comment) {
      comment = !line.includes("-->");
      return true;
    }
    const afterBlank = blank;
    blank = !line.trim();
    if (blank) return true;
    // Four spaces after a blank line is a code block, except inside a list item.
    indented = /^(?: {4}| {0,3}\t)/.test(line) && !list && (indented || afterBlank);
    if (indented) return false;
    if (/^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:\s|$)/.test(line)) list = true;
    else if (afterBlank && /^\S/.test(line)) list = false;
    if (mark) {
      fence = mark[1];
      return false;
    }
    comment = /^ {0,3}<!--/.test(line) && !line.includes("-->");
    return true;
  });
  return uncommented(kept.join("\n")).replace(/(`+)(?:(?!\n[ \t]*\n)[\s\S])*?\1/g, "");
}

/** `entry` and everything it @imports from inside `bound`, four hops deep. */
function loadedFrom(entry, bound) {
  const files = new Map();
  let next = [entry];
  for (let hop = 0; hop <= 4 && next.length; hop++) {
    const found = [];
    for (const file of next) {
      const text = files.has(file) ? null : read(file);
      if (text === null) continue;
      files.set(file, text);
      for (const m of prose(text).matchAll(/(?:^|\s)@((?:\\ |\S)+)/g)) {
        const target = resolve(dirname(file), m[1].replace(/\\ /g, " "));
        // An import from outside the project waits for each user's approval.
        if (!relative(bound, target).startsWith("..")) found.push(target);
      }
    }
    next = found;
  }
  return files;
}

const NAMES_DESIGN = /design\/DESIGN\.md/;

function wiredRow(app, bound) {
  const name = (p) => relative(app, p).split(sep).join("/");
  const agentsPath = join(app, "AGENTS.md");
  const own = CLAUDE_MD_NAMES.slice(0, 2)
    .map((n) => join(app, n))
    .filter(existsSync);
  // AGENTS.md loads directly only if nothing CLAUDE.md-shaped sits on the path
  // from the app up to the root.
  const blocker = claudeMdOnPath(app);
  const entries = blocker ? own : [...own, agentsPath];
  for (const entry of entries) {
    for (const [file, text] of loadedFrom(entry, bound)) {
      if (!NAMES_DESIGN.test(uncommented(text))) continue;
      const note =
        file !== entry
          ? `${name(file)} names it; ${name(entry)} imports it`
          : entry === agentsPath
            ? "AGENTS.md names it; no CLAUDE.md on the path, so Claude Code 2.1.277+ loads AGENTS.md directly"
            : `${name(entry)} names it`;
      return { check: "wired", pass: true, note };
    }
  }
  return {
    check: "wired",
    pass: false,
    note: !NAMES_DESIGN.test(uncommented(read(agentsPath) || ""))
      ? "agent instructions never mention design/DESIGN.md — the file is inert"
      : own.length
        ? `AGENTS.md names it but ${own.map(name).join(" and ")} never imports it — the file is inert (add an @AGENTS.md line)`
        : `no CLAUDE.md here and ${name(blocker)} keeps Claude Code on the CLAUDE.md path — this AGENTS.md never loads (add an @AGENTS.md pointer)`,
  };
}

function checkApp(app, repoRoot) {
  const rows = [];
  const designMd = join(app, "design", "DESIGN.md");
  const exists = existsSync(designMd);
  rows.push({ check: "exists", pass: exists, note: exists ? "design/DESIGN.md" : "no design/DESIGN.md — derive with propose.mjs" });

  let valid = false;
  if (exists) {
    const md = read(designMd) || "";
    const fm = md.split("\n---\n")[0];
    const colorLines = [...fm.matchAll(/^ {2}[a-z0-9.-]+: "#[0-9a-fA-F]{6}"$/gm)];
    valid = /^colors:$/m.test(fm) && colorLines.length >= 1;
  }
  rows.push({
    check: "valid",
    pass: valid,
    note: valid
      ? "frontmatter carries colour tokens"
      : exists
        ? "frontmatter has no colour tokens (the lint-clean-but-empty trap)"
        : "n/a — no file",
  });

  const agents = read(join(app, "AGENTS.md")) || "";
  rows.push(wiredRow(app, repoRoot === "/" ? app : repoRoot));

  // Brand scopes (#9): an app with design/brands.json is a multi-brand
  // surface, and its posture is judged per brand. The check that would have
  // caught the original blend: a brands registry alongside an app-level
  // DESIGN.md that still claims a `primary` is one brand crowned over the
  // others — the app file's job is the shared shell.
  const brandsPath = join(app, "design", "brands.json");
  if (existsSync(brandsPath)) {
    let brands = null;
    try {
      brands = JSON.parse(read(brandsPath) || "");
    } catch {
      rows.push({ check: "brands", pass: false, note: "design/brands.json is not valid JSON — a broken registry fences nothing" });
    }
    if (brands) {
      const appFm = exists ? (read(designMd) || "").split("\n---\n")[0] : "";
      const claimsBrand = /^ {2}(primary|action\.primary):/m.test(appFm);
      rows.push({
        check: "brands",
        pass: !claimsBrand,
        note: claimsBrand
          ? `brands.json declares ${Object.keys(brands).length} brands but the app-level DESIGN.md still claims a primary — one brand crowned over the others; keep the app file to shared shell`
          : `${Object.keys(brands).length} brands registered; app-level file is shell-only`,
      });
      for (const [name, b] of Object.entries(brands)) {
        if (b.system === null) {
          rows.push({ check: `brand:${name}`, pass: null, note: "registered, underived — colours attributed; derive when its page ships" });
          continue;
        }
        const sysPath = join(app, b.system);
        const sysExists = existsSync(sysPath);
        const sysFm = sysExists ? (read(sysPath) || "").split("\n---\n")[0] : "";
        const sysValid = /^colors:$/m.test(sysFm) && /^ {2}[a-z0-9.-]+: "#[0-9a-fA-F]{6}"$/m.test(sysFm);
        const sysMentioned = agents.includes(b.system) || (read(join(app, "design", "README.md")) || "").includes(b.system);
        const pass = sysExists && sysValid && sysMentioned;
        rows.push({
          check: `brand:${name}`,
          pass,
          note: pass
            ? b.system
            : !sysExists
              ? `${b.system} missing — derive it`
              : !sysValid
                ? `${b.system} has no colour tokens in frontmatter`
                : `${b.system} not referenced by AGENTS.md or design/README.md — unreachable`,
        });
      }
    }
  }

  // INFO: current drift counts, app-scoped.
  const scan = spawnSync(process.execPath, [join(__dirname, "scan.mjs"), app, "--json", "--only=color,palette"], {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  let followedNote = "scan failed";
  if (scan.status === 0) {
    try {
      const f = JSON.parse(scan.stdout).findings;
      followedNote = `raw colours ${f.color?.occurrences ?? "?"}, palette utilities ${f.palette?.occurrences ?? "?"} — the trend migrations move`;
    } catch {}
  }
  rows.push({ check: "followed", pass: null, note: followedNote });

  let enforced = false;
  let enforcedNote = "no workflow runs the scanner with --fail-on";
  const relApp = relative(repoRoot, app).split(sep).join("/");
  const wfDir = join(repoRoot, ".github", "workflows");
  if (existsSync(wfDir)) {
    for (const e of readdirSync(wfDir)) {
      const wf = read(join(wfDir, e)) || "";
      // The scanner is invoked either as a file (`node …/scan.mjs`) or as the
      // packaged verb (`npx github:…/design-rails#<pin>" scan`, `design-rails
      // scan`). Requiring the literal `scan.mjs` made posture report its OWN
      // gate as missing the moment a repo switched to the pinned-npx form —
      // found by dogfooding the v0.2.0 switch on the reference monorepo.
      const runsScanner = /scan\.mjs/.test(wf) || /design-rails[^\n]*\bscan\b/.test(wf);
      if (runsScanner && /--fail-on=/.test(wf)) {
        enforced = true;
        enforcedNote = "CI runs the scanner with budgets";
        // @brand keys resolve their scope through brands.json — a file a
        // later PR can quietly narrow. A plain parent floor for the app
        // (apps/x:color=N, its scope a literal string in the reviewed CI
        // file) bounds that move, so brand keys WITHOUT one get flagged.
        if (relApp && wf.includes(`${relApp}@`) && !wf.includes(`${relApp}:`)) {
          enforcedNote +=
            ` — but @brand keys for ${relApp} have no ${relApp}:<detector> parent floor;` +
            " a narrowed brands.json would un-fence them silently";
        }
        break;
      }
    }
  }
  rows.push({
    check: "enforced",
    pass: enforced,
    note: enforcedNote,
  });
  return rows;
}

// The folders a root package keeps its own source in.
const SOURCE_DIRS = new Set(["src", "app", "pages", "components", "styles"]);

/** UI at a workspace root, outside apps/, packages/ and the members: the root
 *  app's own folders, and everything else by the top-level name that holds it. */
function rootLevel(r, members) {
  // A symlinked member's UI is its target's: skip that folder too.
  const real = realpathSync(r);
  const targets = members.map((m) => join(r, relative(real, realpathSync(m))));
  const skip = [join(r, "apps"), join(r, "packages"), ...members, ...targets];
  const dirs = subdirs(r)
    .filter((d) => !skip.includes(d))
    .map((d) => ({
      path: rel(d),
      source: SOURCE_DIRS.has(rel(d)),
      dir: true,
      ui: rel(d) === "styles" ? true : bearsUi(d, { skip }),
    }));
  let files = [];
  try {
    files = readdirSync(r, { withFileTypes: true })
      .filter((e) => e.isFile() && (UI_EXT.has(extname(e.name)) || (e.name === "index.html" && isPackage(r))))
      // A root package's index.html is its own UI, like its source folders.
      .map((e) => ({ path: e.name, source: e.name === "index.html", dir: false, ui: true }));
  } catch {}
  return [...dirs, ...files].filter((f) => f.ui !== false).sort((a, b) => a.path.localeCompare(b.path));
}

const ws = workspace(root);
const results = [];
const noUi = [];
const unknown = [];
const notLookedAt = [];
const rel = (p) => relative(root, p).split(sep).join("/") || ".";
// The enforcing repo root of a single app may be above; walk up to a .git.
let repoRoot = root;
while (!ws && repoRoot !== "/" && !existsSync(join(repoRoot, ".git"))) repoRoot = dirname(repoRoot);
let strays = [];
if (ws) {
  for (const u of ws.units) {
    const ui = bearsUi(u, { unit: true });
    if (ui) results.push({ app: rel(u), rows: checkApp(u, root) });
    else (ui === null ? unknown : noUi).push(rel(u));
  }
  const top = rootLevel(root, [...ws.units, ...ws.others]);
  // With no UI under apps/, a root package with its own UI source is the app.
  const rootIsApp = !results.length && isPackage(root) && top.some((f) => f.source && f.ui);
  if (rootIsApp) results.push({ app: ".", rows: checkApp(root, root) });
  // Otherwise a system at the WORKSPACE root is the blend no app owns.
  else if (existsSync(join(root, "design", "DESIGN.md"))) {
    results.unshift({
      app: ".",
      rows: [{ check: "exists", pass: false, note: "root design/DESIGN.md is a blended system no app owns — delete it, go per-app" }],
    });
  }
  for (const d of ws.others) notLookedAt.push({ path: rel(d), ui: bearsUi(d, { unit: true }) });
  for (const glob of ws.outside) notLookedAt.push({ path: glob, ui: null });
  strays = rootIsApp ? top.filter((f) => !f.source && f.dir) : top;
} else if (
  // A settings-only manifest over one API package is exempt like any API unit.
  hasManifest(root) &&
  bearsUi(root, { unit: true }) === false
) {
  noUi.push(".");
} else {
  results.push({ app: ".", rows: checkApp(root, repoRoot) });
}

const checked = results.map((r) => r.app);
// A stray root file known to be UI is named but does not fail the run; a member
// that may hold UI, or a root folder too big to tell, does.
const blocking = [...notLookedAt.filter((n) => n.ui !== false), ...strays.filter((f) => f.ui === null)].map((n) => n.path);
notLookedAt.push(...strays.map(({ path, ui }) => ({ path, ui })));
const unseen = notLookedAt.filter((n) => n.ui !== false).map((n) => n.path);
const advise = blocking.length ? blocking : strays.filter((f) => f.dir).map((f) => f.path);
const verdict = results.some((r) => r.rows.some((row) => row.pass === false))
  ? "fail"
  : unknown.length
    ? "incomplete"
    : checked.length
      ? "pass"
      : noUi.length && !blocking.length
        ? "nothing-to-check"
        : "nothing-examined";
const failed = verdict !== "pass" && verdict !== "nothing-to-check";

const SUMMARY = {
  fail: "posture: FAIL — fix the ✗ rows above",
  incomplete: `posture: INCOMPLETE — could not tell whether ${unknown.join(", ")} has UI (too many files, or unreadable); run posture on that folder`,
  pass: unseen.length
    ? `posture: PASS for the apps checked only — UI may also sit in ${unseen.join(", ")}, which was not checked`
    : "posture: PASS",
  "nothing-to-check": `posture: nothing needed checking — no UI found in ${noUi.join(", ")}${unseen.length ? `; not checked: ${unseen.join(", ")}` : ""}`,
  "nothing-examined": advise.length
    ? `posture: NOTHING CHECKED — only apps/* units are checked, and UI may sit in ${advise.join(", ")}; run posture on that folder`
    : "posture: NOTHING CHECKED — no apps/<name>/package.json unit to examine; run posture on an app folder",
};

if (asJson) {
  console.log(JSON.stringify({ root, results, failed, verdict, checked, noUi, unknown, notLookedAt }, null, 2));
} else {
  for (const r of results) {
    console.log(`\n${r.app}`);
    for (const row of r.rows) {
      const mark = row.pass === null ? "·" : row.pass ? "✓" : "✗";
      console.log(`  ${mark} ${row.check.padEnd(9)} ${row.note}`);
    }
  }
  console.log("");
  if (checked.length) console.log(`checked: ${checked.join(", ")}`);
  if (noUi.length) console.log(`no UI found: ${noUi.join(", ")}`);
  if (unknown.length) console.log(`could not tell: ${unknown.join(", ")}`);
  if (notLookedAt.length) {
    const why = { true: "has UI files", false: "no UI found", null: "not read" };
    console.log(`not checked: ${notLookedAt.map((n) => `${n.path} (${why[n.ui]})`).join(", ")}`);
  }
  console.log(SUMMARY[verdict]);
}
process.exit(failed ? 1 : 0);
