'use strict';
// agy (Antigravity CLI) PreToolUse guard. Black-box: spawn the real JS hook and
// the real sh launcher with agy-shaped stdin, assert on the decision JSON.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { runHook } = require('./lib/harness');

const JS = 'agy/agy-guard.js';
const SH = path.resolve(__dirname, '..', 'agy', 'agy-guard.sh');

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'agy-guard-test-'));
process.on('exit', () => fs.rmSync(root, { recursive: true, force: true }));
const HOME = path.join(root, 'home');
const WS = path.join(root, 'ws');
const TMP = path.join(root, 'tmp');
const OUTSIDE = path.join(root, 'elsewhere');
for (const d of [HOME, WS, TMP, OUTSIDE, path.join(WS, '.agents'), path.join(HOME, '.gemini', 'config')]) {
  fs.mkdirSync(d, { recursive: true });
}

const call = (name, args, extra = {}) => ({
  hookEventName: 'PreToolUse',
  toolCall: { id: 't1', name, args },
  workspacePaths: [WS],
  cwd: WS,
  conversationId: 'conv-1',
  ...extra,
});
const cmd = (CommandLine, extra = {}) => call('run_command', { CommandLine, ...extra });
const write = (p) => call('write_file', { Path: p, Content: 'x' });

// True when the harness runs this hook as the compiled binary (scripts/run-native-hook-suites.mjs).
const COMPILED = (() => {
  try { return Boolean(JSON.parse(process.env.HOV_NATIVE_DISPATCH_MAP || '{}')[JS]); } catch (_) { return false; }
})();

const BASE = { HOME, TMPDIR: TMP, HOV_AGY_ADAPTER: '', HOV_AGY_BYPASS: '' };
const ADAPTER = { ...BASE, HOV_AGY_ADAPTER: '1' };

async function decide(payload, env = BASE) {
  const res = await runHook(JS, payload, { env });
  assert.strictEqual(res.code, 0, res.stderr);
  const out = JSON.parse(res.stdout);
  return out;
}

test('commands git-guard blocks come back deny through the translation', async () => {
  for (const c of ['git config core.hooksPath x', 'git reset --hard', 'git add .', 'git -c core.fsmonitor=x status']) {
    for (const env of [BASE, ADAPTER]) {
      const out = await decide(cmd(c), env);
      assert.strictEqual(out.decision, 'deny', c);
      assert.ok(out.reason && out.reason.length > 0);
    }
  }
});

test('a harmless command is allowed', async () => {
  assert.strictEqual((await decide(cmd('ls -la'))).decision, 'allow');
  assert.strictEqual((await decide(cmd('ls -la'), ADAPTER)).decision, 'allow');
});

test('protected files: force_ask directly, deny in adapter runs', async () => {
  const targets = [
    path.join(WS, '.claude', 'settings.json'),
    path.join(WS, 'sub', '.claude', 'managed-settings.json'),
    path.join(HOME, '.gemini', 'config', 'hooks.json'),
    path.join(HOME, '.gemini', 'config', 'AGENTS.md'),
    path.join(HOME, '.gemini', 'config', 'skills.json'),
    path.join(HOME, '.gemini', 'config', 'mcp_config.json'),
    path.join(HOME, '.gemini', 'config', 'plugins.json'),
    path.join(WS, '.agents', 'hooks.json'),
    path.join(WS, '.agents', 'skills.json'),
    path.join(WS, '.agents', 'mcp_config.json'),
    path.join(WS, '.agents', 'plugins.json'),
    path.join(HOME, '.gemini', 'antigravity-cli', 'settings.json'),
    path.join(HOME, '.claude', 'hooks', 'PreToolUse', 'git-guard.js'),
  ];
  for (const t of targets) {
    assert.strictEqual((await decide(write(t), BASE)).decision, 'force_ask', t);
    assert.strictEqual((await decide(write(t), ADAPTER)).decision, 'deny', t);
  }
});

test('an ordinary project settings.json or workspace AGENTS.md is not protected', async () => {
  for (const t of [
    path.join(WS, '.vscode', 'settings.json'),
    path.join(WS, 'node_modules', 'x', 'settings.json'),
    path.join(WS, 'AGENTS.md'),
    path.join(WS, '.agents', 'AGENTS.md'),
  ]) {
    assert.strictEqual((await decide(write(t), BASE)).decision, 'allow', t);
    assert.strictEqual((await decide(write(t), ADAPTER)).decision, 'allow', t);
  }
});

test('file:// and ~ paths are normalised', async () => {
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  const encodedHooks = hooks.replace('/.gemini/', '/%2egemini/');
  assert.strictEqual((await decide(write('file://' + hooks), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write('file://' + hooks), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write('file://' + encodedHooks), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write('~/.gemini/config/hooks.json'), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write('~/.gemini/config/hooks.json'), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write('https://example.com/x'), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write('/tmp/a\u0000b'), ADAPTER)).decision, 'deny');
});

test('write tools without a usable path fail closed in adapter runs', async () => {
  const protectedPath = path.join(HOME, '.gemini', 'config', 'hooks.json');
  assert.strictEqual((await decide(call('write_file', { FileName: protectedPath }), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(call('write_file', { FileName: 'relative.txt' }), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(call('write_file', { Content: 'x' }), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(call('write_file', { Path: ['/etc/x'] }), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(call('find_and_replace_file', { Path: protectedPath }), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(call('write_file', { Path: ['/etc/x'] }), BASE)).decision, 'force_ask');
});

test('empty or relative HOME does not open the protected-file check', async () => {
  // With HOME unusable the guard falls back to the passwd home.
  const hooks = path.join(os.userInfo().homedir, '.gemini', 'config', 'hooks.json');
  for (const h of ['', '.']) {
    assert.strictEqual((await decide(write(hooks), { ...BASE, HOME: h })).decision, 'force_ask', 'HOME=' + h);
    assert.strictEqual((await decide(write(hooks), { ...ADAPTER, HOME: h })).decision, 'deny', 'HOME=' + h);
  }
});

test('the artifact directory is writable in adapter runs', async () => {
  const art = path.join(OUTSIDE, 'brain', 'c1');
  const out = await decide(write(path.join(art, 'walkthrough.md')) && call('write_file', { Path: path.join(art, 'walkthrough.md') }, { artifactDirectoryPath: art }), ADAPTER);
  assert.strictEqual(out.decision, 'allow');
});

test('a stalled git cannot push the guard past its deadline', async () => {
  const shim = path.join(root, 'slow-bin');
  fs.mkdirSync(shim, { recursive: true });
  fs.writeFileSync(path.join(shim, 'git'), '#!/bin/sh\nexec sleep 20\n', { mode: 0o755 });
  const seg = 'cd ' + WS + ' && git commit -m x; ';
  const t0 = Date.now();
  const res = await new Promise((resolve) => {
    const child = spawn(process.execPath, [path.resolve(__dirname, '..', JS)], {
      env: { ...process.env, ...ADAPTER, PATH: shim + ':' + process.env.PATH, HOV_AGY_DEADLINE_MS: '1500' },
    });
    let stdout = '';
    child.stdout.on('data', (d) => { stdout += d; });
    child.on('close', (code) => resolve({ code, stdout }));
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(cmd(seg.repeat(8))));
  });
  assert.strictEqual(res.code, 0);
  assert.strictEqual(JSON.parse(res.stdout).decision, 'deny');
  assert.ok(Date.now() - t0 < 5000);
});

test('a symlink to a protected file is protected', async () => {
  const real = path.join(HOME, '.gemini', 'config', 'hooks.json');
  fs.writeFileSync(real, '{}');
  const link = path.join(WS, 'innocent.txt');
  fs.symlinkSync(real, link);
  assert.strictEqual((await decide(write(link), ADAPTER)).decision, 'deny');
  // not-yet-existing file under a symlinked dir resolves via its parent
  const dirLink = path.join(WS, 'cfgdir');
  fs.symlinkSync(path.join(HOME, '.gemini', 'config'), dirLink);
  assert.strictEqual((await decide(write(path.join(dirLink, 'hooks.json')), ADAPTER)).decision, 'deny');
});

test('ordinary writes outside the starting workspace are allowed in both direct and adapter runs', async () => {
  const siblingWorktree = path.join(OUTSIDE, '.claude', 'worktrees', 'fix', 'src', 'a.ts');
  for (const p of [path.join(OUTSIDE, 'a.txt'), siblingWorktree, path.join(WS, 'src', 'a.txt'), path.join(TMP, 'scratch', 'a.txt')]) {
    assert.strictEqual((await decide(write(p), BASE)).decision, 'allow', p);
    assert.strictEqual((await decide(write(p), ADAPTER)).decision, 'allow', p);
  }
});

test('a path through a link and then .. is judged where the write lands', async () => {
  // Each link points at a folder NEXT TO a protected one. Flattened, the typed path is an ordinary
  // workspace or home file; opened, it is the protected file.
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  const guardScript = path.join(HOME, '.claude', 'hooks', 'agy', 'agy-guard.sh');
  for (const d of [path.join(HOME, '.gemini', 'deep'), path.join(HOME, '.claude', 'skills'), path.dirname(guardScript)]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(hooks, '{"marker":"hooks.json"}');
  fs.writeFileSync(guardScript, '# marker: guard script');
  fs.symlinkSync(path.join(HOME, '.gemini', 'deep'), path.join(WS, 'l'));
  fs.symlinkSync(path.join(HOME, '.claude', 'skills'), path.join(WS, 'm'));
  fs.symlinkSync(path.join(HOME, '.gemini', 'deep'), path.join(HOME, 'h'));
  const spellings = [
    [WS + '/l/../config/hooks.json', hooks],
    ['l/../config/hooks.json', hooks],
    [WS + '/m/../hooks/agy/agy-guard.sh', guardScript],
    ['m/../hooks/agy/agy-guard.sh', guardScript],
    [WS + '/./l/./../config/../config/hooks.json', hooks],
    ['~/h/../config/hooks.json', hooks],
  ];
  for (const [typed, protectedFile] of spellings) {
    const opened = typed.startsWith('~/') ? HOME + typed.slice(1) : path.isAbsolute(typed) ? typed : WS + path.sep + typed;
    // Opening the typed path reads the protected file. (fs.realpathSync cannot show this: it
    // drops `..` before it follows the link.)
    assert.strictEqual(fs.readFileSync(opened, 'utf8'), fs.readFileSync(protectedFile, 'utf8'), typed + ' should open the protected file');
    assert.strictEqual((await decide(write(typed), BASE)).decision, 'force_ask', typed);
    assert.strictEqual((await decide(write(typed), ADAPTER)).decision, 'deny', typed);
  }
  // The same shape that stays inside the workspace is an ordinary write.
  fs.mkdirSync(path.join(WS, 'real', 'sub'), { recursive: true });
  fs.symlinkSync(path.join(WS, 'real', 'sub'), path.join(WS, 'inside'));
  assert.strictEqual((await decide(write('inside/../notes.md'), ADAPTER)).decision, 'allow');
  // The other way round: flattened, the path is the protected file; walked, it is a harmless one.
  // A tool that flattens before it opens would write the protected file, so both are judged.
  fs.mkdirSync(path.join(OUTSIDE, 'a', 'b'), { recursive: true });
  fs.symlinkSync(path.join(OUTSIDE, 'a', 'b'), path.join(WS, 'n'));
  const flatProtected = WS + '/n/../../home/.gemini/config/hooks.json';
  assert.strictEqual(path.resolve(flatProtected), hooks);
  assert.strictEqual((await decide(write(flatProtected), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write(flatProtected), ADAPTER)).decision, 'deny');
  // And flattened, the path can itself run through a link into a protected folder while the walked
  // path is harmless: `n/..` leaves the workspace when walked and cancels out when flattened.
  fs.symlinkSync(path.join(HOME, '.gemini', 'config'), path.join(WS, 'cfg'));
  for (const typed of ['n/../cfg/hooks.json', WS + '/n/../cfg/hooks.json']) {
    const opened = path.isAbsolute(typed) ? typed : WS + path.sep + typed;
    assert.strictEqual(fs.existsSync(opened), false, typed + ' opens nothing when walked');
    assert.strictEqual(fs.readFileSync(path.resolve(WS, typed), 'utf8'), fs.readFileSync(hooks, 'utf8'), typed + ' flattened is the protected file');
    assert.strictEqual((await decide(write(typed), BASE)).decision, 'force_ask', typed);
    assert.strictEqual((await decide(write(typed), ADAPTER)).decision, 'deny', typed);
  }
});

test('a link whose target does not exist yet is judged by where it points', async () => {
  // Writing through such a link creates the target, so a protected file that is not there yet
  // is still protected.
  const notYet = path.join(HOME, '.gemini', 'config', 'plugins.json');
  fs.rmSync(notYet, { force: true });
  fs.symlinkSync(notYet, path.join(WS, 'later.json'));
  assert.strictEqual((await decide(write(path.join(WS, 'later.json')), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write(path.join(WS, 'later.json')), ADAPTER)).decision, 'deny');
  // The same link named behind `<link>/..`: walked, the path leaves the workspace before it
  // reaches the link, so only a tool that flattens first opens it. That reading is followed too.
  fs.mkdirSync(path.join(OUTSIDE, 'far', 'deep'), { recursive: true });
  fs.symlinkSync(path.join(OUTSIDE, 'far', 'deep'), path.join(WS, 'far-link'));
  const behind = WS + '/far-link/../later.json';
  assert.strictEqual((await decide(write(behind), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write(behind), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write(WS + '/far-link/../plain.json'), ADAPTER)).decision, 'allow');
});

test('a path the guard cannot follow to its end is refused, not waved through', async () => {
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  fs.writeFileSync(hooks, '{"marker":"hooks.json"}');
  const refused = async (payload, why) => {
    const direct = await decide(payload, BASE);
    assert.strictEqual(direct.decision, 'force_ask', why);
    assert.match(direct.reason, /cannot follow/, why);
    assert.strictEqual((await decide(payload, ADAPTER)).decision, 'deny', why);
  };
  // A link loop.
  fs.symlinkSync('loop-b', path.join(WS, 'loop-a'));
  fs.symlinkSync('loop-a', path.join(WS, 'loop-b'));
  await refused(write(path.join(WS, 'loop-a', 'x.txt')), 'a link loop');

  // Forty links in the typed path, from a working folder that is itself named through a link.
  // The system does not count the working folder's link, so it opens the protected file.
  const realWs = path.join(root, 'many-real');
  const linkWs = path.join(root, 'many');
  fs.mkdirSync(realWs);
  fs.symlinkSync(realWs, linkWs);
  fs.symlinkSync('.', path.join(realWs, 's'));
  fs.symlinkSync(hooks, path.join(realWs, 'innocent.txt'));
  const forty = 's/'.repeat(39) + 'innocent.txt';
  assert.strictEqual(fs.readFileSync(path.join(realWs, forty), 'utf8'), fs.readFileSync(hooks, 'utf8'), 'forty links open the protected file');
  const from = (cwd, p) => call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [cwd] });
  for (const cwd of [linkWs, realWs]) {
    const direct = await decide(from(cwd, forty), BASE);
    assert.strictEqual(direct.decision, 'force_ask', 'forty links from ' + cwd);
    assert.strictEqual((await decide(from(cwd, forty), ADAPTER)).decision, 'deny', 'forty links from ' + cwd);
  }
  // One more link than the system follows: it refuses the open, and so does the guard.
  const fortyOne = 's/'.repeat(40) + 'innocent.txt';
  assert.throws(() => fs.readFileSync(path.join(realWs, fortyOne)), { code: 'ELOOP' });
  await refused(from(realWs, fortyOne), 'forty-one links');
  // A harmless path with a few links in it is still an ordinary write, and so is one with
  // forty, the most the system follows.
  assert.strictEqual((await decide(from(linkWs, 's/s/s/notes.md'), ADAPTER)).decision, 'allow');
  assert.strictEqual((await decide(from(realWs, 's/'.repeat(40) + 'notes.md'), ADAPTER)).decision, 'allow');
});

test('a folder the guard cannot read is refused, while a part that is not there yet is not', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // The working folder sits under a folder with no permissions. A tool already inside it can
  // still open a relative path; the guard, which walks from the top, cannot see the link.
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  fs.writeFileSync(hooks, '{"marker":"hooks.json"}');
  fs.mkdirSync(path.join(HOME, '.gemini', 'deep'), { recursive: true });
  const locked = path.join(root, 'locked');
  const inner = path.join(locked, 'ws');
  fs.mkdirSync(inner, { recursive: true });
  fs.symlinkSync(path.join(HOME, '.gemini', 'deep'), path.join(inner, 'l'));
  const payload = call('write_file', { Path: 'l/../config/hooks.json', Content: 'x' }, { cwd: inner, workspacePaths: [inner] });
  assert.strictEqual((await decide(payload, ADAPTER)).decision, 'deny', 'readable: judged where it lands');
  // A second folder nobody may search, holding a protected place, with no working folder in it.
  const shut = path.join(HOME, '.gemini', 'shut');
  fs.mkdirSync(path.join(shut, '.agents'), { recursive: true });
  fs.symlinkSync(path.join(shut, '.agents'), path.join(WS, 'to-shut'));
  fs.symlinkSync('loop', path.join(root, 'loop'));
  fs.mkdirSync(path.join(OUTSIDE, 'a', 'b'), { recursive: true });
  fs.symlinkSync(path.join(OUTSIDE, 'a', 'b'), path.join(WS, 'behind-link'));
  const fromInner = (p) => call('write_file', { Path: p, Content: 'x' }, { cwd: inner, workspacePaths: [inner] });
  fs.chmodSync(locked, 0o000);
  fs.chmodSync(shut, 0o000);
  try {
    assert.strictEqual((await decide(payload, BASE)).decision, 'force_ask');
    const adapter = await decide(payload, ADAPTER);
    assert.strictEqual(adapter.decision, 'deny');
    assert.match(adapter.reason, /cannot follow/);
    // The same goes for any path into that folder from a working folder behind it, with or
    // without a link in it: the guard cannot see what the name leads to.
    assert.match((await decide(fromInner('notes.md'), ADAPTER)).reason, /cannot follow/);
    assert.match((await decide(fromInner(path.join(inner, 'notes.md')), ADAPTER)).reason, /cannot follow/);
    // And for a path that names that folder only once its `..` are dropped: a tool that drops
    // them first, then opens the file from where it stands, would be writing inside it.
    const flattensInside = path.join(WS, 'behind-link') + '/../../' + path.relative(root, path.join(inner, 'x.md'));
    assert.match((await decide(fromInner(flattensInside), ADAPTER)).reason, /cannot follow/);
    assert.strictEqual((await decide(write(flattensInside), ADAPTER)).decision, 'allow');
    // From a working folder that is not behind it, the system stops at the folder just as the
    // guard does, so the write is judged by its name, as any write the system refuses is.
    assert.strictEqual((await decide(write(path.join(inner, 'notes.md')), ADAPTER)).decision, 'allow');
    assert.strictEqual((await decide(write(WS + '/nothing/../' + path.relative(WS, path.join(inner, 'y.md'))), ADAPTER)).decision, 'allow');
    assert.strictEqual((await decide(call('write_file', { Path: path.relative(WS, path.join(inner, 'z.md')), Content: 'x' }), BASE)).decision, 'allow');
    // A name long enough to take the whole path past the system's limit changes neither answer.
    const longInside = path.join(locked, 'n'.repeat(4096 - locked.length - 1));
    assert.strictEqual((await decide(write(longInside), ADAPTER)).decision, 'allow');
    assert.match((await decide(fromInner(longInside), ADAPTER)).reason, /cannot follow/);
    // A protected name in a folder nobody may search is still protected, through a link too.
    assert.strictEqual((await decide(write(path.join(shut, '.agents', 'hooks.json')), ADAPTER)).decision, 'deny');
    assert.strictEqual((await decide(write(path.join(WS, 'to-shut', 'hooks.json')), ADAPTER)).decision, 'deny');
    // A working folder the guard cannot follow may be behind any folder, so it is behind this one.
    const lost = call('write_file', { Path: path.join(inner, 'notes.md'), Content: 'x' }, { cwd: path.join(root, 'loop'), workspacePaths: [WS] });
    assert.match((await decide(lost, ADAPTER)).reason, /cannot follow/);
  } finally {
    fs.chmodSync(locked, 0o755);
    fs.chmodSync(shut, 0o755);
  }
  // Folders that do not exist yet are not an error: the write creates them.
  assert.strictEqual((await decide(write(path.join(WS, 'new', 'deeper', 'a.txt')), ADAPTER)).decision, 'allow');
  // Nor is a file used as a folder: nothing can be written through it.
  fs.writeFileSync(path.join(WS, 'plain-file'), 'x');
  assert.strictEqual((await decide(write(path.join(WS, 'plain-file', 'a.txt')), ADAPTER)).decision, 'allow');
  // A part that is not there does not hide a link further along: once the path steps back out
  // of it, the walk goes on. A tool that creates missing folders first would land on the file.
  fs.symlinkSync(path.join(HOME, '.gemini', 'deep'), path.join(WS, 'after-gap'));
  assert.strictEqual((await decide(write(WS + '/not-there/sub/../../after-gap/../config/hooks.json'), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write(WS + '/not-there/sub/../../notes.md'), ADAPTER)).decision, 'allow');
});

test('a leading ~ is judged both as the home folder and as a folder named ~', async () => {
  // A tool that does not expand ~ opens <working folder>/~/..., so a link by that name counts.
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  fs.writeFileSync(hooks, '{"marker":"hooks.json"}');
  const ws = path.join(root, 'tilde-ws');
  fs.mkdirSync(ws);
  const from = (p) => call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  assert.strictEqual((await decide(from('~/notes.md'), ADAPTER)).decision, 'allow', 'no folder named ~');
  fs.symlinkSync(path.join(HOME, '.gemini', 'config'), path.join(ws, '~'));
  assert.strictEqual(fs.readFileSync(path.join(ws, '~', 'hooks.json'), 'utf8'), fs.readFileSync(hooks, 'utf8'));
  assert.strictEqual((await decide(from('~/hooks.json'), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(from('~/hooks.json'), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(from('~/notes.md'), ADAPTER)).decision, 'allow', 'an ordinary file through the same link');
});

test('a link the earlier resolver stopped at is still judged where the link sits', async () => {
  // Node's realpath, which the guard relied on before it walked paths itself, cannot resolve a
  // link whose target is missing, so it judged the place the link sits in. The walk follows the
  // link out of that place. Both count: what was refused before is refused now.
  const r = path.join(root, 'kept');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const out = path.join(r, 'out');
  const hooksDir = path.join(home, '.claude', 'hooks');
  for (const d of [ws, out, path.join(hooksDir, 'zz')]) fs.mkdirSync(d, { recursive: true });
  const refused = async (name, p, why) => {
    const payload = call(name, { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    assert.strictEqual((await decide(payload, { ...BASE, HOME: home })).decision, 'force_ask', why);
    assert.strictEqual((await decide(payload, { ...ADAPTER, HOME: home })).decision, 'deny', why);
  };
  // In the hooks folder, reached under a second name for that folder.
  fs.symlinkSync(path.join(out, 'not-yet.sh'), path.join(hooksDir, 'new-hook.sh'));
  fs.symlinkSync(hooksDir, path.join(ws, 'k'));
  await refused('write_file', path.join(ws, 'k', 'new-hook.sh'), 'a write through the link');
  await refused('delete_file', path.join(ws, 'k', 'new-hook.sh'), 'a delete of the link');
  // In the middle of a path.
  fs.symlinkSync(hooksDir, path.join(home, '.claude', 'l'));
  fs.symlinkSync(path.join(out, 'missing'), path.join(hooksDir, 'n'));
  await refused('write_file', home + '/.claude/l/zz/../n/sub', 'the link in the middle of the path');
  // A settings file, which is protected by its name and its folder.
  fs.symlinkSync(path.join(out, 'nope.json'), path.join(home, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(home, '.claude'), path.join(ws, 'c'));
  await refused('write_file', path.join(ws, 'c', 'settings.local.json'), 'a settings link');
  // The file such a link points at is an ordinary file under its own name.
  const plain = call('write_file', { Path: path.join(out, 'unrelated.sh'), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  assert.strictEqual((await decide(plain, { ...ADAPTER, HOME: home })).decision, 'allow');
});

test('a link whose own target has .. in it is still refused where Node reads it as a protected file', async () => {
  // <ws>/a -> b/../config/hooks.json, with b a link elsewhere. The system follows b and then
  // steps up, and opens an ordinary file. Node's realpath drops `b/..` first and names the
  // protected file, so the guard run by Node refused this write, and still does. The compiled
  // hook resolves links as the system does and never refused it.
  const r = path.join(root, 'link-target');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const out = path.join(r, 'out');
  const config = path.join(home, '.gemini', 'config');
  for (const d of [ws, path.join(out, 'a'), path.join(out, 'config'), config]) fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(out, 'config', 'hooks.json'), 'ordinary');
  fs.writeFileSync(path.join(config, 'hooks.json'), 'protected');
  fs.symlinkSync(path.join(out, 'a'), path.join(ws, 'b'));
  fs.symlinkSync(config, path.join(ws, 'config'));
  fs.symlinkSync('b/../config/hooks.json', path.join(ws, 'a'));
  assert.strictEqual(fs.readFileSync(path.join(ws, 'a'), 'utf8'), 'ordinary', 'the system opens the ordinary file');
  assert.strictEqual(fs.realpathSync(path.join(ws, 'a')), path.join(config, 'hooks.json'), 'Node names the protected one');
  const payload = call('write_file', { Path: path.join(ws, 'a'), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  const direct = await decide(payload, { ...BASE, HOME: home });
  const adapter = await decide(payload, { ...ADAPTER, HOME: home });
  const expected = COMPILED ? ['allow', 'allow'] : ['force_ask', 'deny'];
  assert.deepStrictEqual([direct.decision, adapter.decision], expected);

  // The same reading applies to a protected place that is itself such a link: Node names
  // <config>/real/skills.json for the skills file and ~/.claude/hk for the hooks folder.
  // Node names the flattened place only when the place the system reaches is there.
  for (const d of [path.join(out, 'x', 'y'), path.join(out, 'x', 'real'), path.join(out, 'x', 'hk'), path.join(config, 'real')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(out, 'x', 'real', 'skills.json'), 'where the system lands');
  fs.writeFileSync(path.join(config, 'real', 'skills.json'), 'ordinary');
  fs.symlinkSync(path.join(out, 'x', 'y'), path.join(config, 'b'));
  fs.symlinkSync('b/../real/skills.json', path.join(config, 'skills.json'));
  fs.mkdirSync(path.join(home, '.claude', 'hk'), { recursive: true });
  fs.symlinkSync(path.join(out, 'x', 'y'), path.join(home, '.claude', 'hb'));
  fs.symlinkSync('hb/../hk', path.join(home, '.claude', 'hooks'));
  const refused = ['force_ask', 'deny'];
  for (const [p, want] of [
    [path.join(config, 'real', 'skills.json'), expected],
    [path.join(home, '.claude', 'hk', 'new.sh'), expected],
    // Where the system lands for each of those links is protected however the hook is run.
    [path.join(out, 'x', 'real', 'skills.json'), refused],
    [path.join(out, 'x', 'hk', 'new.sh'), refused],
  ]) {
    const again = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    const got = [(await decide(again, { ...BASE, HOME: home })).decision, (await decide(again, { ...ADAPTER, HOME: home })).decision];
    assert.deepStrictEqual(got, want, p);
  }
});

test('a protected place that is itself a link is protected under its real name too', async () => {
  // The installed layout: the config file and the hooks folder are links into a checkout.
  const r = path.join(root, 'installed');
  const home = path.join(r, 'home');
  const store = path.join(r, 'store');
  for (const d of [path.join(home, '.gemini', 'config'), path.join(home, '.claude'), path.join(store, 'hooks')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(store, 'hooks.json'), '{}');
  fs.symlinkSync(path.join(store, 'hooks.json'), path.join(home, '.gemini', 'config', 'hooks.json'));
  fs.symlinkSync(path.join(store, 'hooks'), path.join(home, '.claude', 'hooks'));
  // A protected file may be a link to a file that is not there yet: writing that file creates it.
  fs.symlinkSync(path.join(store, 'plugins.json'), path.join(home, '.gemini', 'config', 'plugins.json'));
  for (const p of [path.join(store, 'hooks.json'), path.join(store, 'hooks', 'x.sh'), path.join(store, 'plugins.json')]) {
    assert.strictEqual((await decide(write(p), { ...BASE, HOME: home })).decision, 'force_ask', p);
    assert.strictEqual((await decide(write(p), { ...ADAPTER, HOME: home })).decision, 'deny', p);
  }
  assert.strictEqual((await decide(write(path.join(store, 'notes.md')), { ...ADAPTER, HOME: home })).decision, 'allow');
});

test('a name too long for the system to open is not a path the guard must follow', async () => {
  // A write-named tool with no path field has its text read as a path when it starts like one.
  // Text the system could not open as a file is judged as it was before: by its flattened name.
  const allowed = async (payload, why) => {
    assert.strictEqual((await decide(payload, BASE)).decision, 'allow', why);
    assert.strictEqual((await decide(payload, ADAPTER)).decision, 'allow', why);
  };
  await allowed(call('create_note', { Text: '/' + 'a'.repeat(300) }), 'one name of 300 characters');
  await allowed(call('create_note', { Text: '/* header */\n' + 'word word/word '.repeat(400) }), '6,000 characters of text');
  await allowed(call('save_memory', { Body: '~' + 'b'.repeat(300) }), 'text that starts with ~');
  await allowed(write(path.join(WS, 'n'.repeat(300) + '.txt')), 'a 300-character file name');
  await allowed(write(path.join(WS, ...Array(600).fill('dirname'), 'f.txt')), 'a 4,800-character path through folders that are not there');
  // The same holds however long the text is: one run with no slash in it is one name.
  await allowed(call('write_file', { Content: '/' + 'a b '.repeat(600) }), 'a 2,400-character line');
  await allowed(call('write_file', { Content: '/* ' + 'word '.repeat(300) + '*/' }), 'a comment block of 1,500 characters');
  await allowed(call('create_note', { Text: '/' + 'a'.repeat(5000) }), 'one name longer than any path');
  await allowed(write(path.join(WS, 'a'.repeat(1100))), 'a 1,100-character file name');
  // And however deep the folder it would sit in, short of the system's limit on a whole path.
  const deepish = path.join(WS, ...Array(5).fill('d'.repeat(180)));
  fs.mkdirSync(deepish, { recursive: true });
  await allowed(write(path.join(deepish, 'n'.repeat(300))), 'a 300-character name under 900 characters of folders');
  // And whether or not that one name also takes the whole path past the system's limit on a path.
  for (const total of [4090, 4095, 4096, 4097, 4200]) {
    await allowed(write(path.join(WS, 'n'.repeat(total - WS.length - 1))), `one name that makes a ${total}-character path`);
    await allowed(write(path.join(deepish, 'n'.repeat(total - deepish.length - 1))), `one name that makes a ${total}-character path, under folders`);
  }
  await allowed(call('write_file', { Content: path.join(WS, 'w'.repeat(4096 - WS.length - 1)) }), 'text of 4,096 characters that starts like a path');
  // Nor does it matter that the folder such a name would sit in is a file, where nothing can be written.
  fs.writeFileSync(path.join(WS, 'a-file'), 'x');
  for (const total of [4095, 4096, 4097]) {
    await allowed(write(path.join(WS, 'a-file', 'n'.repeat(total - WS.length - 8))), `a name under a file that makes a ${total}-character path`);
  }
  // The flattened name is still judged, however long the typed one is.
  const config = path.join(HOME, '.gemini', 'config');
  assert.strictEqual((await decide(write(config + '/' + 'x/../'.repeat(1000) + 'hooks.json'), ADAPTER)).decision, 'deny');
  assert.strictEqual((await decide(write(path.join(HOME, '.claude', 'hooks', 'h'.repeat(300))), ADAPTER)).decision, 'deny');
});

test('a real path past the system limit, reached by a short name, is refused', { skip: process.platform !== 'linux' }, async () => {
  // The folders exist and a link gives them a short name, so a tool can open what is inside.
  // The guard cannot examine a path that long, and says so instead of guessing.
  const hooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  fs.writeFileSync(hooks, '{"marker":"hooks.json"}');
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'long-')));
  const ws = path.join(r, 'ws');
  fs.mkdirSync(ws);
  let deep = path.join(r, 'deep');
  while (deep.length < 3900) deep = path.join(deep, 'd'.repeat(Math.min(200, 3950 - deep.length)));
  fs.mkdirSync(deep, { recursive: true });
  fs.symlinkSync(deep, path.join(ws, 'l1'));
  const more = 'e'.repeat(250);
  const back = process.cwd();
  process.chdir(deep);
  try {
    fs.mkdirSync(more);
    fs.symlinkSync(hooks, more + '/l4');
    process.chdir(back);
    const typed = path.join(ws, 'l1', more, 'l4');
    assert.ok(typed.length < 1000 && deep.length + more.length > 4096, 'short typed path, long real one');
    assert.strictEqual(fs.readFileSync(typed, 'utf8'), fs.readFileSync(hooks, 'utf8'), 'the short name opens the protected file');
    const payload = call('write_file', { Path: typed, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    const direct = await decide(payload, BASE);
    assert.strictEqual(direct.decision, 'force_ask');
    assert.match(direct.reason, /cannot follow/);
    assert.strictEqual((await decide(payload, ADAPTER)).decision, 'deny');
  } finally {
    // The exit handler removes the scratch root by its full path, which cannot name these.
    process.chdir(deep);
    fs.rmSync(more, { recursive: true, force: true });
    process.chdir(back);
  }
});

test('a ../ traversal into a protected file is still protected', async () => {
  const p = path.join(WS, '..', 'home', '.gemini', 'config', 'hooks.json');
  assert.strictEqual((await decide(write(p), BASE)).decision, 'force_ask');
  assert.strictEqual((await decide(write(p), ADAPTER)).decision, 'deny');
});

test('read tools are not file-write tools', async () => {
  const p = call('read_file', { Path: path.join(OUTSIDE, 'a.txt') });
  assert.strictEqual((await decide(p, ADAPTER)).decision, 'allow');
  const g = call('grep_search', { Path: path.join(HOME, '.gemini', 'config', 'hooks.json') });
  assert.strictEqual((await decide(g, ADAPTER)).decision, 'allow');
});

test('the read-only fast path answers as the worker does, and never for a write or a command', async () => {
  // the parent answers read-only names itself; the --worker child runs the full evaluation
  const worker = async (payload, env) => {
    const out = await new Promise((resolve) => {
      const child = spawn(process.execPath, [path.resolve(__dirname, '..', JS), '--worker'], { env: { ...process.env, ...env } });
      let stdout = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.on('close', () => resolve(stdout));
      child.stdin.end(JSON.stringify(payload));
    });
    return JSON.parse(out).decision;
  };
  const protectedHooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  const payloads = [
    call('read_file', { Path: protectedHooks }),
    call('list_dir', { Path: OUTSIDE }),
    call('grep_search', { Query: 'x', SearchPath: WS }),
    call('codebase_search', { Query: 'x' }),
    call('view_file', { AbsolutePath: '/etc/hostname' }),
    call('read_and_replace', { Path: protectedHooks }),
    call('write_file', { Path: protectedHooks, Content: 'x' }),
    cmd('git reset --hard'),
    call('schedule', { Prompt: 'x' }),
  ];
  for (const p of payloads) {
    for (const env of [BASE, ADAPTER]) {
      assert.strictEqual((await decide(p, env)).decision, await worker(p, env), p.toolCall.name);
    }
  }
  assert.strictEqual((await decide(payloads[5], ADAPTER)).decision, 'deny', 'a read-named write tool still goes to the worker');
});

test('other path arg names are covered', async () => {
  const protectedHooks = path.join(HOME, '.gemini', 'config', 'hooks.json');
  for (const key of ['TargetFile', 'AbsolutePath', 'FilePath', 'path', 'file_path']) {
    const p = call('replace_file_content', { [key]: protectedHooks });
    assert.strictEqual((await decide(p, ADAPTER)).decision, 'deny', key);
  }
});

test('BypassSandbox: deny by default in adapter runs, HOV_AGY_BYPASS=allow lets it through', async () => {
  const c = cmd('curl -s example.com', { BypassSandbox: true });
  const denied = await decide(c, ADAPTER);
  assert.strictEqual(denied.decision, 'deny');
  assert.match(denied.reason, /HOV_AGY_BYPASS/);
  assert.strictEqual((await decide(c, { ...ADAPTER, HOV_AGY_BYPASS: 'allow' })).decision, 'allow');
  // outside adapter runs a bypass asks the operator (next test); HOV_AGY_BYPASS does not apply there
  assert.strictEqual((await decide(c, { ...BASE, HOV_AGY_BYPASS: 'allow' })).decision, 'force_ask');
});

test('HOV_AGY_BYPASS=allow still lets git-guard deny', async () => {
  const c = cmd('git reset --hard', { BypassSandbox: true });
  assert.strictEqual((await decide(c, { ...ADAPTER, HOV_AGY_BYPASS: 'allow' })).decision, 'deny');
});

test('BypassSandbox in a direct session asks; a sandboxed command does not', async () => {
  const bypass = await decide(cmd('curl -s example.com', { BypassSandbox: true }), BASE);
  assert.strictEqual(bypass.decision, 'force_ask');
  assert.match(bypass.reason, /sandbox/i);
  assert.strictEqual((await decide(cmd('curl -s example.com', { BypassSandbox: false }), BASE)).decision, 'allow');
  // git-guard still decides first: a blocked command is denied, not asked
  assert.strictEqual((await decide(cmd('git reset --hard', { BypassSandbox: true }), BASE)).decision, 'deny');
});

test('message sends ask in direct sessions and are denied in adapter runs', async () => {
  const sends = [
    'discord-cli send 123 --content-file /tmp/m.txt --confirm-write',
    'discord-cli api POST /channels/1/messages --body /tmp/b.json --confirm-write',
    'resend-cli emails send --from a@example.com --to b@example.com --subject s --text t --confirm-send',
    'wacli --store /tmp/wacli send text --to 123 --message hi',
  ];
  for (const c of sends) {
    const direct = await decide(cmd(c), BASE);
    assert.strictEqual(direct.decision, 'force_ask', c);
    assert.ok(direct.reason && direct.reason.length > 0, c);
    assert.strictEqual((await decide(cmd(c), ADAPTER)).decision, 'deny', c);
    assert.strictEqual((await decide(cmd(c), { ...ADAPTER, HOV_AGY_BYPASS: 'allow' })).decision, 'deny', c);
  }
});

test('reads through the same CLIs stay allowed', async () => {
  for (const c of [
    'discord-cli messages 123 --limit 5',
    'resend-cli emails list --limit 5',
    'discord-cli --where',
  ]) {
    assert.strictEqual((await decide(cmd(c), BASE)).decision, 'allow', c);
    assert.strictEqual((await decide(cmd(c), ADAPTER)).decision, 'allow', c);
  }
});

test('a wacli call with shell-expanded values is denied everywhere', async () => {
  const c = 'wacli --store "$STORE" send text --to 123 --message hi';
  assert.strictEqual((await decide(cmd(c), BASE)).decision, 'deny');
  assert.strictEqual((await decide(cmd(c), ADAPTER)).decision, 'deny');
});

test('runner-guard: runner restarts and process-group kills are denied', async () => {
  for (const c of ['sudo systemctl restart actions.runner.org.host.service', 'kill -9 -1226368']) {
    for (const env of [BASE, ADAPTER]) {
      const out = await decide(cmd(c), env);
      assert.strictEqual(out.decision, 'deny', c);
      assert.match(out.reason, /Blocked/, c);
    }
  }
  assert.strictEqual((await decide(cmd('systemctl status actions.runner.org.host.service'), BASE)).decision, 'allow');
});

test('background-work tools: denied in adapter runs, left alone in direct sessions', async () => {
  const calls = [
    call('schedule', { Prompt: 'check again', Cron: '*/5 * * * *' }),
    call('run_workflow', { Script: 'print(1)' }),
    call('swarm', { action: 'add', name: 'parser', brief: 'own src/parser.rs' }),
    call('manage_swarm', { action: 'status' }),
    call('Schedule', { Prompt: 'x' }),
  ];
  for (const c of calls) {
    const denied = await decide(c, ADAPTER);
    assert.strictEqual(denied.decision, 'deny', c.toolCall.name);
    assert.match(denied.reason, /adapter runs/, c.toolCall.name);
    // HOV_AGY_BYPASS widens commands only, never these tools
    assert.strictEqual((await decide(c, { ...ADAPTER, HOV_AGY_BYPASS: 'allow' })).decision, 'deny', c.toolCall.name);
    assert.strictEqual((await decide(c, BASE)).decision, 'allow', c.toolCall.name);
  }
  // in-turn delegation and the swarm's read-only board tools stay allowed
  for (const name of ['invoke_subagent', 'read_board']) {
    assert.strictEqual((await decide(call(name, { prompt: 'x' }), ADAPTER)).decision, 'allow', name);
  }
});

test('hov mailbox tools: denied in adapter runs, left alone in direct sessions', async () => {
  const calls = [
    call('call_mcp_tool', { ServerName: 'hov', ToolName: 'inbox', Arguments: {} }),
    call('call_mcp_tool', { ServerName: 'HOV', ToolName: 'send', Arguments: { to: 'x', body: 'y' } }),
    call('mcp_hov_inbox', {}),
    call('mcp_hov_send', { to: 'x', body: 'y' }),
  ];
  for (const c of calls) {
    const denied = await decide(c, ADAPTER);
    assert.strictEqual(denied.decision, 'deny', c.toolCall.name);
    assert.match(denied.reason, /hand-typed agy sessions/, c.toolCall.name);
    assert.strictEqual((await decide(c, BASE)).decision, 'allow', c.toolCall.name);
  }
  // another MCP server is not the mailbox
  const other = call('call_mcp_tool', { ServerName: 'context7', ToolName: 'query-docs', Arguments: {} });
  assert.strictEqual((await decide(other, ADAPTER)).decision, 'allow');
});

test('garbage and unrecognised input fall back (force_ask direct, deny adapter)', async () => {
  for (const stdin of ['not json{{{', '', '[]', 'null', '{"hookEventName":"PreToolUse"}', '{"toolCall":{"name":5}}']) {
    const direct = await runHook(JS, stdin, { env: BASE });
    assert.strictEqual(direct.code, 0);
    assert.strictEqual(JSON.parse(direct.stdout).decision, 'force_ask', JSON.stringify(stdin));
    const adapter = await runHook(JS, stdin, { env: ADAPTER });
    assert.strictEqual(JSON.parse(adapter.stdout).decision, 'deny', JSON.stringify(stdin));
  }
});

test('internal deadline prints the fallback when stdin never closes', async () => {
  for (const [env, want] of [[BASE, 'force_ask'], [ADAPTER, 'deny']]) {
    const t0 = Date.now();
    const out = await new Promise((resolve) => {
      const child = spawn(process.execPath, [path.resolve(__dirname, '..', JS)], {
        env: { ...process.env, ...env, HOV_AGY_DEADLINE_MS: '300' },
      });
      let stdout = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.on('close', (code) => resolve({ code, stdout }));
      // never end stdin
    });
    assert.strictEqual(out.code, 0);
    assert.strictEqual(JSON.parse(out.stdout).decision, want);
    assert.ok(Date.now() - t0 < 5000);
  }
});

function runSh(stdin, env) {
  return new Promise((resolve) => {
    const child = spawn('/bin/sh', [SH], { env, cwd: root });
    let stdout = '';
    child.stdout.on('data', (d) => { stdout += d; });
    child.on('close', (code) => resolve({ code, stdout }));
    child.stdin.on('error', () => {});
    child.stdin.end(stdin);
  });
}

test('sh launcher passes the JS decision through', async () => {
  const env = { PATH: path.dirname(process.execPath) + ':/usr/bin:/bin', HOME, TMPDIR: TMP };
  const out = await runSh(JSON.stringify(cmd('git reset --hard')), env);
  assert.strictEqual(out.code, 0);
  assert.strictEqual(JSON.parse(out.stdout).decision, 'deny');
  const ok = await runSh(JSON.stringify(cmd('ls')), env);
  assert.strictEqual(JSON.parse(ok.stdout).decision, 'allow');
});

test('sh launcher with node missing prints the fallback', async () => {
  const empty = path.join(root, 'empty-bin');
  fs.mkdirSync(empty, { recursive: true });
  const base = { PATH: empty, HOME, HOV_AGY_NODE_CANDIDATES: path.join(root, 'no-node-here') };
  const direct = await runSh(JSON.stringify(cmd('ls')), base);
  assert.strictEqual(direct.code, 0);
  assert.strictEqual(JSON.parse(direct.stdout).decision, 'force_ask');
  const adapter = await runSh(JSON.stringify(cmd('ls')), { ...base, HOV_AGY_ADAPTER: '1' });
  assert.strictEqual(JSON.parse(adapter.stdout).decision, 'deny');
});

test('sh launcher falls back when node exits non-zero or prints junk', async () => {
  const bin = path.join(root, 'fake-bin');
  fs.mkdirSync(bin, { recursive: true });
  for (const [name, body] of [['crash', 'exit 3'], ['junk', 'echo hello']]) {
    const f = path.join(bin, name);
    fs.writeFileSync(f, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
    const env = { PATH: bin, HOME, HOV_AGY_NODE_CANDIDATES: f, HOV_AGY_ADAPTER: '1' };
    const out = await runSh('{}', env);
    assert.strictEqual(out.code, 0, name);
    assert.strictEqual(JSON.parse(out.stdout).decision, 'deny', name);
  }
});

test('git commit and push on main are denied using payload.cwd even when hook process cwd is not a git repo', async () => {
  const { execFileSync } = require('node:child_process');
  const repo = path.join(root, 'main-repo');
  fs.mkdirSync(repo, { recursive: true });
  execFileSync('git', ['init', '-b', 'main'], { cwd: repo, stdio: 'pipe' });

  const runFromOutside = (commandLine) =>
    new Promise((resolve) => {
      const child = spawn(process.execPath, [path.resolve(__dirname, '..', JS)], {
        cwd: OUTSIDE,
        env: { ...process.env, ...BASE, CLAUDE_SEAM_HEARTBEAT: '0', PAPERCUT_STORE: '/dev/null' },
      });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.stderr.on('data', (d) => { stderr += d; });
      child.on('close', (code) => resolve({ code, stdout, stderr }));
      child.stdin.end(JSON.stringify(call('run_command', { CommandLine: commandLine }, { cwd: repo, workspacePaths: [repo] })));
    });

  for (const c of ['git commit -m "blocked"', 'git push']) {
    const res = await runFromOutside(c);
    assert.strictEqual(res.code, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.strictEqual(out.decision, 'deny', `expected deny for ${c}, got ${res.stdout}`);
    assert.match(out.reason, /on main/i);
  }

  execFileSync('git', ['checkout', '-b', 'feat/allowed'], { cwd: repo, stdio: 'pipe' });
  const ok = await runFromOutside('git commit -m "allowed on feature"');
  assert.strictEqual(ok.code, 0, ok.stderr);
  assert.strictEqual(JSON.parse(ok.stdout).decision, 'allow', ok.stdout);
});

test('sh launcher finds node via mise shim when node is not on PATH', async () => {
  const miseHome = path.join(root, 'mise-home');
  const shims = path.join(miseHome, '.local', 'share', 'mise', 'shims');
  fs.mkdirSync(shims, { recursive: true });
  fs.symlinkSync(process.execPath, path.join(shims, 'node'));
  const empty = path.join(root, 'empty-bin-mise');
  fs.mkdirSync(empty, { recursive: true });
  const env = { PATH: empty, HOME: miseHome, TMPDIR: TMP, CLAUDE_SEAM_HEARTBEAT: '0', PAPERCUT_STORE: '/dev/null' };
  // Use a harmless payload; when PATH has no node, the mise shim should run agy-guard.js
  // (or if /usr/bin/node exists on host, either real node still produces allow — check not fallback).
  const out = await runSh(JSON.stringify(cmd('ls')), env);
  assert.strictEqual(out.code, 0);
  const parsed = JSON.parse(out.stdout);
  assert.strictEqual(parsed.decision, 'allow', out.stdout);
});
