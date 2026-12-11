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
