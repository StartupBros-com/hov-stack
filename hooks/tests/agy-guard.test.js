'use strict';
// agy (Antigravity CLI) PreToolUse guard. Black-box: spawn the real JS hook and
// the real sh launcher with agy-shaped stdin, assert on the decision JSON.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { runHook, HOOKS_DIR, buildEnv } = require('./lib/harness');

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

// Start the hook the way the harness does (Node, or the compiled binary when the suite runs it),
// but hold its input until `between` has run. The step in between then happens after the process
// has started in its folder and before it can read the call, whichever of the two is faster.
function runHookHeld(payload, { env, cwd }, between) {
  let exe = process.execPath;
  let args = [path.join(HOOKS_DIR, JS)];
  let nativeEnv = null;
  try {
    const spec = JSON.parse(process.env.HOV_NATIVE_DISPATCH_MAP || '{}')[JS];
    if (Array.isArray(spec) && spec.length >= 1) {
      exe = spec[0];
      args = spec.slice(1);
      nativeEnv = { HOV_HOOKS_DIR: HOOKS_DIR, HOV_NODE_BIN: process.execPath };
    }
  } catch (_) { /* an invalid map falls back to Node, as in the harness */ }
  return new Promise((resolve) => {
    const child = spawn(exe, args, { cwd, env: buildEnv(nativeEnv ? { ...nativeEnv, ...env } : env) });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (d) => { stdout += d; });
    child.stderr.on('data', (d) => { stderr += d; });
    child.on('close', (code) => resolve({ code, stdout, stderr, started: true }));
    child.on('error', (e) => resolve({ code: -1, stdout, stderr: String((e && e.stack) || e), started: false }));
    child.stdin.on('error', () => {});
    child.once('spawn', () => {
      between();
      child.stdin.end(JSON.stringify(payload));
    });
  });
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

test('hov-guard judges agy commands, and looks for its rm stand-in on the PATH agy hands on', async () => {
  const dir = fs.mkdtempSync(path.join(root, 'hov-guard-'));
  const bin = path.join(dir, 'bin');
  fs.mkdirSync(bin);
  fs.writeFileSync(path.join(bin, 'rm'), '#!/bin/sh\nexit 1\n', { mode: 0o755 });
  // Refuses the folder it is told about, and any removal it is told nothing else checks.
  const decide1 = path.join(dir, 'decide');
  const refusal = (rule) => JSON.stringify({ decision: 'deny', rule, message: `refused as ${rule}` });
  fs.writeFileSync(decide1, `#!/bin/sh
read -r asked
case "$asked" in
  */home/user*) echo '${refusal('home')}' ;;
  *'"noStandIn":true'*) echo '${refusal('unchecked')}' ;;
  *) echo '{"decision":"allow"}' ;;
esac
`, { mode: 0o755 });
  const on = { HOV_GUARD_COMMANDS: 'on', HOV_GUARD_DECIDE: decide1, HOV_GUARD_RM_DIR: bin };
  const withStandIn = { PATH: `${bin}:${process.env.PATH}` };
  for (const lane of [BASE, ADAPTER]) {
    const home = await decide(cmd('rm -rf /home/user'), { ...lane, ...on, ...withStandIn });
    assert.strictEqual(home.decision, 'deny');
    assert.match(home.reason, /refused as home/);
    assert.strictEqual((await decide(cmd('rm -rf "$DIR"'), { ...lane, ...on, ...withStandIn })).decision, 'allow');
    assert.match((await decide(cmd('rm -rf "$DIR"'), { ...lane, ...on })).reason, /refused as unchecked/);
    // Off until it is switched on.
    assert.strictEqual((await decide(cmd('rm -rf /home/user'), { ...lane, ...on, HOV_GUARD_COMMANDS: '' })).decision, 'allow');
  }
});

test('files Git does not hold are copied before a command that is allowed, and only then', async () => {
  const dir = fs.mkdtempSync(path.join(root, 'keep-'));
  const seen = path.join(dir, 'seen');
  const decide1 = path.join(dir, 'decide');
  fs.writeFileSync(decide1, `#!/bin/sh
case "$1" in
  --keep) cat >> '${seen}'; exit 3 ;;
  *) case "$(cat)" in
    *'rm -rf'*) echo '{"decision":"deny","rule":"home","message":"no"}' ;;
    *) echo '{"decision":"allow"}' ;;
  esac ;;
esac
`, { mode: 0o755 });
  const on = { ...BASE, HOV_GUARD_DECIDE: decide1 };
  assert.strictEqual((await decide(cmd('node build.js'), { ...on, HOV_GUARD_COMMANDS: '' })).decision, 'allow');
  assert.strictEqual((await decide(cmd('rm -rf /home/user'), { ...on, HOV_GUARD_COMMANDS: 'on' })).decision, 'deny');
  assert.ok(!fs.existsSync(seen));
  assert.strictEqual((await decide(cmd('node build.js'), { ...on, HOV_GUARD_COMMANDS: 'on' })).decision, 'allow');
  const event = JSON.parse(fs.readFileSync(seen, 'utf8'));
  assert.deepStrictEqual([event.hook_event_name, event.tool_name, event.tool_input.command], ['PreToolUse', 'Bash', 'node build.js']);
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

test('a settings or agent-config name that is a link is protected where it leads', async () => {
  // A home kept in a dotfiles folder: the settings names are links into it, one config folder is
  // itself a link, and one name leads to a file that is not there yet.
  const r = path.join(root, 'linked-names');
  const home = path.join(r, 'home');
  const dots = path.join(r, 'dotfiles');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(home, '.claude'), path.join(dots, 'claude'), path.join(dots, 'gemini'), path.join(dots, 'chain'),
    path.join(ws, '.claude'), path.join(ws, '.agents'), path.join(ws, 'shared'), path.join(ws, 'sub', 'deep')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(dots, 'claude', 'settings.json'), '{}');
  fs.symlinkSync(path.join(dots, 'claude', 'settings.json'), path.join(home, '.claude', 'settings.json'));
  fs.symlinkSync(path.join('..', '..', 'dotfiles', 'claude', 'local-not-made-yet.json'), path.join(home, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(dots, 'gemini'), path.join(home, '.gemini'));
  // The CLI keeps its own config folder one level down, inside the home's .gemini folder.
  fs.mkdirSync(path.join(dots, 'gemini', 'antigravity-cli'));
  fs.mkdirSync(path.join(dots, 'cli-store'));
  fs.symlinkSync(path.join(dots, 'cli-store', 'cli-local.json'), path.join(dots, 'gemini', 'antigravity-cli', 'settings.local.json'));
  // The working folder's own config: one name through two links, one agent-config name.
  fs.symlinkSync(path.join(dots, 'chain', 'hop'), path.join(ws, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(ws, 'shared', 'project-local.json'), path.join(dots, 'chain', 'hop'));
  fs.writeFileSync(path.join(ws, 'shared', 'agent-hooks.json'), '{}');
  fs.symlinkSync(path.join('..', 'shared', 'agent-hooks.json'), path.join(ws, '.agents', 'hooks.json'));
  // hooks.json is an agent-config name in .agents only: in .claude it is an ordinary file's name.
  fs.symlinkSync(path.join('..', 'shared', 'not-agent-config.json'), path.join(ws, '.claude', 'hooks.json'));

  const from = (cwd) => (p) => call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [ws] });
  const both = async (payload) => [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  for (const cwd of [ws, path.join(ws, 'sub', 'deep')]) {
    for (const p of [
      path.join(dots, 'claude', 'settings.json'),
      path.join(dots, 'claude', 'local-not-made-yet.json'),
      path.join(dots, 'gemini', 'settings.json'),
      path.join(dots, 'cli-store', 'cli-local.json'),
      path.join(ws, 'shared', 'project-local.json'),
      path.join(ws, 'shared', 'agent-hooks.json'),
    ]) {
      assert.deepStrictEqual(await both(from(cwd)(p)), ['force_ask', 'deny'], p + ' from ' + cwd);
    }
    // Their neighbours are ordinary files: only what a name leads to is protected.
    for (const p of [
      path.join(dots, 'claude', 'notes.md'),
      path.join(dots, 'claude', 'settings.local.json'),
      path.join(dots, 'gemini', 'notes.json'),
      path.join(dots, 'cli-store', 'other.json'),
      path.join(dots, 'chain', 'other'),
      path.join(ws, 'shared', 'settings.json'),
      path.join(ws, 'shared', 'hooks.json'),
      path.join(ws, 'shared', 'not-agent-config.json'),
    ]) {
      assert.deepStrictEqual(await both(from(cwd)(p)), ['allow', 'allow'], p + ' from ' + cwd);
    }
  }
  // The question says which name leads to the file, since the file's own name does not show it.
  const asked = await decide(from(ws)(path.join(ws, 'shared', 'project-local.json')), { ...BASE, HOME: home });
  assert.ok(asked.reason.includes(path.join(ws, '.claude', 'settings.local.json')), asked.reason);
  const direct = await decide(from(ws)(path.join(home, '.claude', 'settings.json')), { ...BASE, HOME: home });
  assert.strictEqual(direct.decision, 'force_ask');
  assert.ok(!direct.reason.includes('leads to it'), direct.reason);

  // A working folder reached through a link has two chains of folders above it: the one in its
  // name and the one the system resolves. A config folder in either is one a tool may read.
  const real = path.join(r, 'real-project');
  const byLink = path.join(r, 'links', 'by-link');
  for (const d of [path.join(real, 'inner', '.claude'), path.join(real, '.claude'), path.join(r, 'links', '.claude'), path.join(r, 'store')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(real, 'inner'), byLink);
  fs.symlinkSync(path.join(r, 'store', 'inner-settings.json'), path.join(real, 'inner', '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'store', 'resolved-chain-settings.json'), path.join(real, '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'store', 'named-chain-settings.json'), path.join(r, 'links', '.claude', 'settings.json'));
  for (const name of ['inner-settings.json', 'resolved-chain-settings.json', 'named-chain-settings.json']) {
    assert.deepStrictEqual(await both(from(byLink)(path.join(r, 'store', name))), ['force_ask', 'deny'], name);
  }
  assert.deepStrictEqual(await both(from(byLink)(path.join(r, 'store', 'unrelated.json'))), ['allow', 'allow']);
  // A working folder written with `..` after a link has three: the chain in its flattened name
  // (climb/n), the chain that name leads to (climb/p1), and the chain the system reaches when it
  // follows the link before it steps up (climb/p2).
  const c = path.join(r, 'climb');
  for (const d of [path.join(c, 'n', '.claude'), path.join(c, 'p1', 'q1'), path.join(c, 'p1', '.claude'),
    path.join(c, 'p2', 'q2', 'in'), path.join(c, 'p2', '.claude')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(c, 'p1', 'q1'), path.join(c, 'n', 'a'));
  fs.symlinkSync(path.join(c, 'p2', 'q2', 'in'), path.join(c, 'p1', 'q1', 'hop'));
  fs.symlinkSync(path.join(r, 'store', 'climb-named.json'), path.join(c, 'n', '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'store', 'climb-name-leads.json'), path.join(c, 'p1', '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'store', 'climb-system.json'), path.join(c, 'p2', '.claude', 'settings.json'));
  const climbed = [c, 'n', 'a', 'hop', '..'].join(path.sep);
  for (const name of ['climb-named.json', 'climb-name-leads.json', 'climb-system.json']) {
    assert.deepStrictEqual(await both(from(climbed)(path.join(r, 'store', name))), ['force_ask', 'deny'], name);
  }
  assert.deepStrictEqual(await both(from(climbed)(path.join(r, 'store', 'unrelated.json'))), ['allow', 'allow']);

  // A tool may flatten a path before it opens it or hand it to the system as typed, so a write is
  // judged both ways: the first of these lands on a led-to file only as typed, the second only
  // flattened.
  fs.mkdirSync(path.join(dots, 'claude', 'sub'));
  fs.symlinkSync(path.join(dots, 'claude', 'sub'), path.join(ws, 'k'));
  for (const typed of [[ws, 'k', '..', 'settings.json'].join(path.sep), [ws, 'k', '..', 'shared', 'project-local.json'].join(path.sep)]) {
    assert.deepStrictEqual(await both(from(ws)(typed)), ['force_ask', 'deny'], typed);
  }
});

test('each settings name is followed in each config folder, and each agent-config name in .agents only', async () => {
  const r = path.join(root, 'every-name');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const store = path.join(r, 'store');
  const settings = ['settings.json', 'settings.local.json', 'managed-settings.json'];
  const agentConfig = ['hooks.json', 'skills.json', 'mcp_config.json', 'plugins.json'];
  fs.mkdirSync(home, { recursive: true });
  fs.mkdirSync(store, { recursive: true });
  const led = [];
  const ordinary = [];
  for (const folder of ['.claude', '.gemini', '.agents', '.antigravity-cli', 'antigravity-cli']) {
    fs.mkdirSync(path.join(ws, folder), { recursive: true });
    for (const name of [...settings, ...agentConfig]) {
      const to = path.join(store, folder.replace('.', 'dot-') + '--' + name);
      fs.symlinkSync(to, path.join(ws, folder, name));
      (settings.includes(name) || folder === '.agents' ? led : ordinary).push(to);
    }
  }
  assert.deepStrictEqual([led.length, ordinary.length], [19, 16]);
  const answer = async (p) => (await decide(call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] }), { ...ADAPTER, HOME: home })).decision;
  for (const to of led) assert.strictEqual(await answer(to), 'deny', to);
  for (const to of ordinary) assert.strictEqual(await answer(to), 'allow', to);
});

test('a linked settings name is matched where the system opens a write, and named only when the path does not show it', async () => {
  const r = path.join(root, 'linked-exact');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const out = path.join(r, 'out');
  for (const d of [path.join(home, '.claude'), path.join(home, '.gemini'), path.join(ws, 'store'), path.join(out, 'a'), path.join(out, 'store')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(ws, 'store', 's.json'), '{}');
  fs.writeFileSync(path.join(out, 'store', 's.json'), '{}');
  fs.symlinkSync(path.join(ws, 'store', 's.json'), path.join(home, '.claude', 'settings.json'));
  // ws/a leads through a folder link and back up. The system opens out/store/s.json, an ordinary
  // file; Node's own resolver drops the `..` first and names the file the settings name leads to.
  fs.symlinkSync(path.join(out, 'a'), path.join(ws, 'b'));
  fs.symlinkSync(['b', '..', 'store', 's.json'].join(path.sep), path.join(ws, 'a'));
  assert.strictEqual(fs.realpathSync.native(path.join(ws, 'a')), fs.realpathSync.native(path.join(out, 'store', 's.json')));
  assert.strictEqual(fs.realpathSync(path.join(ws, 'a')), fs.realpathSync(path.join(ws, 'store', 's.json')));

  const from = (p) => call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  const both = async (payload) => [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  assert.deepStrictEqual(await both(from(path.join(ws, 'a'))), ['allow', 'allow']);
  assert.deepStrictEqual(await both(from(path.join(ws, 'store', 's.json'))), ['force_ask', 'deny']);

  // A settings name that another name links to is protected by its own name, and the reason
  // leaves it at that.
  fs.writeFileSync(path.join(home, '.gemini', 'settings.json'), '{}');
  fs.symlinkSync('settings.json', path.join(home, '.gemini', 'settings.local.json'));
  const own = await decide(from(path.join(home, '.gemini', 'settings.json')), { ...BASE, HOME: home });
  assert.strictEqual(own.decision, 'force_ask');
  assert.ok(!own.reason.includes('leads to it'), own.reason);
});

test('a settings name that is a plain file protects no other file of the same name', async () => {
  const r = path.join(root, 'plain-names');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(home, '.claude'), path.join(ws, '.claude'), path.join(ws, '.vscode'), path.join(r, 'other')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(home, '.claude', 'settings.json'), '{}');
  fs.writeFileSync(path.join(ws, '.claude', 'settings.json'), '{}');
  for (const p of [
    path.join(r, 'other', 'settings.json'),
    path.join(ws, '.vscode', 'settings.json'),
    path.join(ws, 'settings.json'),
    path.join(home, 'settings.json'),
  ]) {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    assert.strictEqual((await decide(payload, { ...BASE, HOME: home })).decision, 'allow', p);
    assert.strictEqual((await decide(payload, { ...ADAPTER, HOME: home })).decision, 'allow', p);
  }
});

test('a linked settings name the guard cannot follow costs no other write', { skip: process.getuid && process.getuid() === 0 }, async () => {
  const r = path.join(root, 'unfollowable-names');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const shut = path.join(r, 'shut');
  for (const d of [path.join(home, '.claude'), path.join(home, '.gemini'), path.join(ws, '.claude'), path.join(shut, 'project')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  // A loop, a loop reached by stepping back out of a folder that is not there, and a name that
  // leads into a folder this user may not search.
  fs.symlinkSync('settings.local.json', path.join(home, '.claude', 'settings.json'));
  fs.symlinkSync('settings.json', path.join(home, '.claude', 'settings.local.json'));
  fs.symlinkSync('loop', path.join(ws, 'loop'));
  fs.symlinkSync('../nodir/../loop', path.join(ws, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(shut, 'project', 'real.json'), path.join(home, '.gemini', 'settings.json'));
  fs.chmodSync(shut, 0o000);
  try {
    for (const p of [path.join(ws, 'notes.md'), path.join(ws, 'settings.json'), path.join(home, 'notes.md')]) {
      const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
      assert.strictEqual((await decide(payload, { ...BASE, HOME: home })).decision, 'allow', p);
      assert.strictEqual((await decide(payload, { ...ADAPTER, HOME: home })).decision, 'allow', p);
    }
    // The names themselves are still protected, as before.
    const own = call('write_file', { Path: path.join(home, '.claude', 'settings.json'), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    assert.strictEqual((await decide(own, { ...ADAPTER, HOME: home })).decision, 'deny');
    // The name that leads into the shut folder is followed as far as it is written, so the file
    // it names there is protected should that folder ever open.
    const inShut = call('write_file', { Path: path.join(shut, 'project', 'real.json'), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    assert.strictEqual((await decide(inShut, { ...BASE, HOME: home })).decision, 'force_ask');
    const inShutAdapter = await decide(inShut, { ...ADAPTER, HOME: home });
    assert.strictEqual(inShutAdapter.decision, 'deny');
    assert.ok(inShutAdapter.reason.endsWith(' (' + path.join(home, '.gemini', 'settings.json') + ' leads to it)'), inShutAdapter.reason);
    const besideIt = call('write_file', { Path: path.join(shut, 'project', 'other.json'), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    assert.strictEqual((await decide(besideIt, { ...ADAPTER, HOME: home })).decision, 'allow');
    // From a working folder behind the shut folder, an ordinary write elsewhere is still an
    // ordinary write.
    const behind = call('write_file', { Path: path.join(ws, 'notes.md'), Content: 'x' }, { cwd: path.join(shut, 'project'), workspacePaths: [ws] });
    assert.strictEqual((await decide(behind, { ...BASE, HOME: home })).decision, 'allow');
    assert.strictEqual((await decide(behind, { ...ADAPTER, HOME: home })).decision, 'allow');
  } finally {
    fs.chmodSync(shut, 0o755);
  }
  // The same holds when the only name the guard cannot follow is a loop it reaches by stepping
  // back out of a folder that is not there: no earlier name has been left out before it.
  const lone = path.join(r, 'lone');
  const loneHome = path.join(lone, 'home');
  const loneWs = path.join(lone, 'ws');
  fs.mkdirSync(loneHome, { recursive: true });
  fs.mkdirSync(path.join(loneWs, '.claude'), { recursive: true });
  fs.symlinkSync('loop', path.join(loneWs, 'loop'));
  fs.symlinkSync('../nodir/../loop', path.join(loneWs, '.claude', 'settings.local.json'));
  const ordinary = call('write_file', { Path: path.join(loneWs, 'notes.md'), Content: 'x' }, { cwd: loneWs, workspacePaths: [loneWs] });
  assert.strictEqual((await decide(ordinary, { ...BASE, HOME: loneHome })).decision, 'allow');
  assert.strictEqual((await decide(ordinary, { ...ADAPTER, HOME: loneHome })).decision, 'allow');
});

test('a hook started in a folder that is then shut still walks the written path from the working folder the call names', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // The hook's own process can sit behind a folder its user may not search while the call names
  // another working folder. Both walks of the written path start from the call's folder.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'hook-started-behind-')));
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  const shut = path.join(r, 'shut');
  const far = path.join(r, 'far', 'deep', 'dir');
  for (const d of [path.join(home, '.gemini'), ws, path.join(shut, 'project'), far]) fs.mkdirSync(d, { recursive: true });
  fs.symlinkSync(path.join(shut, 'project', 'real.json'), path.join(home, '.gemini', 'settings.json'));
  fs.symlinkSync(far, path.join(ws, 'k'));
  // Flattened, this path is the file the settings name leads to. As typed, the link is followed
  // before the `..` after it, and the path is a file under far/ instead.
  const typed = [ws, 'k', '..', '..', 'shut', 'project', 'real.json'].join(path.sep);
  const payload = call('write_file', { Path: typed, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  for (const env of [BASE, ADAPTER]) {
    // Start the hook inside the folder, then shut the folder, and only then let the hook read
    // its input: the call is held back until the folder is shut, so the order does not depend on
    // how fast the hook starts.
    let shutAt = null;
    let res;
    try {
      res = await runHookHeld(payload, { env: { ...env, HOME: home }, cwd: path.join(shut, 'project') }, () => {
        fs.chmodSync(shut, 0o000);
        shutAt = fs.statSync(shut).mode & 0o777;
      });
    } finally {
      fs.chmodSync(shut, 0o755);
    }
    assert.strictEqual(shutAt, 0, 'the folder was shut before the hook was given the call');
    assert.strictEqual(res.code, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.strictEqual(out.decision, env === ADAPTER ? 'deny' : 'force_ask');
    assert.ok(out.reason.endsWith(' (' + path.join(home, '.gemini', 'settings.json') + ' leads to it)'), out.reason);
  }
});

test('a linked settings name leads to a file only if it does once that write has landed', async () => {
  // The guard's walk steps `..` back out of a part that is not a folder, which suits a path about
  // to be written. A name is read: the system opens nothing through a plain file, and nothing
  // through a missing folder it has to step back out of.
  const r = path.join(root, 'once-written');
  const home = path.join(r, 'home');
  fs.mkdirSync(path.join(home, '.claude'), { recursive: true });
  const project = (name, target) => {
    const ws = path.join(r, name);
    for (const d of [path.join(ws, '.claude'), path.join(ws, 'src'), path.join(ws, 'shared')]) fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(ws, 'README.md'), 'x');
    fs.writeFileSync(path.join(ws, 'src', 'app.json'), '{}');
    fs.writeFileSync(path.join(ws, 'shared', 'real.json'), '{}');
    fs.symlinkSync(target.join(path.sep), path.join(ws, '.claude', 'settings.local.json'));
    return ws;
  };
  const both = async (ws, rel) => {
    const payload = call('write_file', { Path: path.join(ws, ...rel), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  const cases = [
    // The system cannot open these names, and no write to the file makes it able to.
    ['over-a-file', ['..', 'README.md', '..', 'src', 'app.json'], ['src', 'app.json'], ['allow', 'allow']],
    ['over-a-missing-folder', ['..', 'nodir', '..', 'src', 'app.json'], ['src', 'app.json'], ['allow', 'allow']],
    ['over-a-missing-inner-folder', ['..', 'a', 'b', '..', 'c.json'], ['a', 'c.json'], ['allow', 'allow']],
    ['over-both', ['..', 'nodir', '..', 'README.md', '..', 'nodir', 'y.json'], ['nodir', 'y.json'], ['allow', 'allow']],
    ['under-a-file', ['..', 'README.md', 'x.json'], ['README.md', 'x.json'], ['allow', 'allow']],
    ['over-the-file-itself', ['..', 'self.json', '..', 'self.json'], ['self.json'], ['allow', 'allow']],
    // A target ending in `/` or `/.` opens a folder or nothing, so no file written there is led to.
    ['ends-in-a-slash', ['..', 'later', 's.json', ''], ['later', 's.json'], ['allow', 'allow']],
    ['ends-in-a-dot', ['..', 'later', 's.json', '.'], ['later', 's.json'], ['allow', 'allow']],
    ['a-file-then-a-slash', ['..', 'shared', 'real.json', ''], ['shared', 'real.json'], ['allow', 'allow']],
    // These it can: the write makes the missing folder on its way to the file; the target is
    // simply not there yet; and every folder stepped back out of is there.
    ['folder-the-write-makes', ['..', 'made', '..', 'made', 'x.json'], ['made', 'x.json'], ['force_ask', 'deny']],
    ['a-dot-on-the-way', ['..', 'made', '.', 'x.json'], ['made', 'x.json'], ['force_ask', 'deny']],
    ['not-there-yet', ['..', 'later', 's.json'], ['later', 's.json'], ['force_ask', 'deny']],
    ['over-real-folders', ['..', 'src', '..', 'shared', 'real.json'], ['shared', 'real.json'], ['force_ask', 'deny']],
  ];
  for (const [name, target, rel, want] of cases) {
    const ws = project(name, target);
    assert.deepStrictEqual(await both(ws, rel), want, name);
    assert.deepStrictEqual(await both(ws, ['src', 'other.json']), ['allow', 'allow'], name + ': a neighbour');
  }
});

test('a write that cannot land on the file a name leads to is not refused for that name', async () => {
  // Each name here opens nothing, and no write of the path below makes it open the file written:
  // the path cannot land as typed, or lands on a file the name still does not open.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'cannot-land-')));
  const home = path.join(r, 'home');
  fs.mkdirSync(path.join(home, '.claude'), { recursive: true });
  const project = (name, target, more) => {
    const ws = path.join(r, name, 'ws');
    for (const d of [path.join(ws, '.claude'), path.join(ws, 'src')]) fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(ws, 'README.md'), 'x');
    fs.writeFileSync(path.join(ws, 'src', 'app.json'), '{}');
    fs.symlinkSync(target.join(path.sep), path.join(ws, '.claude', 'settings.local.json'));
    if (more) more(ws);
    return ws;
  };
  const both = async (ws, typed) => {
    const payload = call('write_file', { Path: [ws, ...typed].join(path.sep), Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  const viaMissing = ['..', 'nodir', '..', 'src', 'app.json'];
  // A plain file where the path needs a folder: nothing is written either way.
  let ws = project('file-as-folder', ['..', 'nodir', '..', 'README.md', 'x.json']);
  assert.deepStrictEqual(await both(ws, ['nodir', '..', 'README.md', 'x.json']), ['allow', 'allow']);
  // The missing folder is named only inside a link's target, which no tool makes.
  const link = (at) => fs.symlinkSync(['nodir', '..', 'src'].join(path.sep), path.join(at, 'j'));
  ws = project('inside-a-link-target', viaMissing, link);
  assert.deepStrictEqual(await both(ws, ['j', 'app.json']), ['allow', 'allow']);
  assert.deepStrictEqual(await both(ws, ['j', '..', 'src', 'app.json']), ['allow', 'allow']);
  assert.deepStrictEqual(await both(ws, ['src', 'app.json']), ['allow', 'allow']);
  // Through a link to a folder elsewhere and back: flattened first it is an ordinary file here.
  ws = project('beside-a-link', ['..', '..', 'far', 'nodir', '..', 'README.md', 'x.json'], (at) => {
    fs.mkdirSync(path.join(at, '..', 'far', 'sub'), { recursive: true });
    fs.writeFileSync(path.join(at, '..', 'far', 'README.md'), 'x');
    fs.symlinkSync(path.join(at, '..', 'far', 'sub'), path.join(at, 'k'));
  });
  assert.deepStrictEqual(await both(ws, ['k', '..', 'nodir', '..', 'README.md', 'x.json']), ['allow', 'allow']);
});

test('a name spelled into a folder inside one nobody may search, and back out, opens nothing, and a write beside it is allowed', { skip: process.getuid && process.getuid() === 0 }, async () => {
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'through-shut-')));
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(home, '.claude'), path.join(ws, '.claude'), path.join(ws, 'src'), path.join(ws, 'shut', 'x')]) fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(ws, 'src', 'app.json'), '{}');
  fs.symlinkSync(['..', 'shut', 'x', '..', '..', 'src', 'app.json'].join(path.sep), path.join(ws, '.claude', 'settings.local.json'));
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(path.join(ws, 'shut'), 0o000);
  try {
    // The system opens neither the name nor the path as typed; flattened first the path is an
    // ordinary file, which the name does not open.
    assert.deepStrictEqual(await both([ws, 'shut', 'x', '..', '..', 'src', 'app.json'].join(path.sep)), ['allow', 'allow']);
    assert.deepStrictEqual(await both(path.join(ws, 'src', 'app.json')), ['allow', 'allow']);
  } finally {
    fs.chmodSync(path.join(ws, 'shut'), 0o755);
  }
});

test('known limit: a name that steps straight back out of a folder nobody may search still counts as leading somewhere', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // The system opens nothing by this name: it may not search shut, so it cannot step back out of
  // it. The guard's walk steps `..` out of any folder it can see is there, so it counts the name
  // as leading to src/app.json and asks before a write to that file. That errs toward asking.
  // When the walk learns to stop at such a folder, the first expectation becomes
  // ['allow', 'allow'], as it is for the spelling in the test above.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'straight-out-of-shut-')));
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(home, '.claude'), path.join(ws, '.claude'), path.join(ws, 'src'), path.join(ws, 'shut')]) fs.mkdirSync(d, { recursive: true });
  fs.writeFileSync(path.join(ws, 'src', 'app.json'), '{}');
  fs.symlinkSync(['..', 'shut', '..', 'src', 'app.json'].join(path.sep), path.join(ws, '.claude', 'settings.local.json'));
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(path.join(ws, 'shut'), 0o000);
  try {
    assert.deepStrictEqual(await both(path.join(ws, 'src', 'app.json')), ['force_ask', 'deny']);
    // A file the name does not spell is an ordinary file.
    assert.deepStrictEqual(await both(path.join(ws, 'src', 'other.json')), ['allow', 'allow']);
  } finally {
    fs.chmodSync(path.join(ws, 'shut'), 0o755);
  }
});

test('a settings name in a folder the working folder is only spelled through is not followed', async () => {
  // The working folder is written side/../proj. Flattened, and as the system reads it, that is
  // proj: side is a folder the spelling passes through, and nothing started in proj reads
  // settings from it. The file side's settings name leads to is an ordinary file.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'spelled-through-')));
  const home = path.join(r, 'home');
  for (const d of [path.join(home, '.claude'), path.join(r, 'side', '.claude'), path.join(r, 'proj', '.claude'), path.join(r, 'dots')]) fs.mkdirSync(d, { recursive: true });
  for (const name of ['side.json', 'proj.json']) fs.writeFileSync(path.join(r, 'dots', name), '{}');
  fs.symlinkSync(path.join(r, 'dots', 'side.json'), path.join(r, 'side', '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'dots', 'proj.json'), path.join(r, 'proj', '.claude', 'settings.json'));
  const typed = [r, 'side', '..', 'proj'].join(path.sep);
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: typed, workspacePaths: [typed] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  assert.deepStrictEqual(await both(path.join(r, 'dots', 'side.json')), ['allow', 'allow']);
  // The working folder's own settings name is followed, however the folder is spelled.
  assert.deepStrictEqual(await both(path.join(r, 'dots', 'proj.json')), ['force_ask', 'deny']);
});

test('what the older rules refuse is refused in the same words, whatever a linked name leads to', async () => {
  const r = path.join(root, 'same-words');
  const home = path.join(r, 'home');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(home, '.claude'), path.join(ws, 'proj', '.claude')]) fs.mkdirSync(d, { recursive: true });
  // ~/settings.json has two readings: the home's file, which a linked name leads to, and the
  // file under the working folder's `~`, which is a settings name in a .claude folder.
  fs.symlinkSync(path.join('..', 'settings.json'), path.join(home, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(ws, 'proj', '.claude'), path.join(ws, '~'));
  const ledTo = path.join(home, 'settings.json');
  const byName = path.join(ws, 'proj', '.claude', 'settings.json');
  const at = (args) => call('write_file', { ...args, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
  for (const [env, decision] of [[{ ...BASE, HOME: home }, 'force_ask'], [{ ...ADAPTER, HOME: home }, 'deny']]) {
    const tilde = await decide(at({ Path: '~/settings.json' }), env);
    assert.deepStrictEqual([tilde.decision, tilde.reason], [decision, 'Protected file (permission or hook surface): ~/settings.json']);
    // Two path fields: the first is led to, the second is protected by its own name.
    const two = await decide(at({ Path: ledTo, TargetFile: byName }), env);
    assert.deepStrictEqual([two.decision, two.reason], [decision, 'Protected file (permission or hook surface): ' + byName]);
    // Alone, the led-to file is refused with the name that leads to it.
    const alone = await decide(at({ Path: ledTo }), env);
    assert.deepStrictEqual([alone.decision, alone.reason],
      [decision, 'Protected file (permission or hook surface): ' + ledTo + ' (' + path.join(home, '.claude', 'settings.local.json') + ' leads to it)']);
  }
});

test('a led-to file is refused in any path field, in either reading of ~, for any tool with a path, and by a relative path', async () => {
  const r = path.join(root, 'every-way-in');
  const home = path.join(r, 'home');
  const dots = path.join(r, 'dots');
  const ws = path.join(r, 'ws');
  const elsewhere = path.join(r, 'elsewhere', 'deeper');
  for (const d of [path.join(home, '.claude'), path.join(dots, 'sub'), path.join(ws, '.claude'), path.join(ws, '.agents'), path.join(ws, '~'), path.join(ws, 'shared'), elsewhere]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.writeFileSync(path.join(dots, 's.json'), '{}');
  fs.symlinkSync(path.join(dots, 's.json'), path.join(home, '.claude', 'settings.json'));
  // A second name for the same file, and a name that leads to a file in the home folder itself.
  fs.symlinkSync(path.join(dots, 's.json'), path.join(ws, '.agents', 'plugins.json'));
  fs.symlinkSync(path.join('..', 'y.json'), path.join(home, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(ws, '~', 'x.json'), path.join(ws, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(ws, 'shared', 'pl.json'), path.join(ws, '.claude', 'settings.json'));
  fs.symlinkSync(path.join(dots, 'sub'), path.join(ws, 'k'));
  // The hook is started somewhere else, as agy starts it: a relative path is taken from the
  // call's working folder, never from the hook's own.
  const asked = async (name, args) => {
    const payload = call(name, args, { cwd: ws, workspacePaths: [ws] });
    const out = [];
    for (const env of [{ ...BASE, HOME: home }, { ...ADAPTER, HOME: home }]) {
      const res = await runHook(JS, payload, { env, cwd: elsewhere });
      assert.strictEqual(res.code, 0, res.stderr);
      out.push(JSON.parse(res.stdout));
    }
    return out;
  };
  const both = async (name, args) => (await asked(name, args)).map((o) => o.decision);
  const refused = [
    // The led-to file in the later of two path fields, and in the earlier one.
    ['write_file', { Path: path.join(ws, 'notes.md'), TargetFile: path.join(dots, 's.json'), Content: 'x' }],
    ['write_file', { Path: path.join(dots, 's.json'), TargetFile: path.join(ws, 'notes.md'), Content: 'x' }],
    // ~/x.json is led to in the reading under the working folder's `~`, ~/y.json in the home's.
    ['write_file', { Path: '~/x.json', Content: 'x' }],
    ['write_file', { Path: '~/y.json', Content: 'x' }],
    ['write_file', { Path: 'file://' + path.join(dots, 's.json'), Content: 'x' }],
    ['open_path', { Path: path.join(dots, 's.json') }],
    ['write_file', { Path: ['..', 'dots', 's.json'].join(path.sep), Content: 'x' }],
    // k is a link out of the working folder: the first lands on a led-to file only when the
    // path is flattened, the second only when it is walked as typed.
    ['write_file', { Path: ['k', '..', 'shared', 'pl.json'].join(path.sep), Content: 'x' }],
    ['write_file', { Path: ['k', '..', 's.json'].join(path.sep), Content: 'x' }],
  ];
  for (const [name, args] of refused) assert.deepStrictEqual(await both(name, args), ['force_ask', 'deny'], JSON.stringify(args));
  // The reason gives the path as the call wrote it, and the first name found that leads to the
  // file: the home folder's names are followed before the working folder's.
  const said = 'Protected file (permission or hook surface): ';
  const homeName = (base) => ' (' + path.join(home, '.claude', base) + ' leads to it)';
  for (const [typed, base] of [['~/y.json', 'settings.local.json'], ['file://' + path.join(dots, 's.json'), 'settings.json'], [path.join(dots, 's.json'), 'settings.json']]) {
    for (const out of await asked('write_file', { Path: typed, Content: 'x' })) assert.strictEqual(out.reason, said + typed + homeName(base));
  }
  // With a led-to file in each of two path fields, the reason names the earlier field's.
  for (const out of await asked('write_file', { Path: path.join(ws, 'shared', 'pl.json'), TargetFile: path.join(dots, 's.json'), Content: 'x' })) {
    assert.strictEqual(out.reason, said + path.join(ws, 'shared', 'pl.json') + ' (' + path.join(ws, '.claude', 'settings.json') + ' leads to it)');
  }
  const ordinary = [
    ['write_file', { Path: path.join(ws, 'notes.md'), TargetFile: path.join(dots, 'other.json'), Content: 'x' }],
    ['write_file', { Path: path.join(dots, 'other.json'), TargetFile: path.join(ws, 'notes.md'), Content: 'x' }],
    ['write_file', { Path: '~/other.json', Content: 'x' }],
    ['write_file', { Path: 'file://' + path.join(dots, 'other.json'), Content: 'x' }],
    ['open_path', { Path: path.join(dots, 'other.json') }],
    ['write_file', { Path: ['..', 'dots', 'other.json'].join(path.sep), Content: 'x' }],
    ['write_file', { Path: ['k', '..', 'shared', 'other.json'].join(path.sep), Content: 'x' }],
    ['write_file', { Path: ['k', '..', 'other.json'].join(path.sep), Content: 'x' }],
  ];
  for (const [name, args] of ordinary) assert.deepStrictEqual(await both(name, args), ['allow', 'allow'], JSON.stringify(args));
});

test('a linked settings name is followed from a relative working folder as it is written', async () => {
  // A relative working folder is taken from the folder the hook was started in. Written with a
  // `..` after a link, the system puts a process in one folder and a tool that flattens the name
  // first reads another: the settings names of both are followed.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'relative-folder-')));
  const home = path.join(r, 'home');
  const dots = path.join(r, 'dots');
  const system = path.join(r, 'elsewhere', 'ws2');
  const flattened = path.join(r, 'ws2');
  for (const d of [home, dots, path.join(r, 'elsewhere', 'inner'), path.join(system, '.claude'), path.join(flattened, '.claude')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'elsewhere', 'inner'), path.join(r, 'hl'));
  // The same link with a relative target: the folder is still followed to an absolute place.
  fs.symlinkSync(path.join('elsewhere', 'inner'), path.join(r, 'hr'));
  fs.symlinkSync(path.join(dots, 'system.json'), path.join(system, '.claude', 'settings.json'));
  fs.symlinkSync(path.join('..', 'target.json'), path.join(system, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(dots, 'flattened.json'), path.join(flattened, '.claude', 'settings.json'));
  const asked = async (cwd, p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [system] });
    const out = [];
    for (const env of [{ ...BASE, HOME: home }, { ...ADAPTER, HOME: home }]) {
      const res = await runHook(JS, payload, { env, cwd: r });
      assert.strictEqual(res.code, 0, res.stderr);
      out.push(JSON.parse(res.stdout));
    }
    return out;
  };
  const decisions = async (cwd, p) => (await asked(cwd, p)).map((o) => o.decision);
  for (const cwd of [['hl', '..', 'ws2'].join(path.sep), ['.', 'hl', '..', 'ws2'].join(path.sep), ['hr', '..', 'ws2'].join(path.sep)]) {
    const refused = [
      [path.join(dots, 'system.json'), path.join(system, '.claude', 'settings.json')],
      // A relative path lands under the folder the system puts the process in.
      ['target.json', path.join(system, '.claude', 'settings.local.json')],
      [path.join(system, 'target.json'), path.join(system, '.claude', 'settings.local.json')],
      [path.join(dots, 'flattened.json'), path.join(flattened, '.claude', 'settings.json')],
    ];
    for (const [p, name] of refused) {
      const out = await asked(cwd, p);
      assert.deepStrictEqual(out.map((o) => o.decision), ['force_ask', 'deny'], cwd + ' ' + p);
      for (const o of out) assert.ok(o.reason.endsWith(' (' + name + ' leads to it)'), o.reason);
    }
    for (const p of [path.join(dots, 'other.json'), 'notes.md']) assert.deepStrictEqual(await decisions(cwd, p), ['allow', 'allow'], cwd + ' ' + p);
  }
  // With no link in it, a relative working folder has one reading, and only its names count.
  assert.deepStrictEqual(await decisions('ws2', path.join(dots, 'flattened.json')), ['force_ask', 'deny']);
  assert.deepStrictEqual(await decisions('ws2', path.join(dots, 'system.json')), ['allow', 'allow']);
});

test('a led-to file is refused however a tool combines the working folder with a relative path', async () => {
  // A working folder whose name holds a link is more than one folder to a tool. It may stand
  // where the system puts a process given the name as written, or in the name flattened; and it
  // may hand a relative path to the system as typed, flatten it against the folder's name, or
  // flatten it against the path the system reports for where it stands.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'stand-and-spell-')));
  const home = path.join(r, 'home');
  const system = path.join(r, 'elsewhere', 'ws2');
  const flattened = path.join(r, 'ws2');
  const real = path.join(r, 'real', 'wl2');
  for (const d of [path.join(home, '.claude'), path.join(r, 'elsewhere', 'inner'), path.join(r, 'elsewhere', 'wl'), path.join(system, '.claude'), path.join(flattened, '.claude'),
    path.join(real, '.claude'), path.join(r, 'far', 'sub'), path.join(r, 'far2', 'sub'), path.join(r, 'out')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'elsewhere', 'inner'), path.join(r, 'hl'));
  // In the folder the system puts the process in: two names, and a link out of the folder.
  fs.symlinkSync(path.join('..', 'target.json'), path.join(system, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(r, 'far', 't1.json'), path.join(system, '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'far', 'sub'), path.join(system, 'k'));
  // The same two in the folder the flattened name gives.
  fs.symlinkSync(path.join(r, 'far2', 't2.json'), path.join(flattened, '.claude', 'settings.local.json'));
  fs.symlinkSync(path.join(r, 'far2', 'sub'), path.join(flattened, 'k'));
  // A working folder that is itself a link, with a name and a link out in the folder it leads to.
  fs.symlinkSync(real, path.join(r, 'wl'));
  fs.symlinkSync(['..', '..', 'x.json'].join(path.sep), path.join(real, '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'far', 'sub'), path.join(real, 'k'));
  const asked = async (cwd, p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [r] });
    const out = [];
    for (const env of [{ ...BASE, HOME: home }, { ...ADAPTER, HOME: home }]) {
      const res = await runHook(JS, payload, { env, cwd: r });
      assert.strictEqual(res.code, 0, res.stderr);
      out.push(JSON.parse(res.stdout));
    }
    return out;
  };
  const refused = async (cwd, p, name) => {
    const out = await asked(cwd, p);
    assert.deepStrictEqual(out.map((o) => o.decision), ['force_ask', 'deny'], cwd + ' ' + p);
    for (const o of out) assert.ok(o.reason.endsWith(' (' + name + ' leads to it)'), o.reason);
  };
  const allowed = async (cwd, p) => assert.deepStrictEqual((await asked(cwd, p)).map((o) => o.decision), ['allow', 'allow'], cwd + ' ' + p);
  const back = ['k', '..'].join(path.sep) + path.sep;
  for (const cwd of [[r, 'hl', '..', 'ws2'].join(path.sep), ['hl', '..', 'ws2'].join(path.sep)]) {
    // Standing where the system puts it and flattening against that: elsewhere/ws2/target.json.
    await refused(cwd, back + 'target.json', path.join(system, '.claude', 'settings.local.json'));
    // Standing there and handing the path to the system as typed: through its link k, far/t1.json.
    await refused(cwd, back + 't1.json', path.join(system, '.claude', 'settings.json'));
    // Standing in the flattened folder, as typed: through its link k, far2/t2.json.
    await refused(cwd, back + 't2.json', path.join(flattened, '.claude', 'settings.local.json'));
    for (const p of [back + 'other.json', 'notes.md', path.join(r, 'out', 'o.json')]) await allowed(cwd, p);
  }
  // A working folder that is a plain link: a tool that asks where it stands is told real/wl2,
  // and flattens `k/../../x.json` against that to real/x.json.
  const up = back + path.join('..', 'x.json');
  const viaLink = path.join(r, 'wl', '.claude', 'settings.json');
  await refused(path.join(r, 'wl'), up, viaLink);
  await refused('wl', up, viaLink);
  await allowed(path.join(r, 'wl'), back + path.join('..', 'y.json'));
  // Written `hl/../wl`, only the flattened name leads to real/wl2.
  await refused([r, 'hl', '..', 'wl'].join(path.sep), up, viaLink);
  await allowed([r, 'hl', '..', 'wl'].join(path.sep), back + path.join('..', 'y.json'));
  // An absolute path is read as it is, never as if it sat under the working folder: this name
  // leads to a file under ws2 whose path there repeats the absolute path of out/o.json.
  fs.symlinkSync(path.join(flattened, path.join(r, 'out', 'o.json')), path.join(flattened, '.claude', 'settings.json'));
  await allowed([r, 'hl', '..', 'ws2'].join(path.sep), path.join(r, 'out', 'o.json'));
  await refused([r, 'hl', '..', 'ws2'].join(path.sep), path.join(flattened, path.join(r, 'out', 'o.json')), path.join(flattened, '.claude', 'settings.json'));
});

test('an ordinary write is allowed and a led-to file refused when the flattened name of the working folder cannot be followed', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // Written `hl/../shut2/ws2`, the system puts the process in elsewhere/shut2/ws2. The flattened
  // name is shut2/ws2, behind a folder this user may not search.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'flat-behind-shut-')));
  const home = path.join(r, 'home');
  const led = path.join(r, 'dots', 'led.json');
  for (const d of [path.join(home, '.claude'), path.join(r, 'elsewhere', 'inner'), path.join(r, 'elsewhere', 'shut2', 'ws2'), path.join(r, 'shut2', 'ws2'), path.dirname(led)]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'elsewhere', 'inner'), path.join(r, 'hl'));
  fs.symlinkSync(led, path.join(home, '.claude', 'settings.json'));
  const cwd = [r, 'hl', '..', 'shut2', 'ws2'].join(path.sep);
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [r] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(path.join(r, 'shut2'), 0o000);
  try {
    assert.deepStrictEqual(await both('notes.md'), ['allow', 'allow']);
    assert.deepStrictEqual(await both(led), ['force_ask', 'deny']);
  } finally {
    fs.chmodSync(path.join(r, 'shut2'), 0o755);
  }
});

test('a relative path is not read from where the flattened working folder would lead when nothing can be started there', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // Written `hl/../l/shut2/ws2`, the system puts the process in elsewhere/l/shut2/ws2. The
  // flattened name is l/shut2/ws2, where l is a link to a folder whose shut2 this user may not
  // search: no tool stands there to ask where it is, so no path is flattened against that place.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'flat-leads-behind-shut-')));
  const home = path.join(r, 'home');
  const led = path.join(r, 'far', 'deep', 'f.json');
  const shut = path.join(r, 'far', 'deep', 'in', 'shut2');
  for (const d of [path.join(home, '.claude'), path.join(r, 'elsewhere', 'inner'), path.join(r, 'elsewhere', 'l', 'shut2', 'ws2'), path.join(shut, 'ws2'), path.join(r, 'q', 'w')]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'elsewhere', 'inner'), path.join(r, 'hl'));
  fs.symlinkSync(path.join(r, 'far', 'deep', 'in'), path.join(r, 'l'));
  fs.symlinkSync(path.join(r, 'q', 'w'), path.join(r, 'far', 'deep', 'x'));
  fs.symlinkSync(led, path.join(home, '.claude', 'settings.json'));
  const cwd = [r, 'hl', '..', 'l', 'shut2', 'ws2'].join(path.sep);
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [r] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(shut, 0o000);
  try {
    // Flattened against far/deep/in/shut2/ws2 this would be the led-to file. Typed from the
    // flattened name it opens nothing, since shut2 may not be searched; the guard's walk, which
    // steps back out of what it cannot enter, takes it through the link x to q/f.json, a place
    // no name leads to.
    assert.deepStrictEqual(await both(['..', '..', '..', 'x', '..', 'f.json'].join(path.sep)), ['allow', 'allow']);
    // Typed from the flattened name this one opens nothing either, and the guard's walk takes
    // it to the led-to file.
    assert.deepStrictEqual(await both(['..', '..', '..', 'f.json'].join(path.sep)), ['force_ask', 'deny']);
  } finally {
    fs.chmodSync(shut, 0o755);
  }
});

test('following linked names costs an ordinary write no lookup it does not need', { skip: COMPILED }, () => {
  // Counted in this process, where each lookup the guard makes can be seen.
  const guard = require(path.resolve(__dirname, '..', 'agy', 'agy-guard.js'));
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'lookups-')));
  const home = path.join(r, 'home');
  const counted = (ws, p) => {
    const seen = new Map();
    const real = { lstatSync: fs.lstatSync, statSync: fs.statSync, readlinkSync: fs.readlinkSync };
    const note = (kind, at) => seen.set(kind + ' ' + at, (seen.get(kind + ' ' + at) || 0) + 1);
    const before = process.env.HOME;
    fs.lstatSync = (at, ...rest) => { note('lstat', String(at)); return real.lstatSync(at, ...rest); };
    fs.statSync = (at, ...rest) => { note('stat', String(at)); return real.statSync(at, ...rest); };
    fs.readlinkSync = (at, ...rest) => { note('readlink', String(at)); return real.readlinkSync(at, ...rest); };
    process.env.HOME = home;
    try {
      const out = guard.evaluate(call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] }));
      return { decision: out.decision, of: (kind, at) => seen.get(kind + ' ' + at) || 0 };
    } finally {
      Object.assign(fs, real);
      if (before === undefined) delete process.env.HOME; else process.env.HOME = before;
    }
  };
  const project = (name) => {
    const ws = path.join(r, name);
    for (const d of [path.join(ws, '.claude'), path.join(ws, 'src')]) fs.mkdirSync(d, { recursive: true });
    fs.writeFileSync(path.join(ws, 'src', 'app.json'), '{}');
    return ws;
  };
  fs.mkdirSync(path.join(home, '.claude'), { recursive: true });
  // Nothing linked: a plain settings file in a plain config folder.
  const plain = project('plain');
  fs.writeFileSync(path.join(plain, '.claude', 'settings.json'), '{}');
  const target = path.join(plain, 'src', 'app.json');
  let got = counted(plain, target);
  assert.strictEqual(got.decision, 'allow');
  // A plain name is looked at once, to see that it is no link, and is not followed.
  assert.strictEqual(got.of('lstat', path.join(plain, '.claude', 'settings.json')), 1);
  assert.strictEqual(got.of('stat', path.join(plain, '.claude', 'settings.json')), 0);
  // No name is looked for in a config folder that is not there.
  assert.strictEqual(got.of('lstat', path.join(plain, '.gemini', 'settings.json')), 0);
  // With no linked name on the way, the written path is walked for the older rules only. A
  // linked name in a folder above this run's scratch folder would be followed too, so this is
  // asserted only where no such config folder exists.
  const above = [];
  for (let dir = path.dirname(r); dir !== path.dirname(dir); dir = path.dirname(dir)) above.push(dir);
  above.push(path.parse(r).root);
  const clean = !above.some((dir) => ['.claude', '.gemini', '.agents', '.antigravity-cli', 'antigravity-cli'].some((c) => fs.existsSync(path.join(dir, c))));
  if (clean) assert.strictEqual(got.of('lstat', target), 2);
  // One linked name on the way: the written path is walked once more, however many spellings of
  // it come to the same text.
  const linked = project('linked');
  fs.symlinkSync(path.join(r, 'dots', 'led.json'), path.join(linked, '.claude', 'settings.json'));
  for (const p of [path.join(linked, 'src', 'app.json'), path.join('src', 'app.json')]) {
    got = counted(linked, p);
    assert.strictEqual(got.decision, 'allow');
    assert.strictEqual(got.of('lstat', path.join(linked, 'src', 'app.json')), 3, p);
  }
});

test('settings names that are long chains of links with long targets do not cost an ordinary write its answer', async () => {
  // Eight names, each a chain of 39 links whose targets are 4,060 bytes of `a/../`. Following
  // them is some hundred thousand lookups, which has to stay well inside the guard's deadline.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'long-chains-')));
  const home = path.join(r, 'home');
  const ws = path.join(r, 'repo', 'pkg');
  fs.mkdirSync(path.join(home, '.claude'), { recursive: true });
  const names = [];
  for (const dir of ['.claude', '.gemini', '.antigravity-cli']) {
    fs.mkdirSync(path.join(ws, dir), { recursive: true });
    for (const base of ['settings.json', 'settings.local.json', 'managed-settings.json']) if (names.length < 8) names.push(path.join(ws, dir, base));
  }
  const body = ['a', '..', ''].join(path.sep).repeat(810);
  names.forEach((name, i) => {
    const chain = path.join(ws, 'c', String(i));
    fs.mkdirSync(path.join(chain, 'a'), { recursive: true });
    for (let h = 1; h <= 39; h += 1) fs.symlinkSync(body + (h === 39 ? 'final.json' : 'h' + (h + 1)), path.join(chain, 'h' + h));
    fs.writeFileSync(path.join(chain, 'final.json'), '{}');
    fs.symlinkSync(path.join('..', 'c', String(i), 'h1'), name);
  });
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [await decide(payload, { ...BASE, HOME: home }), await decide(payload, { ...ADAPTER, HOME: home })];
  };
  assert.deepStrictEqual((await both(path.join(ws, 'notes.md'))).map((o) => o.decision), ['allow', 'allow']);
  const led = await both(path.join(ws, 'c', '3', 'final.json'));
  assert.deepStrictEqual(led.map((o) => o.decision), ['force_ask', 'deny']);
  for (const o of led) assert.ok(o.reason.endsWith(' (' + names[3] + ' leads to it)'), o.reason);
});

test('a home folder written with .. after a link is followed as named and where the system puts it', async () => {
  const r = path.join(root, 'home-spelled');
  const ws = path.join(r, 'ws');
  for (const d of [path.join(r, 'real', 'deep'), path.join(r, 'real', 'home2', '.claude'), path.join(r, 'home2', '.claude'), path.join(r, 'dots'), ws]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'real', 'deep'), path.join(r, 'lnk'));
  // The system follows the link before it steps up, so it reads real/home2; a tool that flattens
  // the name first reads home2.
  const home = [r, 'lnk', '..', 'home2'].join(path.sep);
  fs.symlinkSync(path.join(r, 'dots', 'system.json'), path.join(r, 'real', 'home2', '.claude', 'settings.json'));
  fs.symlinkSync(path.join(r, 'dots', 'flattened.json'), path.join(r, 'home2', '.claude', 'settings.json'));
  // The same for the CLI's own folder inside each home's .gemini folder. The older exact-file rule
  // already follows settings.json there in the flattened home, so that home gets another name.
  for (const [h, name, base] of [[path.join(r, 'real', 'home2'), 'system-cli.json', 'settings.json'], [path.join(r, 'home2'), 'flattened-cli.json', 'settings.local.json']]) {
    fs.mkdirSync(path.join(h, '.gemini', 'antigravity-cli'), { recursive: true });
    fs.symlinkSync(path.join(r, 'dots', name), path.join(h, '.gemini', 'antigravity-cli', base));
  }
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  for (const name of ['system.json', 'flattened.json', 'system-cli.json', 'flattened-cli.json']) {
    assert.deepStrictEqual(await both(path.join(r, 'dots', name)), ['force_ask', 'deny'], name);
  }
  assert.deepStrictEqual(await both(path.join(r, 'dots', 'other.json')), ['allow', 'allow']);
});

test('a home folder spelled into a folder inside one nobody may search, and back out, gives no second place to look for names', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // Spelled into a folder this user may not search and back out of it, the home folder opens for
  // no tool as typed, so only its flattened name is a place a tool reads settings from.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'home-through-shut-')));
  const ws = path.join(r, 'ws');
  const shut = path.join(r, 'real', 'shut');
  for (const d of [path.join(r, 'real', 'deep'), path.join(shut, 'x'), path.join(r, 'real', 'home2', '.claude'), path.join(r, 'dots'), ws]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'real', 'deep'), path.join(r, 'lnk'));
  fs.symlinkSync(path.join(r, 'dots', 'system.json'), path.join(r, 'real', 'home2', '.claude', 'settings.json'));
  const both = async (home, p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(shut, 0o000);
  try {
    // Without the detour the system puts this home at real/home2, whose settings name is followed.
    assert.deepStrictEqual(await both([r, 'lnk', '..', 'home2'].join(path.sep), path.join(r, 'dots', 'system.json')), ['force_ask', 'deny']);
    const detour = [r, 'lnk', '..', 'shut', 'x', '..', '..', 'home2'].join(path.sep);
    assert.deepStrictEqual(await both(detour, path.join(r, 'dots', 'system.json')), ['allow', 'allow']);
  } finally {
    fs.chmodSync(shut, 0o755);
  }
});

test('from a working folder behind a folder nobody may search, a led-to file is refused by its own path and a path that lands beside it is allowed', { skip: process.getuid && process.getuid() === 0 }, async () => {
  // A relative working folder is read as written, and here that puts it behind a folder this
  // user may not search. Typed from there, a path that steps back out of the folder opens
  // nothing; flattened first, it lands on an ordinary file.
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'relative-behind-shut-')));
  const home = path.join(r, 'home');
  const shut = path.join(r, 'elsewhere', 'shut');
  const led = path.join(r, 'elsewhere', 'other', 'f.json');
  for (const d of [path.join(home, '.claude'), path.join(r, 'elsewhere', 'inner'), path.join(shut, 'ws2'), path.dirname(led)]) {
    fs.mkdirSync(d, { recursive: true });
  }
  fs.symlinkSync(path.join(r, 'elsewhere', 'inner'), path.join(r, 'hl'));
  fs.symlinkSync(led, path.join(home, '.claude', 'settings.json'));
  const cwd = ['hl', '..', 'shut', 'ws2'].join(path.sep);
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd, workspacePaths: [path.join(shut, 'ws2')] });
    const out = [];
    for (const env of [{ ...BASE, HOME: home }, { ...ADAPTER, HOME: home }]) {
      const res = await runHook(JS, payload, { env, cwd: r });
      assert.strictEqual(res.code, 0, res.stderr);
      out.push(JSON.parse(res.stdout).decision);
    }
    return out;
  };
  fs.chmodSync(shut, 0o000);
  try {
    // By its own path the file is the one the settings name leads to.
    assert.deepStrictEqual(await both(led), ['force_ask', 'deny']);
    // Flattened first, this lands on other/f.json beside the link, which no name leads to.
    assert.deepStrictEqual(await both(['..', '..', 'other', 'f.json'].join(path.sep)), ['allow', 'allow']);
  } finally {
    fs.chmodSync(shut, 0o755);
  }
});

test('a settings name that leads into a folder nobody may search protects its file from a working folder behind another such folder', { skip: process.getuid && process.getuid() === 0 }, async () => {
  const r = fs.realpathSync(fs.mkdtempSync(path.join(root, 'two-shut-')));
  const home = path.join(r, 'home');
  const shut = path.join(r, 'shut');
  const ws = path.join(shut, 'ws');
  const other = path.join(r, 'other');
  const led = path.join(other, 'inner', 'file.json');
  for (const d of [path.join(home, '.claude'), ws, path.dirname(led)]) fs.mkdirSync(d, { recursive: true });
  fs.symlinkSync(led, path.join(home, '.claude', 'settings.json'));
  const both = async (p) => {
    const payload = call('write_file', { Path: p, Content: 'x' }, { cwd: ws, workspacePaths: [ws] });
    return [(await decide(payload, { ...BASE, HOME: home })).decision, (await decide(payload, { ...ADAPTER, HOME: home })).decision];
  };
  fs.chmodSync(shut, 0o000);
  fs.chmodSync(other, 0o000);
  try {
    assert.deepStrictEqual(await both(led), ['force_ask', 'deny']);
    assert.deepStrictEqual(await both(path.join(other, 'inner', 'beside.json')), ['allow', 'allow']);
    assert.deepStrictEqual(await both(path.join(r, 'notes.md')), ['allow', 'allow']);
  } finally {
    fs.chmodSync(shut, 0o755);
    fs.chmodSync(other, 0o755);
  }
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
        env: { ...process.env, ...BASE, PAPERCUT_STORE: '/dev/null' },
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
  const env = { PATH: empty, HOME: miseHome, TMPDIR: TMP, PAPERCUT_STORE: '/dev/null' };
  // Use a harmless payload; when PATH has no node, the mise shim should run agy-guard.js
  // (or if /usr/bin/node exists on host, either real node still produces allow — check not fallback).
  const out = await runSh(JSON.stringify(cmd('ls')), env);
  assert.strictEqual(out.code, 0);
  const parsed = JSON.parse(out.stdout);
  assert.strictEqual(parsed.decision, 'allow', out.stdout);
});

test('HOV_ADVISE_CHILD=1 denies every tool call unconditionally, including read-only fast-path and MCP', async () => {
  const adviseEnv = { ...BASE, HOV_ADVISE_CHILD: '1' };
  const payloads = [
    call('read_file', { Path: path.join(WS, 'README.md') }),
    call('grep_search', { Query: 'token', SearchPath: WS }),
    call('search_web', { query: 'example' }),
    call('call_mcp_tool', { ServerName: 'chrome_devtools', ToolName: 'list_pages', Arguments: {} }),
    cmd('ls -la'),
    write(path.join(WS, 'notes.txt')),
  ];
  for (const p of payloads) {
    const out = await decide(p, adviseEnv);
    assert.strictEqual(out.decision, 'deny', `expected deny for ${p.toolCall.name}, got ${JSON.stringify(out)}`);
    assert.match(out.reason, /HOV_ADVISE_CHILD=1/);
  }
  // Launcher fallback with missing node also fails closed as deny under HOV_ADVISE_CHILD=1
  const empty = path.join(root, 'empty-bin-advise');
  fs.mkdirSync(empty, { recursive: true });
  const shOut = await runSh(JSON.stringify(call('read_file', { Path: '/etc/hosts' })), {
    PATH: empty,
    HOME,
    HOV_AGY_NODE_CANDIDATES: path.join(root, 'no-node-here'),
    HOV_ADVISE_CHILD: '1',
  });
  assert.strictEqual(shOut.code, 0);
  assert.strictEqual(JSON.parse(shOut.stdout).decision, 'deny');
});
