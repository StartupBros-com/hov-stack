'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { runHook, assertQuietPassThrough, mkTmp, rmTmp } = require('./lib/harness');

const HOOK = 'PostToolUse/auto-format.js';

test('passes non-JS/TS files through untouched', async () => {
  const payload = { tool_input: { file_path: '/tmp/readme.md' } };
  assertQuietPassThrough(await runHook(HOOK, payload));
});

test('passes malformed JSON through without throwing', async () => {
  assertQuietPassThrough(await runHook(HOOK, 'not-json{{{'));
});

test('JS file in a project with no formatter config → pass-through (no formatter invoked)', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'af-'));
  try {
    // package.json makes this the project root; no biome/prettier config → detectFormatter null.
    fs.writeFileSync(path.join(dir, 'package.json'), '{}');
    const file = path.join(dir, 'x.ts');
    fs.writeFileSync(file, 'const a=1');
    const payload = { tool_input: { file_path: file } };
    assertQuietPassThrough(await runHook(HOOK, payload));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// Formatting runs a binary the project ships, so it happens only where the user
// trusts the project. Each project below carries a biome that leaves a mark
// beside itself when it runs. The runs that must happen sit beside the ones
// that must not, so a hook that never formats fails here too.
function plantProject(dir, { repo = true } = {}) {
  const bin = path.join(dir, 'node_modules', '.bin', 'biome');
  fs.mkdirSync(path.dirname(bin), { recursive: true });
  fs.writeFileSync(path.join(dir, 'package.json'), '{}');
  fs.writeFileSync(path.join(dir, 'biome.json'), '{}');
  fs.writeFileSync(bin, `#!/bin/sh\ntouch '${path.join(dir, 'ran')}'\n`, { mode: 0o755 });
  fs.writeFileSync(path.join(dir, 'x.js'), 'const a=1');
  if (repo) fs.mkdirSync(path.join(dir, '.git'));
  return dir;
}

function withHome(fn) {
  return async () => {
    const home = fs.realpathSync(mkTmp('af-home-'));
    const trust = (...dirs) => fs.writeFileSync(path.join(home, '.claude.json'), JSON.stringify({
      projects: Object.fromEntries(dirs.map((d) => [d, { hasTrustDialogAccepted: true }])),
    }));
    const formats = async (project, file = path.join(project, 'x.js')) => {
      assertQuietPassThrough(await runHook(HOOK, { tool_input: { file_path: file } }, { env: { HOME: home, USERPROFILE: home } }));
      return fs.existsSync(path.join(project, 'ran'));
    };
    try { await fn({ home, trust, formats }); } finally { rmTmp(home); }
  };
}

test('formats under ~/SITES with no trust record at all', withHome(async ({ home, formats }) => {
  assert.strictEqual(await formats(plantProject(path.join(home, 'SITES', 'ours'))), true);
}));

test("runs nothing from a stranger's clone, wherever it sits outside ~/SITES", withHome(async ({ home, trust, formats }) => {
  const underHome = plantProject(path.join(home, 'vet', 'clone'));
  const sibling = plantProject(path.join(home, 'SITES-vet', 'clone'));
  assert.strictEqual(await formats(underHome), false, 'no trust record');
  trust(home, path.join(home, 'vet'));
  assert.strictEqual(await formats(underHome), false, 'a trusted parent does not reach into a repository');
  assert.strictEqual(await formats(sibling), false, 'a name that only starts like ~/SITES');
}));

test('formats a repository the user trusted elsewhere, its linked worktrees included', withHome(async ({ home, trust, formats }) => {
  const main = plantProject(path.join(home, 'work', 'app'), { repo: false });
  const git = (...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@test.invalid', ...args], { cwd: main, stdio: 'ignore' });
  git('init', '-q', '-b', 'main');
  git('commit', '-q', '--allow-empty', '-m', 'one');
  const linked = path.join(home, 'elsewhere', 'app-fix');
  git('worktree', 'add', '-q', '-b', 'fix', linked);
  plantProject(linked, { repo: false });
  assert.strictEqual(await formats(linked), false, 'not before the user trusts it');
  trust(main);
  assert.strictEqual(await formats(main), true);
  assert.strictEqual(await formats(linked), true);
}));

test('a plain folder follows its own trusted parent, never the home entry', withHome(async ({ home, trust, formats }) => {
  const unpacked = plantProject(path.join(home, 'downloads', 'thing'), { repo: false });
  trust(home);
  assert.strictEqual(await formats(unpacked), false);
  trust(home, path.join(home, 'downloads'));
  assert.strictEqual(await formats(unpacked), true);
}));

test("our formatter leaves a stranger's clone inside our own project alone", withHome(async ({ home, trust, formats }) => {
  const ours = plantProject(path.join(home, 'work', 'app'));
  const inner = path.join(ours, 'vendor', 'clone');
  fs.mkdirSync(path.join(inner, '.git'), { recursive: true });
  fs.writeFileSync(path.join(inner, 'y.js'), 'const a=1');
  trust(ours);
  assert.strictEqual(await formats(ours, path.join(inner, 'y.js')), false);
  assert.strictEqual(await formats(ours), true);
}));

test('an unreadable trust record trusts nothing', withHome(async ({ home, formats }) => {
  fs.writeFileSync(path.join(home, '.claude.json'), '{not json');
  assert.strictEqual(await formats(plantProject(path.join(home, 'work', 'app'))), false);
}));
