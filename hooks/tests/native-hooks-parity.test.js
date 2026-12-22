'use strict';
/**
 * Phase 1 native hook parity, manifest closure, and launcher fallback suite (#1218).
 *
 * Always runs under Node (`bash hooks/tests/run.sh`) to verify:
 *   1. Manifest require-graph closure (`NATIVE_HOOK_SOURCES` == exact transitive
 *      local require() graph of `hooks/bin/hov-hooks.js`), hash determinism, and
 *      pinned archive SHA-256 digests.
 *   2. `hooks/lib/stdin-read.js` and `hooks/bin/hov-hooks.js` CLI contract,
 *      closed-fd-0 fail-open, 2 MiB stdin drain, and `bash-all` precedence lattice.
 *   3. `hooks/bin/node-hook` native dispatch and automatic Node fallback across
 *      both `/bin/sh` and `bash --posix` (kill switches, mtime staleness, deleted
 *      files, checkout/worktree `-ef` mismatch, symlinked ~/.claude/hooks,
 *      CLAUDE_PLUGIN_ROOT, extra argv, env-leak hardening, closed fd 0).
 *
 * When `HOV_NATIVE_TEST_BIN` points to a compiled `hov-hooks` binary (set in CI
 * and local native verification), ALSO runs:
 *   4. Full byte-for-byte subprocess differential matrix (Node vs compiled binary)
 *      across the guard routes + `bash-all`, comparing stdout, stderr, exit code,
 *      seam heartbeat guard labels, papercut records, and shape-rewrite script files.
 *   5. End-to-end `hooks/bin/node-hook` -> compiled binary verification proving
 *      0 Node/shim starts and byte-identical output vs `HOV_NATIVE_HOOKS=0`.
 */

const { test } = require('node:test');
const assert = require('node:assert');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');

const { buildEnv, mkTmp, rmTmp } = require('./lib/harness');
const manifest = require('../lib/native-hooks-manifest');
const nativeTargets = require('../../lib/native-targets');
const hovHooks = require('../bin/hov-hooks');
const { trailingIncompleteUtf8Bytes } = require('../lib/stdin-read');

const HOOKS_DIR = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(HOOKS_DIR, '..');
const BUILD_SCRIPT = path.join(REPO_ROOT, 'scripts', 'build-native-hooks.mjs');
const MULTI_BUILD_SCRIPT = path.join(REPO_ROOT, 'scripts', 'build-native.mjs');
const TARGETS_LIB = path.join(REPO_ROOT, 'lib', 'native-targets.js');
const DISPATCH_LIB = path.join(HOOKS_DIR, 'lib', 'native-dispatch.sh');
const STATUSLINE_DIR = path.join(REPO_ROOT, 'statusline-stack');
const PAPERCUT_PLUGIN_DIR = path.join(REPO_ROOT, 'plugins', 'papercut');
const WSL_CDP_PLUGIN_DIR = path.join(REPO_ROOT, 'plugins', 'wsl-cdp');
const HOV_HOOKS_ROUTES = nativeTargets.serializeTargetRoutes(nativeTargets.TARGETS['hov-hooks']);
const LAUNCHER = path.join(HOOKS_DIR, 'bin', 'node-hook');
const AGY_LAUNCHER = path.join(HOOKS_DIR, 'agy', 'agy-guard.sh');
const HOV_HOOKS_JS = path.join(HOOKS_DIR, 'bin', 'hov-hooks.js');
const REAL_NODE = process.execPath;

const SHELLS = [['/bin/sh']];
if (fs.existsSync('/bin/bash')) SHELLS.push(['/bin/bash', '--posix']);

function runClosedFd0(argv, env) {
  return spawnSync('/bin/sh', ['-c', 'exec "$@" <&-', 'closer', ...argv], {
    env,
    encoding: 'utf8',
    timeout: 10000,
  });
}

// ---------------------------------------------------------------------------
// 1. Manifest closure & digest pinning
// ---------------------------------------------------------------------------

test('manifest: NATIVE_HOOK_SOURCES matches the exact transitive local require() graph of hov-hooks.js', () => {
  const traced = nativeTargets.traceTargetSources(HOOKS_DIR, 'bin/hov-hooks.js');
  assert.deepStrictEqual(manifest.NATIVE_HOOK_SOURCES, traced);
  assert.deepStrictEqual([...manifest.NATIVE_HOOK_SOURCES].sort(), manifest.NATIVE_HOOK_SOURCES);
  assert.ok(!manifest.NATIVE_HOOK_SOURCES.includes('lib/utils.js'), 'commented-out retired require(./utils) must not be traced');
});

test('manifest: SCRIPTC_ARCHIVES pins 64-hex SHA-256 digests for all 4 supported targets', () => {
  assert.match(manifest.SCRIPTC_VERSION, /^\d+\.\d+\.\d+$/);
  for (const key of ['darwin-arm64', 'darwin-x64', 'linux-arm64-gnu', 'linux-x64-gnu']) {
    const entry = manifest.SCRIPTC_ARCHIVES[key];
    assert.ok(entry, `missing archive entry for ${key}`);
    assert.ok(entry.asset.includes(manifest.SCRIPTC_VERSION), `${key} asset includes version`);
    assert.match(entry.sha256, /^[0-9a-f]{64}$/, `${key} sha256 format`);
  }
});

test('manifest: computeSourceHash is deterministic and changes on single-byte source edit', () => {
  const h1 = manifest.computeSourceHash(HOOKS_DIR);
  const h2 = manifest.computeSourceHash(HOOKS_DIR);
  assert.match(h1, /^[0-9a-f]{64}$/);
  assert.strictEqual(h1, h2);

  const tmp = mkTmp('manifest-hash-');
  try {
    for (const rel of manifest.NATIVE_HOOK_SOURCES) {
      const dst = path.join(tmp, rel);
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.copyFileSync(path.join(HOOKS_DIR, rel), dst);
    }
    assert.strictEqual(manifest.computeSourceHash(tmp), h1);
    const touched = path.join(tmp, 'lib', 'stdin-read.js');
    fs.appendFileSync(touched, '\n// touch\n');
    assert.notStrictEqual(manifest.computeSourceHash(tmp), h1);
  } finally {
    rmTmp(tmp);
  }
});

// ---------------------------------------------------------------------------
// 2. hov-hooks.js CLI, stdin-read, and bash-all precedence lattice
// ---------------------------------------------------------------------------

test('hov-hooks.js: --version, --list, and unknown subcommand exit contract', () => {
  const env = buildEnv();
  const ver = spawnSync(REAL_NODE, [HOV_HOOKS_JS, '--version'], { env, encoding: 'utf8' });
  assert.strictEqual(ver.status, 0);
  assert.strictEqual(ver.stdout, 'hov-hooks 1 (node)\n');
  assert.strictEqual(ver.stderr, '');

  const list = spawnSync(REAL_NODE, [HOV_HOOKS_JS, '--list'], { env, encoding: 'utf8' });
  assert.strictEqual(list.status, 0);
  assert.deepStrictEqual(list.stdout.trim().split('\n'), hovHooks.SUBCOMMANDS);

  const bad = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'no-such-guard'], { env, input: '{}', encoding: 'utf8' });
  assert.strictEqual(bad.status, 2);
  assert.strictEqual(bad.stdout, '');
  assert.match(bad.stderr, /unknown subcommand 'no-such-guard'/);
});

test('hov-hooks.js: closed fd 0 exits 0 cleanly without hanging or stderr noise', () => {
  const r = runClosedFd0([REAL_NODE, HOV_HOOKS_JS, 'grep-cost-guard'], buildEnv());
  assert.strictEqual(r.status, 0, r.stderr);
  assert.strictEqual(r.signal, null);
  assert.strictEqual(r.stdout, '');
  assert.strictEqual(r.stderr, '');
});

test('hov-hooks.js: 2 MiB stdin drains past the 1 MiB cap cleanly', () => {
  const big = JSON.stringify({
    tool_name: 'Bash',
    tool_input: { command: `echo ${'a'.repeat(2 * 1024 * 1024)}` },
  });
  const r = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'grep-cost-guard'], {
    env: buildEnv(),
    input: big,
    encoding: 'utf8',
    timeout: 15000,
  });
  assert.strictEqual(r.status, 0, r.stderr);
  assert.strictEqual(r.stdout, '');
  assert.strictEqual(r.stderr, '');
});

test('hov-hooks.js: runBashAll honors decision precedence (deny > ask > rewrite > pass) and hook flags', () => {
  const mkPayload = (command) => JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    cwd: '/tmp',
    session_id: 'bash-all-lattice-01',
    tool_input: { command },
  });

  // Pass
  const passIn = mkPayload('ls -la');
  assert.strictEqual(hovHooks.runBashAll(passIn), passIn);

  // Rewrite (heavy-job-admission wraps a build)
  const rwOut = hovHooks.runBashAll(mkPayload('pnpm build'));
  assert.strictEqual(hovHooks.classifyOutput(rwOut, '').rank, 2, `expected rewrite, got ${rwOut}`);

  // Ask beats rewrite: discord write + a build in one compound command
  const askBeatRw = hovHooks.runBashAll(
    mkPayload('pnpm build && discord-cli send --channel 123456 --text hi'),
  );
  assert.strictEqual(hovHooks.classifyOutput(askBeatRw, '').rank, 3, `expected ask > rewrite, got ${askBeatRw}`);

  // Deny beats ask + rewrite: git push --force + discord write + a build
  const denyBeatAsk = hovHooks.runBashAll(
    mkPayload('git push --force origin main && discord-cli send --channel 123456 --text hi && pnpm build'),
  );
  assert.strictEqual(hovHooks.classifyOutput(denyBeatAsk, '').rank, 4, `expected deny > ask, got ${denyBeatAsk}`);

  // HOOK_DISABLED=pre:git-guard disables git-guard in `git-guard` and `bash-all`, not `git-guard-raw`
  const forcePush = mkPayload('git push --force origin main');
  const disabledEnv = buildEnv({ HOOK_DISABLED: 'pre:git-guard' });
  const rFlagged = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'git-guard'], { env: disabledEnv, input: forcePush, encoding: 'utf8' });
  assert.strictEqual(rFlagged.status, 0);
  assert.strictEqual(rFlagged.stdout, '', 'HOOK_DISABLED=pre:git-guard must silence git-guard');

  const rBashAll = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'bash-all'], { env: disabledEnv, input: forcePush, encoding: 'utf8' });
  assert.strictEqual(rBashAll.status, 0);
  assert.strictEqual(rBashAll.stdout, '', 'HOOK_DISABLED=pre:git-guard must silence git-guard inside bash-all');

  const rRaw = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'git-guard-raw'], { env: disabledEnv, input: forcePush, encoding: 'utf8' });
  assert.strictEqual(rRaw.status, 0);
  assert.strictEqual(hovHooks.classifyOutput(rRaw.stdout, forcePush).rank, 4, 'git-guard-raw ignores hook-flags');

  // BASH_ALL_SCRIPTS lists the 6 Bash-only guards bash-all runs
  assert.strictEqual(hovHooks.BASH_ALL_SCRIPTS.length, 6);
  for (const rel of hovHooks.BASH_ALL_SCRIPTS) {
    assert.ok(manifest.NATIVE_HOOK_SOURCES.includes(rel), `BASH_ALL_SCRIPTS member missing from manifest: ${rel}`);
  }

  // runner-guard & pgrep-self-match-guard are enforced inside 6-in-1 bash-all (incl. JSON unicode escapes)
  const rgDeny = hovHooks.runBashAll(mkPayload('kill -9 -1226368'));
  assert.strictEqual(hovHooks.classifyOutput(rgDeny, '').rank, 4, `expected runner-guard deny, got ${rgDeny}`);
  assert.match(rgDeny, /negative PID/);

  const rgEscDeny = hovHooks.runBashAll('{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"/tmp","session_id":"bash-all-esc","tool_input":{"command":"\\u006bill -9 -1226368"}}');
  assert.strictEqual(hovHooks.classifyOutput(rgEscDeny, '').rank, 4, `expected escaped runner-guard deny, got ${rgEscDeny}`);

  const rgAllow = hovHooks.runBashAll(mkPayload('ALLOW_RUNNER_CTL=1 sudo systemctl restart actions.runner.org.r1.service'));
  assert.strictEqual(hovHooks.classifyOutput(rgAllow, '').rank, 1, `expected runner-guard allow, got ${rgAllow}`);

  const denyBeatsRunnerAllow = hovHooks.runBashAll(
    mkPayload('ALLOW_RUNNER_CTL=1 sudo systemctl restart actions.runner.org.r1.service && git push --force origin main'),
  );
  assert.strictEqual(hovHooks.classifyOutput(denyBeatsRunnerAllow, '').rank, 4, `expected deny > allow, got ${denyBeatsRunnerAllow}`);

  if (process.platform === 'linux') {
    const psgDeny = hovHooks.runBashAll(mkPayload('until ! pgrep -f zzqq-bashall; do sleep 5; done'));
    assert.strictEqual(hovHooks.classifyOutput(psgDeny, '').rank, 4, `expected pgrep-self-match-guard deny, got ${psgDeny}`);
    assert.match(psgDeny, /matches the command that runs it/);

    const psgEscDeny = hovHooks.runBashAll('{"hook_event_name":"PreToolUse","tool_name":"Bash","cwd":"/tmp","session_id":"bash-all-esc","tool_input":{"command":"until ! \\u0070grep -f zzqq-bashall; do sleep 5; done"}}');
    assert.strictEqual(hovHooks.classifyOutput(psgEscDeny, '').rank, 4, `expected escaped pgrep deny, got ${psgEscDeny}`);
  }

  const minimalEnv = buildEnv({ HOOK_PROFILE: 'minimal' });
  const rMin = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'git-guard'], { env: minimalEnv, input: forcePush, encoding: 'utf8' });
  assert.strictEqual(rMin.status, 0);
  assert.strictEqual(rMin.stdout, '', 'HOOK_PROFILE=minimal must silence git-guard');
});

// Commands grep-cost-guard refused or rewrote and shape-rewrite rewrote. bash-all
// runs neither any more; their own routes still do, for anyone who registers one.
const RETIRED_FROM_BASH_ALL = [
  { route: 'grep-cost-guard', rank: 4, command: "grep -E '.{0,200}foo.{0,200}' a.txt" },
  { route: 'grep-cost-guard', rank: 4, command: 'grep -f patterns.txt a.txt' },
  { route: 'grep-cost-guard', rank: 2, command: 'grep -E "$PAT" a.txt' },
  { route: 'shape-rewrite', rank: 2, command: 'echo $(date)' },
  { route: 'shape-rewrite', rank: 2, command: 'cat <<EOF\nhi\nEOF' },
  { route: 'shape-rewrite', rank: 2, command: 'for f in a b; do echo "$f"; done' },
];

test('hov-hooks.js: bash-all neither refuses nor rewrites for the two retired guards; their routes still do', () => {
  const base = mkTmp('retired-routes-');
  try {
    const cwd = path.join(base, 'repo', '.claude', 'worktrees', 'demo');
    fs.mkdirSync(cwd, { recursive: true });
    for (const c of RETIRED_FROM_BASH_ALL) {
      const stdin = JSON.stringify({
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        cwd,
        session_id: 'retired-01',
        tool_use_id: 'toolu_retired01',
        scratchpad_dir: path.join(base, 'scratch'),
        tool_input: { command: c.command },
      });
      const run = (sub) => spawnSync(REAL_NODE, [HOV_HOOKS_JS, sub], { env: buildEnv({ HOME: base, CLAUDE_JOB_DIR: base }), input: stdin, encoding: 'utf8' });
      const all = run('bash-all');
      assert.strictEqual(all.status, 0, all.stderr);
      assert.strictEqual(all.stdout, '', `bash-all must pass ${c.command} through`);
      const own = run(c.route);
      assert.strictEqual(hovHooks.classifyOutput(own.stdout, stdin).rank, c.rank, `${c.route} on ${c.command}: ${own.stdout}`);
    }
  } finally {
    rmTmp(base);
  }
});

// ---------------------------------------------------------------------------
// 3. node-hook native dispatch & staleness/fallback contract (both sh & bash)
// ---------------------------------------------------------------------------

function makeStubWorld() {
  const base = mkTmp('node-hook-native-');
  const realHooks = path.join(base, 'repo', 'hooks');
  const otherHooks = path.join(base, 'worktree', 'hooks');
  for (const dir of [realHooks, otherHooks]) {
    fs.mkdirSync(path.join(dir, 'PreToolUse'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'SessionStart'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'PreCompact'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'bin'), { recursive: true });
    fs.mkdirSync(path.join(dir, 'lib'), { recursive: true });
    for (const f of [
      'PreToolUse/grep-cost-guard.js',
      'PreToolUse/heavy-job-admission.js',
      'PreToolUse/whatsapp-guard.js',
      'PreToolUse/shape-rewrite.js',
      'PreToolUse/git-guard.js',
      'PreToolUse/other-guard.js',
      'SessionStart/gateway-models-refresh.js',
      'PreCompact/compact-preserve.js',
      'bin/hov-hooks.js',
      'run-with-flags.js',
      'lib/stdin-read.js',
    ]) {
      fs.writeFileSync(path.join(dir, f), '// stub\n');
    }
  }
  const home = path.join(base, 'home');
  fs.mkdirSync(path.join(home, '.claude', '.hov-stack', 'bin'), { recursive: true });
  fs.symlinkSync(realHooks, path.join(home, '.claude', 'hooks'));

  // Fake mise shim + fake real node
  const shimsDir = path.join(base, 'mise', 'shims');
  const realNodeDir = path.join(base, 'real-bin');
  fs.mkdirSync(shimsDir, { recursive: true });
  fs.mkdirSync(realNodeDir, { recursive: true });
  fs.writeFileSync(
    path.join(shimsDir, 'node'),
    '#!/bin/sh\necho hit >> "$SHIM_LOG"\nprintf "SHIM:%s\\n" "$*"\n',
    { mode: 0o755 },
  );
  fs.writeFileSync(
    path.join(realNodeDir, 'node'),
    '#!/bin/sh\necho hit >> "$NODE_LOG"\nprintf "NODE:%s|IN=%s" "$*" "$(cat; echo x)"\n',
    { mode: 0o755 },
  );

  // Set source file mtimes to T - 60s so the native binary at T is strictly newer.
  const past = new Date(Date.now() - 60000);
  const tracked = [
    'PreToolUse/grep-cost-guard.js',
    'PreToolUse/heavy-job-admission.js',
    'PreToolUse/whatsapp-guard.js',
    'PreToolUse/shape-rewrite.js',
    'PreToolUse/git-guard.js',
    'lib/stdin-read.js',
  ];
  for (const rel of tracked) {
    fs.utimesSync(path.join(realHooks, rel), past, past);
  }

  const binDir = path.join(home, '.claude', '.hov-stack', 'bin');
  const binPath = path.join(binDir, 'hov-hooks');
  const genDir = path.join(binDir, '.hov-hooks.gen-stub-01');
  fs.mkdirSync(genDir, { recursive: true });
  const exePath = path.join(genDir, 'hov-hooks');
  fs.writeFileSync(
    exePath,
    '#!/bin/sh\nprintf "NATIVE:%s|DIR=%s|NODE=%s|IN=%s" "$1" "$HOV_HOOKS_DIR" "$HOV_NODE_BIN" "$(cat; echo x)"\n',
    { mode: 0o755 },
  );
  fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(realHooks)}\n`);
  fs.writeFileSync(path.join(genDir, 'files'), `${tracked.join('\n')}\n`);
  fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
  fs.writeFileSync(`${binPath}.current`, `${genDir}\n`);

  const env = buildEnv({
    HOME: home,
    PATH: `${shimsDir}:${realNodeDir}:/usr/bin:/bin`,
    SHIM_LOG: path.join(base, 'shim.log'),
    NODE_LOG: path.join(base, 'node.log'),
  });
  return { base, home, realHooks, otherHooks, realNodeDir, binPath, genDir, exePath, tracked, env };
}

test('node-hook native dispatch: all 5 registered Bash guards exec hov-hooks via symlinked ~/.claude/hooks with 0 node/shim calls', () => {
  const w = makeStubWorld();
  try {
    const linkHooks = path.join(w.home, '.claude', 'hooks');
    const cases = [
      ['bash-all', [`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], path.join(w.realNodeDir, 'node')],
      ['grep-cost-guard', [`${linkHooks}/PreToolUse/grep-cost-guard.js`], ''],
      ['heavy-job-admission', [`${linkHooks}/PreToolUse/heavy-job-admission.js`], path.join(w.realNodeDir, 'node')],
      ['whatsapp-guard', [`${linkHooks}/PreToolUse/whatsapp-guard.js`], ''],
      ['shape-rewrite', [`${linkHooks}/PreToolUse/shape-rewrite.js`], ''],
      ['git-guard', [`${linkHooks}/run-with-flags.js`, 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], ''],
      ['gateway-models-refresh', [`${linkHooks}/SessionStart/gateway-models-refresh.js`], ''],
      ['compact-preserve', [`${linkHooks}/PreCompact/compact-preserve.js`], path.join(w.realNodeDir, 'node')],
    ];
    for (const sh of SHELLS) {
      for (const [sub, args, wantNode] of cases) {
        const input = `{"guard":"${sub}"}\n\n`;
        const r = spawnSync(sh[0], [...sh.slice(1), LAUNCHER, ...args], {
          env: w.env,
          input,
          encoding: 'utf8',
        });
        assert.strictEqual(r.status, 0, `${sh.join(' ')} ${sub}: ${r.stderr}`);
        assert.strictEqual(
          r.stdout,
          `NATIVE:${sub}|DIR=${fs.realpathSync(w.realHooks)}|NODE=${wantNode}|IN=${input}x`,
          `${sh.join(' ')} ${sub}`,
        );
      }
    }
    assert.strictEqual(fs.existsSync(w.env.SHIM_LOG), false, 'mise shim must never run');
    assert.strictEqual(fs.existsSync(w.env.NODE_LOG), false, 'node must never run on fresh native dispatch');
  } finally {
    rmTmp(w.base);
  }
});

test('node-hook native fallback: kill switches, mtime staleness, deleted file, worktree mismatch, sidecars, extra argv, env leaks', () => {
  const w = makeStubWorld();
  try {
    const linkHooks = path.join(w.home, '.claude', 'hooks');
    const gcg = [`${linkHooks}/PreToolUse/grep-cost-guard.js`];
    const rwf = [`${linkHooks}/run-with-flags.js`, 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'];
    const payload = '{"a":1}\n';
    const run = (sh, args, extraEnv = {}) => spawnSync(sh[0], [...sh.slice(1), LAUNCHER, ...args], {
      env: { ...w.env, ...extraEnv },
      input: payload,
      encoding: 'utf8',
    });

    for (const sh of SHELLS) {
      const label = sh.join(' ');

      // 1. Kill switches force Node fallback
      for (const flag of ['0', 'false', 'FALSE', 'off', 'OFF', 'no', 'NO']) {
        const r = run(sh, gcg, { HOV_NATIVE_HOOKS: flag });
        assert.match(r.stdout, /^NODE:/, `${label} HOV_NATIVE_HOOKS=${flag}`);
      }

      // 2. Different checkout / worktree (-ef false) falls back to Node
      const wt = run(sh, [`${w.otherHooks}/PreToolUse/grep-cost-guard.js`]);
      assert.match(wt.stdout, /^NODE:/, `${label} worktree fallback`);

      // 3. CLAUDE_PLUGIN_ROOT, non-standard profiles, extra argv, or non-native hook fall back to Node
      assert.match(run(sh, rwf, { CLAUDE_PLUGIN_ROOT: '/custom' }).stdout, /^NODE:/, `${label} CLAUDE_PLUGIN_ROOT`);
      assert.match(run(sh, [...rwf.slice(0, 3), 'strict']).stdout, /^NODE:/, `${label} non-standard profiles`);
      assert.match(run(sh, [...gcg, '--extra']).stdout, /^NODE:/, `${label} extra argv`);
      assert.match(run(sh, [`${linkHooks}/bin/hov-hooks.js`, 'bash-all', '--extra']).stdout, /^NODE:/, `${label} bash-all extra argv`);
      assert.match(run(sh, [`${linkHooks}/bin/hov-hooks.js`, 'git-guard']).stdout, /^NODE:/, `${label} non-bash-all hov-hooks subcmd`);
      assert.match(run(sh, [`${linkHooks}/PreToolUse/other-guard.js`]).stdout, /^NODE:/, `${label} non-native guard`);

      // 4. Inherited _hn_* env vars cannot hijack dispatch or fake freshness
      const hijack = run(sh, [`${linkHooks}/PreToolUse/other-guard.js`], {
        _hn_nsub: 'grep-cost-guard',
        _hn_ndir: linkHooks,
        _hn_nok: '1',
        _hn_ncnt: '99',
        _hn_nbin: w.binPath,
        _hn_ngen: w.genDir,
        _hn_nexe: w.exePath,
      });
      assert.match(hijack.stdout, /^NODE:/, `${label} env leak cannot hijack non-native hook`);

      // 5. Closed fd 0 falls open cleanly to Node
      const closed = runClosedFd0([...sh, LAUNCHER, ...gcg], w.env);
      assert.strictEqual(closed.status, 0, `${label} closed fd 0: ${closed.stderr}`);
      assert.match(closed.stdout, /^NODE:/, `${label} closed fd 0 falls back to Node`);
    }

    // 6. Touching ANY tracked source file newer than the generation executable (-nt) forces fallback
    const future = new Date(Date.now() + 60000);
    const libFile = path.join(w.realHooks, 'lib', 'stdin-read.js');
    fs.utimesSync(libFile, future, future);
    for (const sh of SHELLS) {
      const r = run(sh, gcg);
      assert.match(r.stdout, /^NODE:/, `${sh.join(' ')} stale source mtime must fall back to Node`);
    }
    const past = new Date(Date.now() - 60000);
    fs.utimesSync(libFile, past, past);
    assert.match(run(SHELLS[0], gcg).stdout, /^NATIVE:grep-cost-guard\|/, 'restoring mtime re-enables native');

    // 7. Deleting a tracked source file forces fallback
    const saved = fs.readFileSync(libFile, 'utf8');
    fs.unlinkSync(libFile);
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'deleted source must fall back to Node');
    fs.writeFileSync(libFile, saved);
    fs.utimesSync(libFile, past, past);
    assert.match(run(SHELLS[0], gcg).stdout, /^NATIVE:grep-cost-guard\|/);

    // 8. Empty files sidecar forces fallback
    const savedFiles = fs.readFileSync(path.join(w.genDir, 'files'), 'utf8');
    fs.writeFileSync(path.join(w.genDir, 'files'), '\n');
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'empty files must fall back to Node');
    fs.writeFileSync(path.join(w.genDir, 'files'), savedFiles);

    // 9. Missing root sidecar forces fallback
    const savedRoot = fs.readFileSync(path.join(w.genDir, 'root'), 'utf8');
    fs.unlinkSync(path.join(w.genDir, 'root'));
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'missing root must fall back to Node');
    fs.writeFileSync(path.join(w.genDir, 'root'), savedRoot);

    // 10. Missing routes sidecar fails open cleanly to Node
    const savedRoutes = fs.readFileSync(path.join(w.genDir, 'routes'), 'utf8');
    fs.unlinkSync(path.join(w.genDir, 'routes'));
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'missing routes sidecar must fall back to Node');
    fs.writeFileSync(path.join(w.genDir, 'routes'), savedRoutes);

    // 11. Missing .current pointer forces fallback
    const savedPtr = fs.readFileSync(`${w.binPath}.current`, 'utf8');
    fs.unlinkSync(`${w.binPath}.current`);
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'missing .current pointer must fall back to Node');
    fs.writeFileSync(`${w.binPath}.current`, savedPtr);

    // 12. Non-executable binary forces fallback
    fs.chmodSync(w.exePath, 0o644);
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'non-executable binary must fall back to Node');
  } finally {
    rmTmp(w.base);
  }
});

test('stdin-read: trailingIncompleteUtf8Bytes & multibyte JSON >1 MiB bytes (<1 Mi chars) preserves guard decision', () => {
  // Unit checks for split multi-byte UTF-8 sequences at chunk boundaries
  assert.strictEqual(trailingIncompleteUtf8Bytes(Buffer.from('abc'), 3), 0);
  const cjk = Buffer.from('中', 'utf8'); // 3 bytes: E4 B8 AD
  assert.strictEqual(trailingIncompleteUtf8Bytes(cjk, 1), 1);
  assert.strictEqual(trailingIncompleteUtf8Bytes(cjk, 2), 2);
  assert.strictEqual(trailingIncompleteUtf8Bytes(cjk, 3), 0);
  const emoji = Buffer.from('😀', 'utf8'); // 4 bytes: F0 9F 98 80
  assert.strictEqual(trailingIncompleteUtf8Bytes(emoji, 1), 1);
  assert.strictEqual(trailingIncompleteUtf8Bytes(emoji, 2), 2);
  assert.strictEqual(trailingIncompleteUtf8Bytes(emoji, 3), 3);
  assert.strictEqual(trailingIncompleteUtf8Bytes(emoji, 4), 0);
  // Lone continuation / invalid lead byte must not be held back
  assert.strictEqual(trailingIncompleteUtf8Bytes(Buffer.from([0x80, 0x80, 0x80]), 3), 0);
  assert.strictEqual(trailingIncompleteUtf8Bytes(Buffer.from([0x61, 0xff]), 2), 0);

  // Valid multibyte JSON: ~420k CJK + emoji chars (~1.3 MiB UTF-8 bytes, < 1 Mi JS chars)
  // Straddles 20+ 64 KiB readSync boundaries and puts the dangerous git command AFTER 1 MiB bytes.
  const payload = JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    cwd: '/tmp',
    session_id: 'utf8-budget-01',
    padding: '中'.repeat(400000) + '😀'.repeat(10000),
    tool_input: { command: 'git push --force origin main' },
  });
  assert.ok(Buffer.byteLength(payload, 'utf8') > 1024 * 1024, 'payload must exceed 1 MiB raw bytes');
  assert.ok(payload.length < 1024 * 1024, 'payload must stay under 1 Mi UTF-16 code units');

  const env = buildEnv();
  const rDirect = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, 'PreToolUse', 'git-guard.js')], {
    env, input: payload, encoding: 'utf8', timeout: 15000,
  });
  const rDisp = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'git-guard-raw'], {
    env, input: payload, encoding: 'utf8', timeout: 15000,
  });
  assert.strictEqual(rDirect.status, 0);
  assert.strictEqual(rDisp.status, 0);
  assert.strictEqual(hovHooks.classifyOutput(rDirect.stdout, payload).rank, 4, 'direct guard must deny');
  assert.strictEqual(rDisp.stdout, rDirect.stdout, 'hov-hooks.js must preserve multibyte char budget');
});

test('hov-hooks.js: large (>200 KiB) piped rewrite output flushes completely without process.exit truncation', () => {
  // Exceeds the 64 KiB Linux pipe buffer by >3x so an immediate process.exit(0) truncates stdout.
  // Uses heavy-job-admission (whose original Node entrypoint drains stdout naturally without process.exit).
  const bigArg = 'file_'.repeat(42000); // ~210 KiB
  const payload = JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    cwd: '/tmp',
    session_id: 'big-stdout-01',
    tool_input: { command: `pnpm build -- ${bigArg}` },
  });
  const env = buildEnv({ HOV_HOOKS_DIR: HOOKS_DIR, HOV_NODE_BIN: REAL_NODE });
  const rDirect = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, 'PreToolUse', 'heavy-job-admission.js')], {
    env, input: payload, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, timeout: 15000,
  });
  const rDisp = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'heavy-job-admission'], {
    env, input: payload, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, timeout: 15000,
  });
  assert.strictEqual(rDirect.status, 0, rDirect.stderr);
  assert.strictEqual(rDisp.status, 0, rDisp.stderr);
  assert.ok(rDirect.stdout.length > 200000, `expected >200 KiB rewrite, got ${rDirect.stdout.length}`);
  assert.strictEqual(rDisp.stdout, rDirect.stdout, 'hov-hooks.js must drain complete >200 KiB stdout');
  assert.doesNotThrow(() => JSON.parse(rDisp.stdout));
});

test('build-native-hooks.mjs: atomic generations prevent cross-checkout mixup and mid-compile edits abort publication', () => {
  const base = mkTmp('builder-gen-test-');
  try {
    // Create two minimal isolated checkouts (A and B) sharing one output path.
    const makeCheckout = (name) => {
      const root = path.join(base, name);
      fs.mkdirSync(path.join(root, 'scripts'), { recursive: true });
      fs.copyFileSync(BUILD_SCRIPT, path.join(root, 'scripts', 'build-native-hooks.mjs'));
      fs.copyFileSync(MULTI_BUILD_SCRIPT, path.join(root, 'scripts', 'build-native.mjs'));
      fs.mkdirSync(path.join(root, 'lib'), { recursive: true });
      fs.copyFileSync(TARGETS_LIB, path.join(root, 'lib', 'native-targets.js'));
      fs.cpSync(path.join(REPO_ROOT, 'lib', 'native'), path.join(root, 'lib', 'native'), { recursive: true });
      fs.mkdirSync(path.join(root, 'hooks', 'lib'), { recursive: true });
      fs.copyFileSync(
        path.join(HOOKS_DIR, 'lib', 'native-hooks-manifest.js'),
        path.join(root, 'hooks', 'lib', 'native-hooks-manifest.js'),
      );
      fs.copyFileSync(DISPATCH_LIB, path.join(root, 'hooks', 'lib', 'native-dispatch.sh'));
      for (const rel of manifest.NATIVE_HOOK_SOURCES) {
        const dst = path.join(root, 'hooks', rel);
        fs.mkdirSync(path.dirname(dst), { recursive: true });
        fs.copyFileSync(path.join(HOOKS_DIR, rel), dst);
      }
      return root;
    };

    const checkoutA = makeCheckout('checkout-a');
    const checkoutB = makeCheckout('checkout-b');
    const outDir = path.join(base, 'out');
    const outPath = path.join(outDir, 'hov-hooks');

    // Fake compiler + fake linker so the real build-native-hooks.mjs publication logic runs in <200ms.
    const fakeBin = path.join(base, 'fake-tools');
    fs.mkdirSync(fakeBin, { recursive: true });
    const fakeRt = path.join(base, 'fake-rt');
    fs.mkdirSync(fakeRt, { recursive: true });
    const fakeScriptc = path.join(fakeBin, 'scriptc');
    fs.writeFileSync(
      fakeScriptc,
      `#!${REAL_NODE}\n` +
      `const fs = require('node:fs');\n` +
      `const args = process.argv.slice(2);\n` +
      `if (args[0] === '--version') { console.log(${JSON.stringify(manifest.SCRIPTC_VERSION)}); process.exit(0); }\n` +
      `if (args[0] === 'coverage') { process.exit(0); }\n` +
      `if (args[0] === 'build') {\n` +
      `  const oIdx = args.indexOf('-o');\n` +
      `  const obj = args[oIdx + 1];\n` +
      `  fs.writeFileSync(obj, process.env.FAKE_TAG || 'A');\n` +
      `  if (process.env.FAKE_EDIT_DURING_BUILD) {\n` +
      `    fs.appendFileSync(process.env.FAKE_EDIT_DURING_BUILD, '\\n// edited mid-compile\\n');\n` +
      `  }\n` +
      `  if (process.env.FAKE_FAIL_BUILD === '1') { console.error('simulated build failure'); process.exit(1); }\n` +
      `  console.log(JSON.stringify({\n` +
      `    schema: 'scriptc.native-link-info.v1',\n` +
      `    target: { name: 'x86_64-linux-gnu' },\n` +
      `    program: { object: obj },\n` +
      `    runtime_pack: { root: ${JSON.stringify(fakeRt)}, objects: [], archives: [] },\n` +
      `    link: { driver_flags: [], system_libraries: [], frameworks: [] },\n` +
      `  }));\n` +
      `  process.exit(0);\n` +
      `}\n`,
      { mode: 0o755 },
    );
    const fakeClang = path.join(fakeBin, 'clang');
    fs.writeFileSync(
      fakeClang,
      `#!${REAL_NODE}\n` +
      `const fs = require('node:fs');\n` +
      `const args = process.argv.slice(2);\n` +
      `const oIdx = args.indexOf('-o');\n` +
      `const out = args[oIdx + 1];\n` +
      `const tag = process.env.FAKE_TAG || 'A';\n` +
      `fs.writeFileSync(out, '#!/bin/sh\\nif [ "$1" = "--version" ]; then echo "hov-hooks 1 (scriptc)"; exit 0; fi\\necho "GEN:' + tag + ':$1"\\n', { mode: 0o755 });\n`,
      { mode: 0o755 },
    );

    const toolEnv = (extra = {}) => buildEnv({
      PATH: `${fakeBin}:/usr/bin:/bin`,
      ...extra,
    });

    // 1. Clean build from checkout A publishes generation A.
    const buildA = spawnSync(
      REAL_NODE,
      [path.join(checkoutA, 'scripts', 'build-native-hooks.mjs'), '--scriptc', fakeScriptc, '--no-strip', '--out', outPath],
      { env: toolEnv({ FAKE_TAG: 'A' }), encoding: 'utf8' },
    );
    assert.strictEqual(buildA.status, 0, buildA.stderr);
    const genA = fs.readFileSync(`${outPath}.current`, 'utf8').trim();
    assert.ok(fs.existsSync(path.join(genA, 'hov-hooks')));

    const checkA = spawnSync(
      REAL_NODE,
      [path.join(checkoutA, 'scripts', 'build-native-hooks.mjs'), '--check', '--out', outPath],
      { env: toolEnv(), encoding: 'utf8' },
    );
    assert.strictEqual(checkA.status, 0, checkA.stderr);

    // 2. Mid-compile source edit in checkout B MUST abort publication and leave generation A intact.
    const targetB = path.join(checkoutB, 'hooks', 'lib', 'stdin-read.js');
    const buildBAborted = spawnSync(
      REAL_NODE,
      [path.join(checkoutB, 'scripts', 'build-native-hooks.mjs'), '--scriptc', fakeScriptc, '--no-strip', '--out', outPath],
      { env: toolEnv({ FAKE_TAG: 'B', FAKE_EDIT_DURING_BUILD: targetB }), encoding: 'utf8' },
    );
    assert.notStrictEqual(buildBAborted.status, 0, 'mid-compile edit must abort build');
    assert.match(buildBAborted.stderr, /source (changed|file .* modified) during build/i);
    assert.strictEqual(fs.readFileSync(`${outPath}.current`, 'utf8').trim(), genA, 'aborted build must keep previous .current pointer');

    // Verify launcher for checkout B falls back to Node (NEVER executes checkout A's binary!).
    const fakeNodeDir = path.join(base, 'fallback-node');
    fs.mkdirSync(fakeNodeDir, { recursive: true });
    fs.writeFileSync(path.join(fakeNodeDir, 'node'), '#!/bin/sh\necho "NODE_FALLBACK"\n', { mode: 0o755 });
    const runB = spawnSync('/bin/sh', [LAUNCHER, path.join(checkoutB, 'hooks', 'PreToolUse', 'grep-cost-guard.js')], {
      env: buildEnv({ PATH: `${fakeNodeDir}:/usr/bin:/bin`, HOV_NATIVE_BIN: outPath }),
      input: '{}',
      encoding: 'utf8',
    });
    assert.strictEqual(runB.stdout.trim(), 'NODE_FALLBACK', 'checkout B must never execute checkout A generation');

    // Verify checkout A still dispatches natively to generation A.
    const runA = spawnSync('/bin/sh', [LAUNCHER, path.join(checkoutA, 'hooks', 'PreToolUse', 'grep-cost-guard.js')], {
      env: buildEnv({ PATH: `${fakeNodeDir}:/usr/bin:/bin`, HOV_NATIVE_BIN: outPath }),
      input: '{}',
      encoding: 'utf8',
    });
    assert.strictEqual(runA.stdout.trim(), 'GEN:A:grep-cost-guard', 'checkout A still executes generation A');

    // 3. Clean build from checkout B atomically switches .current to generation B.
    const buildB = spawnSync(
      REAL_NODE,
      [path.join(checkoutB, 'scripts', 'build-native-hooks.mjs'), '--scriptc', fakeScriptc, '--no-strip', '--out', outPath],
      { env: toolEnv({ FAKE_TAG: 'B' }), encoding: 'utf8' },
    );
    assert.strictEqual(buildB.status, 0, buildB.stderr);
    const genB = fs.readFileSync(`${outPath}.current`, 'utf8').trim();
    assert.notStrictEqual(genB, genA);
    const runBAfter = spawnSync('/bin/sh', [LAUNCHER, path.join(checkoutB, 'hooks', 'PreToolUse', 'grep-cost-guard.js')], {
      env: buildEnv({ PATH: `${fakeNodeDir}:/usr/bin:/bin`, HOV_NATIVE_BIN: outPath }),
      input: '{}',
      encoding: 'utf8',
    });
    assert.strictEqual(runBAfter.stdout.trim(), 'GEN:B:grep-cost-guard');

    // 4. Idempotent --if-stale skips compilation completely when already fresh
    //    (proves compiler is not even invoked: FAKE_FAIL_BUILD=1 stays exit 0).
    const idempB = spawnSync(
      REAL_NODE,
      [path.join(checkoutB, 'scripts', 'build-native.mjs'), '--target', 'hov-hooks', '--if-stale', '--scriptc', fakeScriptc, '--no-strip', '--out', outPath, '--json'],
      { env: toolEnv({ FAKE_TAG: 'B2', FAKE_FAIL_BUILD: '1' }), encoding: 'utf8' },
    );
    assert.strictEqual(idempB.status, 0, idempB.stderr);
    const idempJson = JSON.parse(idempB.stdout);
    assert.strictEqual(idempJson.ok, true);
    assert.strictEqual(idempJson.results[0].status, 'up-to-date');
    assert.strictEqual(fs.readFileSync(`${outPath}.current`, 'utf8').trim(), genB);

    // 5. --best-effort exits 0 cleanly when compiler is absent and target is missing.
    const bestEffort = spawnSync(
      REAL_NODE,
      [path.join(checkoutB, 'scripts', 'build-native.mjs'), '--target', 'hov-hooks', '--best-effort', '--tools-dir', path.join(base, 'empty-tools'), '--out', path.join(base, 'unbuilt', 'hov-hooks'), '--json'],
      { env: buildEnv({ PATH: '/usr/bin:/bin' }), encoding: 'utf8' },
    );
    assert.strictEqual(bestEffort.status, 0, bestEffort.stderr);
    assert.strictEqual(JSON.parse(bestEffort.stdout).skipped, true);
  } finally {
    rmTmp(base);
  }
});

// ---------------------------------------------------------------------------
// 4 & 5. Compiled binary byte-for-byte differential matrix + live node-hook E2E
//        (activated whenever HOV_NATIVE_TEST_BIN is set)
// ---------------------------------------------------------------------------

const NATIVE_BIN = process.env.HOV_NATIVE_TEST_BIN || '';

function normalizeDynamic(s, home, extra = []) {
  let out = String(s || '')
    .split(home).join('<HOME>')
    .replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z/g, '<TS>')
    .replace(/"ppid":\d+/g, '"ppid":<PID>')
    .replace(/"ts":\d+/g, '"ts":<EPOCH>');
  for (const [needle, repl] of extra) {
    out = out.split(needle).join(repl);
  }
  return out;
}

function readTreeRaw(dir) {
  const out = {};
  if (!fs.existsSync(dir)) return out;
  const walk = (rel = '') => {
    for (const name of fs.readdirSync(path.join(dir, rel)).sort()) {
      const r = rel ? `${rel}/${name}` : name;
      const abs = path.join(dir, r);
      const st = fs.lstatSync(abs);
      if (st.isDirectory()) walk(r);
      else out[r] = fs.readFileSync(abs, 'utf8');
    }
  };
  walk();
  return out;
}

test('compiled native binary: byte-identical differential matrix across the guard routes + bash-all', { skip: !NATIVE_BIN }, () => {
  assert.ok(fs.existsSync(NATIVE_BIN), `HOV_NATIVE_TEST_BIN not found: ${NATIVE_BIN}`);

  // Verify --version reports scriptc runtime
  const ver = spawnSync(NATIVE_BIN, ['--version'], { env: buildEnv(), encoding: 'utf8' });
  assert.strictEqual(ver.status, 0);
  assert.strictEqual(ver.stdout, 'hov-hooks 1 (scriptc)\n');

  // Fixture for heavy-job-admission low-memory pressure test
  const fxBase = mkTmp('native-diff-fx-');
  const procLow = path.join(fxBase, 'proc-low');
  fs.mkdirSync(procLow, { recursive: true });
  fs.writeFileSync(
    path.join(procLow, 'meminfo'),
    [
      'MemTotal:       16000000 kB',
      'MemFree:          100000 kB',
      'MemAvailable:     200000 kB',
      'SwapTotal:             0 kB',
      'SwapFree:              0 kB',
    ].join('\n') + '\n',
  );
  fs.writeFileSync(path.join(procLow, 'pressure_memory'), 'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n');

  // Fixture for whatsapp-guard binary sha256 verification (requires /tmp/ prefix)
  let wacliFx = null;
  if (fs.realpathSync('/tmp').startsWith('/tmp')) {
    const wRoot = fs.mkdtempSync('/tmp/hov-native-wacli-');
    const wBin = path.join(wRoot, 'wacli');
    const wContent = '#!/bin/sh\necho fake-wacli\n';
    fs.writeFileSync(wBin, wContent, { mode: 0o755 });
    const wSha = crypto.createHash('sha256').update(wContent).digest('hex');
    const wStore = path.join(wRoot, 'store');
    fs.mkdirSync(wStore, { recursive: true });
    wacliFx = { wRoot, wBin, wSha, wStore };
  }

  // Fixture for shape-rewrite worktree cwd
  const wtRoot = path.join(fxBase, 'repo', '.claude', 'worktrees', 'demo-native');
  fs.mkdirSync(wtRoot, { recursive: true });

  // Fixtures for hov-guard: stand-in checkers with one fixed answer each (no command
  // here is ever run), and an overlay env file that carries the switch.
  const hgChecker = (name, answer) => {
    const program = path.join(fxBase, name);
    fs.writeFileSync(program, `#!/bin/sh\ncat >/dev/null\nprintf '%s\\n' '${answer}'\n`, { mode: 0o755 });
    return program;
  };
  const hgRefuses = hgChecker('hov-guard-refuses', JSON.stringify({
    decision: 'deny',
    rule: 'home',
    message: 'hov-guard refused this command before it ran.\nIt would remove /home/user.',
  }));
  const hgAllows = hgChecker('hov-guard-allows', JSON.stringify({ decision: 'allow' }));
  const hgGarbage = hgChecker('hov-guard-garbage', 'not an answer');
  const hgOverlay = path.join(fxBase, 'hov-guard-overlay');
  fs.mkdirSync(hgOverlay, { recursive: true });
  fs.writeFileSync(path.join(hgOverlay, 'env'), "export HOV_GUARD_RM=on\nexport HOV_GUARD_COMMANDS='on'  # the command layer\n");
  const hgOn = { HOV_GUARD_COMMANDS: 'on' };
  const hgStandIn = path.join(fxBase, 'stand-in');
  fs.mkdirSync(hgStandIn);
  fs.writeFileSync(path.join(hgStandIn, 'rm'), '#!/bin/sh\nexit 1\n', { mode: 0o755 });
  // What a session with the stand-in has. The env file puts it on PATH from the switches it
  // inherits, so a hook that starts that shell without them cannot confirm it.
  const hgActive = { ...hgOn, CLAUDE_CODE_SESSION_ID: 'parity', HOV_GUARD_RM: 'on', HOV_GUARD_RM_DIR: hgStandIn, CLAUDE_ENV_FILE: path.join(HOOKS_DIR, '..', 'claude-env.sh') };
  // Refuses while it is told that nothing checks the removal, and allows it otherwise.
  const hgUnsure = path.join(fxBase, 'hov-guard-unsure');
  const hgUnchecked = JSON.stringify({ decision: 'deny', rule: 'unchecked', message: 'hov-guard refused this command before it ran.' });
  fs.writeFileSync(hgUnsure, `#!/bin/sh\nif grep -q '"noStandIn":true'; then printf '%s\\n' '${hgUnchecked}'; else echo '{"decision":"allow"}'; fi\n`, { mode: 0o755 });
  const viaAll = { sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'] };

  const bash = (command, over = {}) => JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    cwd: fxBase,
    session_id: 'diff-parity-01',
    tool_use_id: 'toolu_diff01',
    tool_input: { command },
    ...over,
  });

  const cases = [
    // --- grep-cost-guard ---
    { name: 'gcg: allow ls', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: bash('ls -la') },
    { name: 'gcg: deny paired bounded spans (Object.assign regression)', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: bash("grep -E '.{0,200}foo.{0,200}' a.txt") },
    { name: 'gcg: deny pattern file', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: bash('grep -f patterns.txt a.txt') },
    { name: 'gcg: rewrite opaque var pattern', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: bash('grep -E "$PAT" a.txt') },
    { name: 'gcg: malformed json', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: '{not-json' },
    { name: 'gcg: empty stdin', sub: 'grep-cost-guard', nodeArgs: ['PreToolUse/grep-cost-guard.js'], stdin: '' },

    // --- git-guard (via run-with-flags.js) ---
    { name: 'git: allow git status', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git status') },
    { name: 'git: deny force push main', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git push --force origin main') },
    { name: 'git: deny reset --hard', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git reset --hard HEAD~1') },
    { name: 'git: HOOK_DISABLED suppresses', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git push --force origin main'), env: { HOOK_DISABLED: 'pre:git-guard' } },
    { name: 'git: HOOK_PROFILE=minimal suppresses', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git push --force origin main'), env: { HOOK_PROFILE: 'minimal' } },
    { name: 'git: ALLOW_DESTRUCTIVE_GIT=1 allows', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: bash('git reset --hard HEAD~1'), env: { ALLOW_DESTRUCTIVE_GIT: '1' } },
    { name: 'git: malformed json', sub: 'git-guard', nodeArgs: ['run-with-flags.js', 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], stdin: '{bad' },

    // --- heavy-job-admission ---
    { name: 'hja: allow ls', sub: 'heavy-job-admission', nodeArgs: ['PreToolUse/heavy-job-admission.js'], stdin: bash('ls -la') },
    {
      name: 'hja: deny heavy cargo build under low memory',
      sub: 'heavy-job-admission',
      nodeArgs: ['PreToolUse/heavy-job-admission.js'],
      stdin: bash('cargo build --release'),
      env: {
        CLAUDE_HEAVY_JOB_TEST_MODE: '1',
        CLAUDE_HEAVY_JOB_TEST_PROC_ROOT: procLow,
      },
    },
    { name: 'hja: malformed json', sub: 'heavy-job-admission', nodeArgs: ['PreToolUse/heavy-job-admission.js'], stdin: '{bad' },

    // --- whatsapp-guard (incl. discord + resend delegation) ---
    { name: 'wa: allow ls', sub: 'whatsapp-guard', nodeArgs: ['PreToolUse/whatsapp-guard.js'], stdin: bash('ls -la') },
    { name: 'wa: deny wacli send', sub: 'whatsapp-guard', nodeArgs: ['PreToolUse/whatsapp-guard.js'], stdin: bash('wacli send text --to 123 --message hi') },
    { name: 'wa: delegate discord-cli send (ask)', sub: 'whatsapp-guard', nodeArgs: ['PreToolUse/whatsapp-guard.js'], stdin: bash('discord-cli send --channel 123456 --text hi') },
    { name: 'wa: delegate resend-cli emails send (ask)', sub: 'whatsapp-guard', nodeArgs: ['PreToolUse/whatsapp-guard.js'], stdin: bash('resend-cli emails send --from sender@example.invalid --to recipient@example.invalid --subject s --text t') },
    { name: 'wa: malformed json', sub: 'whatsapp-guard', nodeArgs: ['PreToolUse/whatsapp-guard.js'], stdin: '{bad' },

    // --- discord-write-guard & resend-write-guard ---
    { name: 'discord: allow read', sub: 'discord-write-guard', nodeArgs: ['PreToolUse/discord-write-guard.js'], stdin: bash('discord-cli channels list') },
    { name: 'discord: ask send', sub: 'discord-write-guard', nodeArgs: ['PreToolUse/discord-write-guard.js'], stdin: bash('discord-cli send --channel 123456 --text hi') },
    { name: 'resend: allow read', sub: 'resend-write-guard', nodeArgs: ['PreToolUse/resend-write-guard.js'], stdin: bash('resend-cli domains list') },
    { name: 'resend: ask send', sub: 'resend-write-guard', nodeArgs: ['PreToolUse/resend-write-guard.js'], stdin: bash('resend-cli emails send --from sender@example.invalid --to recipient@example.invalid --subject s --text t') },

    // --- shape-rewrite ---
    { name: 'shape: allow ls in worktree', sub: 'shape-rewrite', nodeArgs: ['PreToolUse/shape-rewrite.js'], stdin: bash('ls -la', { cwd: wtRoot }) },
    { name: 'shape: rewrite cmdsub in worktree', sub: 'shape-rewrite', nodeArgs: ['PreToolUse/shape-rewrite.js'], stdin: bash('echo $(date)', { cwd: wtRoot }), expectScript: true },
    { name: 'shape: malformed json', sub: 'shape-rewrite', nodeArgs: ['PreToolUse/shape-rewrite.js'], stdin: '{bad' },

    // --- runner-guard ---
    { name: 'runner: allow ls', sub: 'runner-guard', nodeArgs: ['PreToolUse/runner-guard.js'], stdin: bash('ls -la') },
    { name: 'runner: deny process-group kill', sub: 'runner-guard', nodeArgs: ['PreToolUse/runner-guard.js'], stdin: bash('kill -9 -1226368') },
    { name: 'runner: deny runner restart', sub: 'runner-guard', nodeArgs: ['PreToolUse/runner-guard.js'], stdin: bash('sudo systemctl restart actions.runner.org.host.service') },
    { name: 'runner: allow with ALLOW_RUNNER_CTL=1', sub: 'runner-guard', nodeArgs: ['PreToolUse/runner-guard.js'], stdin: bash('ALLOW_RUNNER_CTL=1 sudo systemctl restart actions.runner.org.host.service') },
    { name: 'runner: malformed json', sub: 'runner-guard', nodeArgs: ['PreToolUse/runner-guard.js'], stdin: '{bad' },

    // --- pgrep-self-match-guard ---
    { name: 'psg: allow ls', sub: 'pgrep-self-match-guard', nodeArgs: ['PreToolUse/pgrep-self-match-guard.js'], stdin: bash('ls -la') },
    { name: 'psg: allow -A', sub: 'pgrep-self-match-guard', nodeArgs: ['PreToolUse/pgrep-self-match-guard.js'], stdin: bash('pgrep -A -f zzqq-diff') },
    { name: 'psg: deny self-match wait loop', sub: 'pgrep-self-match-guard', nodeArgs: ['PreToolUse/pgrep-self-match-guard.js'], stdin: bash('until ! pgrep -f zzqq-diff >/dev/null; do sleep 5; done') },
    { name: 'psg: allow override', sub: 'pgrep-self-match-guard', nodeArgs: ['PreToolUse/pgrep-self-match-guard.js'], stdin: bash('ALLOW_PGREP_SELF_MATCH=1 pgrep -f zzqq-diff') },
    { name: 'psg: malformed json', sub: 'pgrep-self-match-guard', nodeArgs: ['PreToolUse/pgrep-self-match-guard.js'], stdin: '{bad' },

    // --- bash-all (Node hov-hooks.js vs compiled hov-hooks) ---
    { name: 'bash-all: allow ls', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('ls -la') },
    { name: 'bash-all: deny force push', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('git push --force origin main') },
    { name: 'bash-all: deny runner kill-group', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('kill -9 -1226368') },
    { name: 'bash-all: deny pgrep self-match', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('until ! pgrep -f zzqq-diff >/dev/null; do sleep 5; done') },
    { name: 'bash-all: rewrite pnpm build (HOV_NODE_BIN)', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('pnpm build') },
    ...RETIRED_FROM_BASH_ALL.map((c) => ({ name: `bash-all: passes ${c.command}`, sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash(c.command, { cwd: wtRoot }) })),
    { name: 'bash-all: ask beats rewrite', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('pnpm build && discord-cli send --channel 123456 --text hi') },
    { name: 'bash-all: deny beats ask', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('git push --force origin main && discord-cli send --channel 123456 --text hi') },

    // hov-guard runs inside bash-all only: it has no route of its own.
    { name: 'hov-guard: off by default', ...viaAll, stdin: bash('rm -rf /home/user'), env: { HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: deny from the checker', ...viaAll, stdin: bash('rm -rf /home/user'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: input truncation reaches checker', ...viaAll, stdin: bash('sort report > report'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: relative metadata output', ...viaAll, stdin: bash(': > HEAD', { cwd: '/work/.git' }), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: only discarded output', ...viaAll, stdin: bash('cat report >/dev/null 2>&1'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: SQL reaches checker', ...viaAll, stdin: bash("psql -c 'DROP TABLE sample'"), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: switch read from the overlay env file', ...viaAll, stdin: bash('sudo find / -delete'), env: { HOV_STACK_OVERLAY: hgOverlay, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: allow from the checker', ...viaAll, stdin: bash('rm -rf ./build'), env: { ...hgOn, HOV_GUARD_DECIDE: hgAllows } },
    { name: 'hov-guard: unshaped command never asks', ...viaAll, stdin: bash('ls -la'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: missing checker and no active stand-in', ...viaAll, stdin: bash('rm -rf ./build'), env: { ...hgOn, HOV_GUARD_DECIDE: '/nonexistent/hov-guard/decide' } },
    { name: 'hov-guard: missing checker, a removal checked again at run time passes with a note', ...viaAll, stdin: bash('rm -rf ./build'), env: { ...hgActive, HOV_GUARD_DECIDE: '/nonexistent/hov-guard/decide' }, refused: false },
    { name: 'hov-guard: a removal the stand-in will check passes', ...viaAll, stdin: bash('rm -rf "$DIR"'), env: { ...hgActive, HOV_GUARD_DECIDE: hgUnsure }, refused: false },
    { name: 'hov-guard: a removal no stand-in will check is refused', ...viaAll, stdin: bash('rm -rf "$DIR"'), env: { ...hgActive, HOV_GUARD_RM: 'off', HOV_GUARD_DECIDE: hgUnsure }, refused: true },
    { name: 'hov-guard: missing checker, an uncovered spelling is refused', ...viaAll, stdin: bash('terraform destroy -auto-approve'), env: { ...hgOn, HOV_GUARD_DECIDE: '/nonexistent/hov-guard/decide' } },
    { name: 'hov-guard: unreadable answer, an uncovered spelling is refused', ...viaAll, stdin: bash('sudo rm -rf /var/lib/thing'), env: { ...hgOn, HOV_GUARD_DECIDE: hgGarbage } },
    { name: 'hov-guard: deny beats a later ask', ...viaAll, stdin: bash('rm -rf /home/user && discord-cli send --channel 123456 --text hi'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: `repo` and then `delete` reaches the checker', ...viaAll, stdin: bash('gh pr list --repo owner/repo && gh repo delete owner/repo --yes'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: `delete` and then `repo` never asks', ...viaAll, stdin: bash('gh pr merge 12 --delete-branch --repo owner/repo'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: joined word parts reach the checker', ...viaAll, stdin: bash("terra'form' destroy"), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: a backslashed program reaches the checker', ...viaAll, stdin: bash('sudo r\\m -rf /var/lib/thing'), env: { ...hgOn, HOV_GUARD_DECIDE: hgRefuses } },
    { name: 'hov-guard: missing checker, an uncovered spelling split by a backslash is refused', ...viaAll, stdin: bash('s\\udo rm -rf /var/lib/thing'), env: { ...hgOn, HOV_GUARD_DECIDE: '/nonexistent/hov-guard/decide' } },
  ];

  if (wacliFx) {
    cases.push(
      {
        name: 'wa: valid pinned wacli --read-only passes (exercises node:crypto sha256)',
        sub: 'whatsapp-guard',
        nodeArgs: ['PreToolUse/whatsapp-guard.js'],
        stdin: bash(`${wacliFx.wBin} --store ${wacliFx.wStore} --read-only --json chats list --limit 5`),
        env: {
          WACLI_GUARD_TEST_MODE: '1',
          WACLI_GUARD_TEST_ROOT: wacliFx.wRoot,
          WACLI_GUARD_TEST_SHA256: wacliFx.wSha,
        },
      },
      {
        name: 'wa: mismatched wacli sha256 denies',
        sub: 'whatsapp-guard',
        nodeArgs: ['PreToolUse/whatsapp-guard.js'],
        stdin: bash(`${wacliFx.wBin} --store ${wacliFx.wStore} --read-only --json chats list --limit 5`),
        env: {
          WACLI_GUARD_TEST_MODE: '1',
          WACLI_GUARD_TEST_ROOT: wacliFx.wRoot,
          WACLI_GUARD_TEST_SHA256: '0'.repeat(64),
        },
      },
    );
  }

  try {
    for (const c of cases) {
      const homeNode = mkTmp('diff-node-');
      const homeNative = mkTmp('diff-nat-');
      try {
        const extraNodeEnv = {
          HOME: homeNode,
          USERPROFILE: homeNode,
          // Each runtime must create its own exclusive rewrite script, even outside jobs.
          CLAUDE_JOB_DIR: homeNode,
          CLAUDE_SEAM_DIR: path.join(homeNode, 'seam'),
          PAPERCUT_STORE: path.join(homeNode, 'papercuts.jsonl'),
          TMPDIR: '/tmp',
          ...(c.env || {}),
        };
        const extraNativeEnv = {
          HOME: homeNative,
          USERPROFILE: homeNative,
          CLAUDE_JOB_DIR: homeNative,
          CLAUDE_SEAM_DIR: path.join(homeNative, 'seam'),
          PAPERCUT_STORE: path.join(homeNative, 'papercuts.jsonl'),
          HOV_HOOKS_DIR: HOOKS_DIR,
          HOV_NODE_BIN: REAL_NODE,
          TMPDIR: '/tmp',
          ...(c.env || {}),
        };
        const rNode = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, c.nodeArgs[0]), ...c.nodeArgs.slice(1)], {
          cwd: fxBase,
          env: buildEnv(extraNodeEnv),
          input: c.stdin,
          encoding: 'utf8',
          timeout: 15000,
        });
        const rNat = spawnSync(NATIVE_BIN, [c.sub], {
          cwd: fxBase,
          env: buildEnv(extraNativeEnv),
          input: c.stdin,
          encoding: 'utf8',
          timeout: 15000,
        });

        assert.strictEqual(rNat.status, rNode.status, `${c.name}: exit code mismatch (nat=${rNat.status} node=${rNode.status})`);
        assert.strictEqual(
          normalizeDynamic(rNat.stdout, homeNative),
          normalizeDynamic(rNode.stdout, homeNode),
          `${c.name}: stdout mismatch`,
        );
        assert.strictEqual(
          normalizeDynamic(rNat.stderr, homeNative),
          normalizeDynamic(rNode.stderr, homeNode),
          `${c.name}: stderr mismatch`,
        );

        // Two builds that are wrong the same way still match, so some cases say what is right.
        if ('refused' in c) {
          assert.strictEqual(rNode.stdout.includes('"permissionDecision":"deny"'), c.refused, `${c.name}: ${rNode.stdout}`);
        }

        // Compare seam heartbeat guard name & papercut records written under HOME
        const nodeFiles = readTreeRaw(homeNode);
        const natFiles = readTreeRaw(homeNative);
        if (c.expectScript) {
          const script = 'tmp/shape-rewrite-cmdsub-toolu_diff01.sh';
          assert.strictEqual(JSON.parse(rNode.stdout).hookSpecificOutput.updatedInput.command, `bash ${path.join(homeNode, script)}`);
          assert.ok(nodeFiles[script]?.endsWith('echo $(date)\n'), `${c.name}: missing rewrite body`);
        }
        assert.deepStrictEqual(
          Object.keys(natFiles).sort(),
          Object.keys(nodeFiles).sort(),
          `${c.name}: side-effect file list mismatch`,
        );
        for (const rel of Object.keys(nodeFiles)) {
          if (rel.startsWith('seam/')) {
            const jNode = JSON.parse(nodeFiles[rel]);
            const jNat = JSON.parse(natFiles[rel]);
            assert.strictEqual(jNat.guard, jNode.guard, `${c.name}: seam guard mismatch`);
          } else {
            assert.strictEqual(
              normalizeDynamic(natFiles[rel], homeNative),
              normalizeDynamic(nodeFiles[rel], homeNode),
              `${c.name}: file ${rel} mismatch`,
            );
          }
        }
      } finally {
        rmTmp(homeNode);
        rmTmp(homeNative);
      }
    }

    // Closed fd 0 on compiled binary directly
    const rClosed = runClosedFd0([NATIVE_BIN, 'grep-cost-guard'], buildEnv({ HOV_HOOKS_DIR: HOOKS_DIR }));
    assert.strictEqual(rClosed.status, 0, rClosed.stderr);
    assert.strictEqual(rClosed.stdout, '');
    assert.strictEqual(rClosed.stderr, '');

    // Multibyte UTF-8 (>1 MiB raw bytes, <1 Mi UTF-16 chars) parity on compiled binary
    const utf8Big = JSON.stringify({
      hook_event_name: 'PreToolUse',
      tool_name: 'Bash',
      cwd: fxBase,
      session_id: 'diff-utf8-01',
      padding: '中'.repeat(400000) + '😀'.repeat(10000),
      tool_input: { command: 'git push --force origin main' },
    });
    const rUtfNode = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, 'PreToolUse', 'git-guard.js')], {
      cwd: fxBase, env: buildEnv({ TMPDIR: '/tmp' }), input: utf8Big, encoding: 'utf8', timeout: 15000,
    });
    const rUtfNat = spawnSync(NATIVE_BIN, ['git-guard-raw'], {
      cwd: fxBase, env: buildEnv({ HOV_HOOKS_DIR: HOOKS_DIR, TMPDIR: '/tmp' }), input: utf8Big, encoding: 'utf8', timeout: 15000,
    });
    assert.strictEqual(rUtfNat.status, 0, rUtfNat.stderr);
    assert.strictEqual(rUtfNat.stdout, rUtfNode.stdout, 'compiled binary must match Node on >1 MiB UTF-8 JSON');

    // Large (>200 KiB) piped rewrite output parity on compiled binary (exceeds 64 KiB pipe buffer)
    const bigRewriteIn = JSON.stringify({
      hook_event_name: 'PreToolUse',
      tool_name: 'Bash',
      cwd: fxBase,
      session_id: 'diff-bigout-01',
      tool_input: { command: `pnpm build -- ${'file_'.repeat(42000)}` },
    });
    const rBigNode = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, 'PreToolUse', 'heavy-job-admission.js')], {
      cwd: fxBase, env: buildEnv({ TMPDIR: '/tmp' }), input: bigRewriteIn, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, timeout: 15000,
    });
    const rBigNat = spawnSync(NATIVE_BIN, ['heavy-job-admission'], {
      cwd: fxBase, env: buildEnv({ HOV_HOOKS_DIR: HOOKS_DIR, HOV_NODE_BIN: REAL_NODE, TMPDIR: '/tmp' }), input: bigRewriteIn, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024, timeout: 15000,
    });
    assert.strictEqual(rBigNat.status, 0, rBigNat.stderr);
    assert.ok(rBigNat.stdout.length > 200000, `expected >200 KiB output, got ${rBigNat.stdout.length}`);
    assert.strictEqual(rBigNat.stdout, rBigNode.stdout, 'compiled binary must flush complete >200 KiB rewrite output');
    assert.doesNotThrow(() => JSON.parse(rBigNat.stdout));
  } finally {
    rmTmp(fxBase);
    if (wacliFx) rmTmp(wacliFx.wRoot);
  }
});

test('compiled native binary: end-to-end node-hook dispatch matches HOV_NATIVE_HOOKS=0 with 0 node/shim invocations', { skip: !NATIVE_BIN }, () => {
  const base = mkTmp('e2e-node-hook-nat-');
  try {
    const home = path.join(base, 'home');
    const binDir = path.join(home, '.claude', '.hov-stack', 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-e2e-01');
    fs.mkdirSync(genDir, { recursive: true });
    fs.symlinkSync(HOOKS_DIR, path.join(home, '.claude', 'hooks'));

    // Copy compiled binary into immutable generation dir and publish .current
    const binPath = path.join(binDir, 'hov-hooks');
    const binCopy = path.join(genDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
    fs.writeFileSync(`${binPath}.current`, `${genDir}\n`);

    // Wrapped shims + real node so we can prove 0 invocations on native path
    const shimsDir = path.join(base, 'mise', 'shims');
    const realNodeDir = path.join(base, 'real-node');
    fs.mkdirSync(shimsDir, { recursive: true });
    fs.mkdirSync(realNodeDir, { recursive: true });
    fs.writeFileSync(
      path.join(shimsDir, 'node'),
      `#!/bin/sh\necho hit >> "$SHIM_LOG"\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );
    fs.writeFileSync(
      path.join(realNodeDir, 'node'),
      `#!/bin/sh\necho hit >> "$NODE_LOG"\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );

    const linkHooks = path.join(home, '.claude', 'hooks');
    const e2eCases = [
      [[`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], 'ls -la'],
      [[`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], 'git push --force origin main'],
      [[`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], 'pnpm build'],
      [[`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], 'kill -9 -1226368'],
      [[`${linkHooks}/bin/hov-hooks.js`, 'bash-all'], 'until ! pgrep -f zzqq-e2e >/dev/null; do sleep 5; done'],
      [[`${linkHooks}/PreToolUse/grep-cost-guard.js`], "grep -E '.{0,200}foo.{0,200}' a.txt"],
      [[`${linkHooks}/PreToolUse/grep-cost-guard.js`], 'ls -la'],
      [[`${linkHooks}/run-with-flags.js`, 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], 'git push --force origin main'],
      [[`${linkHooks}/PreToolUse/heavy-job-admission.js`], 'ls -la'],
      [[`${linkHooks}/PreToolUse/whatsapp-guard.js`], 'discord-cli send --channel 123456 --text hi'],
      [[`${linkHooks}/PreToolUse/shape-rewrite.js`], 'ls -la'],
    ];

    for (const [args, cmd] of e2eCases) {
      const shimLog = path.join(base, 'shim-nat.log');
      const nodeLog = path.join(base, 'node-nat.log');
      if (fs.existsSync(shimLog)) fs.unlinkSync(shimLog);
      if (fs.existsSync(nodeLog)) fs.unlinkSync(nodeLog);

      const stdin = JSON.stringify({
        hook_event_name: 'PreToolUse',
        tool_name: 'Bash',
        cwd: base,
        session_id: 'e2e-nat-01',
        tool_input: { command: cmd },
      });

      const baseEnv = buildEnv({
        HOME: home,
        USERPROFILE: home,
        PATH: `${shimsDir}:${realNodeDir}:/usr/bin:/bin`,
        SHIM_LOG: shimLog,
        NODE_LOG: nodeLog,
        CLAUDE_SEAM_DIR: path.join(base, 'seam'),
        PAPERCUT_STORE: path.join(base, 'papercuts.jsonl'),
      });

      const rNative = spawnSync('/bin/sh', [LAUNCHER, ...args], { env: baseEnv, input: stdin, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(shimLog), false, `native path must not touch shim (${cmd})`);
      assert.strictEqual(fs.existsSync(nodeLog), false, `native path must not start node (${cmd})`);

      const rNode = spawnSync('/bin/sh', [LAUNCHER, ...args], {
        env: { ...baseEnv, HOV_NATIVE_HOOKS: '0' },
        input: stdin,
        encoding: 'utf8',
      });
      assert.strictEqual(fs.existsSync(nodeLog), true, `HOV_NATIVE_HOOKS=0 must start node (${cmd})`);
      const normNodePath = (s) => s.split(path.join(realNodeDir, 'node')).join(REAL_NODE);
      assert.strictEqual(rNative.status, rNode.status, `exit mismatch (${cmd})`);
      assert.strictEqual(normNodePath(rNative.stdout), rNode.stdout, `stdout mismatch (${cmd})`);
      assert.strictEqual(rNative.stderr, rNode.stderr, `stderr mismatch (${cmd})`);
    }
  } finally {
    rmTmp(base);
  }
});

// ---------------------------------------------------------------------------
// 6. agy-guard.sh native dispatch, fallback, and compiled binary parity (#1225)
// ---------------------------------------------------------------------------

test('agy-guard.sh native dispatch & fallback: symlink, kill switches, mtime staleness, worktree, fail-closed crash/junk, env leaks', () => {
  const base = mkTmp('agy-sh-native-');
  try {
    const realHooks = path.join(base, 'repo', 'hooks');
    const otherHooks = path.join(base, 'worktree', 'hooks');
    for (const dir of [realHooks, otherHooks]) {
      fs.mkdirSync(path.join(dir, 'agy'), { recursive: true });
      fs.mkdirSync(path.join(dir, 'lib'), { recursive: true });
      fs.mkdirSync(path.join(dir, 'PreToolUse'), { recursive: true });
      fs.copyFileSync(AGY_LAUNCHER, path.join(dir, 'agy', 'agy-guard.sh'));
      fs.chmodSync(path.join(dir, 'agy', 'agy-guard.sh'), 0o755);
      fs.copyFileSync(DISPATCH_LIB, path.join(dir, 'lib', 'native-dispatch.sh'));
      fs.writeFileSync(path.join(dir, 'agy', 'agy-guard.js'), '// stub\n');
      fs.writeFileSync(path.join(dir, 'PreToolUse', 'runner-guard.js'), '// stub\n');
    }

    const home = path.join(base, 'home');
    const binDir = path.join(home, '.claude', '.hov-stack', 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-agy-01');
    fs.mkdirSync(genDir, { recursive: true });
    fs.symlinkSync(realHooks, path.join(home, '.claude', 'hooks'));

    const tracked = ['agy/agy-guard.js', 'PreToolUse/runner-guard.js'];
    const past = new Date(Date.now() - 60000);
    for (const rel of tracked) {
      fs.utimesSync(path.join(realHooks, rel), past, past);
    }

    const binPath = path.join(binDir, 'hov-hooks');
    const exePath = path.join(genDir, 'hov-hooks');
    fs.writeFileSync(
      exePath,
      '#!/bin/sh\nif [ "$1" = "agy-guard" ]; then printf \'{"decision":"allow","source":"native"}\\n\'; else exit 9; fi\n',
      { mode: 0o755 },
    );
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(realHooks)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${tracked.join('\n')}\n`);
    fs.writeFileSync(`${binPath}.current`, `${genDir}\n`);

    const fakeNodeDir = path.join(base, 'fake-node');
    fs.mkdirSync(fakeNodeDir, { recursive: true });
    fs.writeFileSync(
      path.join(fakeNodeDir, 'node'),
      '#!/bin/sh\necho hit >> "$NODE_LOG"\nprintf \'{"decision":"allow","source":"node"}\\n\'\n',
      { mode: 0o755 },
    );

    const linkSh = path.join(home, '.claude', 'hooks', 'agy', 'agy-guard.sh');
    const otherSh = path.join(otherHooks, 'agy', 'agy-guard.sh');
    const nodeLog = path.join(base, 'node.log');
    const baseEnv = buildEnv({
      HOME: home,
      PATH: `${fakeNodeDir}:/usr/bin:/bin`,
      NODE_LOG: nodeLog,
    });
    delete baseEnv.HOV_AGY_ADAPTER;
    delete baseEnv.HOV_AGY_BYPASS;

    const run = (sh, shPath, extraEnv = {}) => spawnSync(sh[0], [...sh.slice(1), shPath], {
      env: { ...baseEnv, ...extraEnv },
      input: '{"toolCall":{"name":"read_file","args":{}}}',
      encoding: 'utf8',
    });

    for (const sh of SHELLS) {
      const label = sh.join(' ');
      if (fs.existsSync(nodeLog)) fs.unlinkSync(nodeLog);

      // 1. Fresh generation via symlinked ~/.claude/hooks dispatches natively with 0 Node calls
      const rNat = run(sh, linkSh);
      assert.strictEqual(rNat.status, 0, `${label}: ${rNat.stderr}`);
      assert.strictEqual(JSON.parse(rNat.stdout).source, 'native', `${label} fresh native`);
      assert.strictEqual(fs.existsSync(nodeLog), false, `${label} must not call node`);

      // 2. Kill switches force Node fallback
      for (const flag of ['0', 'false', 'FALSE', 'off', 'OFF', 'no', 'NO']) {
        const r = run(sh, linkSh, { HOV_NATIVE_HOOKS: flag });
        assert.strictEqual(JSON.parse(r.stdout).source, 'node', `${label} HOV_NATIVE_HOOKS=${flag}`);
      }

      // 3. HOV_AGY_NODE_CANDIDATES bypasses native dispatch
      const rCand = run(sh, linkSh, { HOV_AGY_NODE_CANDIDATES: path.join(fakeNodeDir, 'node') });
      assert.strictEqual(JSON.parse(rCand.stdout).source, 'node', `${label} HOV_AGY_NODE_CANDIDATES`);

      // 4. Different checkout / worktree (-ef false) falls back to Node
      const rWt = run(sh, otherSh);
      assert.strictEqual(JSON.parse(rWt.stdout).source, 'node', `${label} worktree fallback`);

      // 5. Inherited _ag_* env vars cannot hijack worktree dispatch
      const rLeak = run(sh, otherSh, {
        _ag_ngen: genDir,
        _ag_nexe: exePath,
        _ag_nroot: realHooks,
        _ag_nok: '1',
        _ag_ncnt: '2',
      });
      assert.strictEqual(JSON.parse(rLeak.stdout).source, 'node', `${label} env leak ignored`);

      // 6. Closed fd 0 fails closed immediately
      const rClosedDirect = runClosedFd0([...sh, linkSh], baseEnv);
      assert.strictEqual(rClosedDirect.status, 0);
      assert.strictEqual(JSON.parse(rClosedDirect.stdout).decision, 'force_ask', `${label} closed fd0 direct`);
      const rClosedAdapter = runClosedFd0([...sh, linkSh], { ...baseEnv, HOV_AGY_ADAPTER: '1' });
      assert.strictEqual(rClosedAdapter.status, 0);
      assert.strictEqual(JSON.parse(rClosedAdapter.stdout).decision, 'deny', `${label} closed fd0 adapter`);
    }

    // 7. Mtime staleness (-nt) falls back to Node
    const future = new Date(Date.now() + 60000);
    const agyJs = path.join(realHooks, 'agy', 'agy-guard.js');
    fs.utimesSync(agyJs, future, future);
    assert.strictEqual(JSON.parse(run(SHELLS[0], linkSh).stdout).source, 'node', 'stale agy-guard.js falls back');
    fs.utimesSync(agyJs, past, past);
    assert.strictEqual(JSON.parse(run(SHELLS[0], linkSh).stdout).source, 'native');

    // 8. Missing .current pointer falls back to Node
    const savedPtr = fs.readFileSync(`${binPath}.current`, 'utf8');
    fs.unlinkSync(`${binPath}.current`);
    assert.strictEqual(JSON.parse(run(SHELLS[0], linkSh).stdout).source, 'node', 'missing .current falls back');
    fs.writeFileSync(`${binPath}.current`, savedPtr);

    // 9. Crashed or junk-output native binary fails closed (force_ask direct, deny adapter)
    for (const [label, body] of [['crash', 'exit 3'], ['junk', 'echo not-json']]) {
      fs.writeFileSync(exePath, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
      const d = run(SHELLS[0], linkSh);
      assert.strictEqual(d.status, 0, label);
      assert.strictEqual(JSON.parse(d.stdout).decision, 'force_ask', `${label} direct`);
      const a = run(SHELLS[0], linkSh, { HOV_AGY_ADAPTER: '1' });
      assert.strictEqual(a.status, 0, label);
      assert.strictEqual(JSON.parse(a.stdout).decision, 'deny', `${label} adapter`);
    }
  } finally {
    rmTmp(base);
  }
});

test('compiled native binary: agy-guard differential parity, deadlines, seam beats, and agy-guard.sh E2E', { skip: !NATIVE_BIN }, async () => {
  const base = mkTmp('agy-native-parity-');
  try {
    const ws = path.join(base, 'ws');
    const outside = path.join(base, 'outside');
    fs.mkdirSync(ws, { recursive: true });
    fs.mkdirSync(outside, { recursive: true });

    const call = (name, args, extra = {}) => JSON.stringify({
      hookEventName: 'PreToolUse',
      toolCall: { id: 't1', name, args },
      workspacePaths: [ws],
      cwd: ws,
      conversationId: 'conv-native-1',
      ...extra,
    });

    const agyCases = [
      ['read_file fast path (0 seam beats)', call('read_file', { Path: path.join(outside, 'x') }), {}],
      ['write_file inside ws (0 seam beats)', call('write_file', { Path: path.join(ws, 'a.txt'), Content: 'x' }), { HOV_AGY_ADAPTER: '1' }],
      ['write_file outside ws (direct allow)', call('write_file', { Path: path.join(outside, 'a.txt'), Content: 'x' }), {}],
      ['write_file outside ws (adapter allow)', call('write_file', { Path: path.join(outside, 'a.txt'), Content: 'x' }), { HOV_AGY_ADAPTER: '1' }],
      ['write_file protected hooks.json (direct ask)', call('write_file', { Path: '~/.gemini/config/hooks.json', Content: '{}' }), {}],
      ['write_file protected hooks.json (adapter deny)', call('write_file', { Path: '~/.gemini/config/hooks.json', Content: '{}' }), { HOV_AGY_ADAPTER: '1' }],
      ['run_command allow ls (beats agy-guard)', call('run_command', { CommandLine: 'ls -la' }), {}],
      ['run_command git deny', call('run_command', { CommandLine: 'git push --force origin main' }), {}],
      ['run_command discord send (direct ask)', call('run_command', { CommandLine: 'discord-cli send 123 --content-file /tmp/m.txt --confirm-write' }), {}],
      ['run_command discord send (adapter deny)', call('run_command', { CommandLine: 'discord-cli send 123 --content-file /tmp/m.txt --confirm-write' }), { HOV_AGY_ADAPTER: '1' }],
      ['run_command runner-guard deny', call('run_command', { CommandLine: 'kill -9 -1226368' }), {}],
      ['run_command BypassSandbox (direct ask)', call('run_command', { CommandLine: 'curl -s example.com', BypassSandbox: true }), {}],
      ['run_command BypassSandbox (adapter deny)', call('run_command', { CommandLine: 'curl -s example.com', BypassSandbox: true }), { HOV_AGY_ADAPTER: '1' }],
      ['run_command BypassSandbox (adapter allow)', call('run_command', { CommandLine: 'curl -s example.com', BypassSandbox: true }), { HOV_AGY_ADAPTER: '1', HOV_AGY_BYPASS: 'allow' }],
      ['schedule (adapter deny)', call('schedule', { Prompt: 'x' }), { HOV_AGY_ADAPTER: '1' }],
      ['hov MCP (adapter deny)', call('call_mcp_tool', { ServerName: 'hov', ToolName: 'inbox', Arguments: {} }), { HOV_AGY_ADAPTER: '1' }],
      ['malformed JSON (direct ask)', '{not-json', {}],
      ['malformed JSON (adapter deny)', '{not-json', { HOV_AGY_ADAPTER: '1' }],
    ];

    for (const [label, stdin, extra] of agyCases) {
      const homeNode = mkTmp('agy-diff-node-');
      const homeNat = mkTmp('agy-diff-nat-');
      try {
        const mkEnv = (home) => {
          const e = buildEnv({
            HOME: home,
            USERPROFILE: home,
            TMPDIR: '/tmp',
            CLAUDE_SEAM_DIR: path.join(home, 'seam'),
            PAPERCUT_STORE: path.join(home, 'papercuts.jsonl'),
            ...extra,
          });
          if (!('HOV_AGY_ADAPTER' in extra)) delete e.HOV_AGY_ADAPTER;
          if (!('HOV_AGY_BYPASS' in extra)) delete e.HOV_AGY_BYPASS;
          return e;
        };
        const rNode = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, 'agy', 'agy-guard.js')], {
          cwd: ws, env: mkEnv(homeNode), input: stdin, encoding: 'utf8', timeout: 15000,
        });
        const rNat = spawnSync(NATIVE_BIN, ['agy-guard'], {
          cwd: ws, env: mkEnv(homeNat), input: stdin, encoding: 'utf8', timeout: 15000,
        });
        assert.strictEqual(rNat.status, rNode.status, `${label}: exit mismatch`);
        assert.strictEqual(
          normalizeDynamic(rNat.stdout, homeNat),
          normalizeDynamic(rNode.stdout, homeNode),
          `${label}: stdout mismatch`,
        );
        assert.strictEqual(rNat.stderr, rNode.stderr, `${label}: stderr mismatch`);

        // Seam beat parity: run_command beats guard='agy-guard'; reads/writes emit 0 beats
        const nodeFiles = readTreeRaw(homeNode);
        const natFiles = readTreeRaw(homeNat);
        assert.deepStrictEqual(Object.keys(natFiles).sort(), Object.keys(nodeFiles).sort(), `${label}: side-effect files mismatch`);
        for (const rel of Object.keys(nodeFiles)) {
          if (rel.startsWith('seam/')) {
            assert.strictEqual(JSON.parse(natFiles[rel]).guard, JSON.parse(nodeFiles[rel]).guard, `${label}: seam guard mismatch`);
          }
        }
      } finally {
        rmTmp(homeNode);
        rmTmp(homeNat);
      }
    }

    // Closed fd 0 on compiled `hov-hooks agy-guard` directly (must not hang / spin)
    const closedEnv = buildEnv({ HOV_AGY_ADAPTER: '1' });
    const rClosed = runClosedFd0([NATIVE_BIN, 'agy-guard'], closedEnv);
    assert.strictEqual(rClosed.status, 0, rClosed.stderr);
    assert.strictEqual(JSON.parse(rClosed.stdout).decision, 'deny');

    // Never-closing stdin hits internal deadline on compiled binary
    for (const [extra, want] of [[{}, 'force_ask'], [{ HOV_AGY_ADAPTER: '1' }, 'deny']]) {
      const env = buildEnv({ HOV_AGY_DEADLINE_MS: '300', ...extra });
      if (!('HOV_AGY_ADAPTER' in extra)) delete env.HOV_AGY_ADAPTER;
      const t0 = Date.now();
      const res = await new Promise((resolve) => {
        const child = spawn(NATIVE_BIN, ['agy-guard'], { env });
        let stdout = '';
        child.stdout.on('data', (d) => { stdout += d; });
        child.on('close', (code) => resolve({ code, stdout, ms: Date.now() - t0 }));
      });
      assert.strictEqual(res.code, 0);
      assert.strictEqual(JSON.parse(res.stdout).decision, want);
      assert.ok(res.ms < 4000, `deadline took too long: ${res.ms}ms`);
    }

    // Stalled git inside compiled `agy-guard-worker` is SIGKILLed at deadline
    const slowBin = path.join(base, 'slow-git');
    fs.mkdirSync(slowBin, { recursive: true });
    fs.writeFileSync(path.join(slowBin, 'git'), '#!/bin/sh\nexec sleep 20\n', { mode: 0o755 });
    const tGit = Date.now();
    const gitRes = await new Promise((resolve) => {
      const env = buildEnv({
        HOV_AGY_ADAPTER: '1',
        HOV_AGY_DEADLINE_MS: '1000',
        PATH: `${slowBin}:${process.env.PATH}`,
      });
      const child = spawn(NATIVE_BIN, ['agy-guard'], { env, cwd: ws });
      let stdout = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.on('close', (code) => resolve({ code, stdout, ms: Date.now() - tGit }));
      child.stdin.on('error', () => {});
      child.stdin.end(call('run_command', { CommandLine: `cd ${ws} && git commit -m x; `.repeat(4) }));
    });
    assert.strictEqual(gitRes.code, 0);
    assert.strictEqual(JSON.parse(gitRes.stdout).decision, 'deny');
    assert.ok(gitRes.ms < 4000, `stalled git deadline took too long: ${gitRes.ms}ms`);

    // End-to-end `agy-guard.sh` -> compiled `hov-hooks` with 0 Node invocations
    const home = path.join(base, 'e2e-home');
    const binDir = path.join(home, '.claude', '.hov-stack', 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-agy-e2e');
    fs.mkdirSync(genDir, { recursive: true });
    fs.symlinkSync(HOOKS_DIR, path.join(home, '.claude', 'hooks'));
    const binPath = path.join(binDir, 'hov-hooks');
    const binCopy = path.join(genDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
    fs.writeFileSync(`${binPath}.current`, `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    fs.writeFileSync(
      path.join(wrapNodeDir, 'node'),
      `#!/bin/sh\necho hit >> "$NODE_LOG"\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );

    const linkSh = path.join(home, '.claude', 'hooks', 'agy', 'agy-guard.sh');
    for (const payload of [
      call('read_file', { Path: path.join(ws, 'a.txt') }),
      call('write_file', { Path: path.join(ws, 'a.txt'), Content: 'x' }),
      call('run_command', { CommandLine: 'ls -la' }),
      call('run_command', { CommandLine: 'git push --force origin main' }),
    ]) {
      const nodeLog = path.join(base, 'agy-e2e-node.log');
      if (fs.existsSync(nodeLog)) fs.unlinkSync(nodeLog);
      const e2eEnv = buildEnv({
        HOME: home,
        USERPROFILE: home,
        PATH: `${wrapNodeDir}:/usr/bin:/bin`,
        NODE_LOG: nodeLog,
        HOV_AGY_ADAPTER: '1',
        CLAUDE_SEAM_DIR: path.join(base, 'e2e-seam'),
        PAPERCUT_STORE: path.join(base, 'e2e-papercuts.jsonl'),
      });
      const rNat = spawnSync('/bin/sh', [linkSh], { env: e2eEnv, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), false, 'agy-guard.sh native path must not start node');
      const rNode = spawnSync('/bin/sh', [linkSh], { env: { ...e2eEnv, HOV_NATIVE_HOOKS: '0' }, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), true, 'HOV_NATIVE_HOOKS=0 must start node');
      assert.strictEqual(rNat.status, rNode.status);
      assert.strictEqual(rNat.stdout, rNode.stdout);
      assert.strictEqual(rNat.stderr, rNode.stderr);
    }
  } finally {
    rmTmp(base);
  }
});

// ---------------------------------------------------------------------------
// 6. Multi-target registry, shared POSIX native-dispatch.sh, statusline &
//    papercut-hooks (Node oracle + optional compiled native binaries)
// ---------------------------------------------------------------------------

test('native-targets: all 4 declared targets trace cleanly with deterministic hashes and ignore commented imports', () => {
  assert.deepStrictEqual(nativeTargets.listTargetIds(), ['hov-hooks', 'hov-statusline', 'papercut-hooks', 'wsl-cdp-drive']);
  for (const id of nativeTargets.listTargetIds()) {
    const target = nativeTargets.getTarget(id);
    const rootDir = nativeTargets.resolveTargetRoot(REPO_ROOT, target, { repoOnly: true });
    const files = nativeTargets.traceTargetSources(rootDir, target.entryRel);
    assert.ok(files.length >= 2, `${id}: expected >=2 traced sources, got ${files.length}`);
    assert.deepStrictEqual([...files].sort(), files, `${id}: sources must be sorted`);
    const h1 = nativeTargets.computeTargetSourceHash(rootDir, files);
    const h2 = nativeTargets.computeTargetSourceHash(rootDir, files);
    assert.match(h1, /^[0-9a-f]{64}$/);
    assert.strictEqual(h1, h2);
  }

  // Commented-out require/import must not be traced as a real dependency.
  const tmp = mkTmp('trace-comments-');
  try {
    fs.writeFileSync(
      path.join(tmp, 'entry.mjs'),
      [
        "// import './ghost-line-comment.mjs';",
        "/* require('./ghost-block-comment.js') */",
        "const url = 'https://example.com'; // require('./ghost-after-url.js')",
        "import { ok } from './real-dep.mjs';",
        'console.log(url, ok);',
      ].join('\n'),
    );
    fs.writeFileSync(path.join(tmp, 'real-dep.mjs'), 'export const ok = 1;\n');
    const traced = nativeTargets.traceTargetSources(tmp, 'entry.mjs');
    assert.deepStrictEqual(traced, ['entry.mjs', 'real-dep.mjs']);
  } finally {
    rmTmp(tmp);
  }
});

test('native-dispatch.sh: hov_find_node skips shims and /mnt/* across /bin/sh and bash --posix', () => {
  const tmp = mkTmp('dispatch-sh-');
  try {
    const miseShim = path.join(tmp, 'mise', 'shims');
    const asdfShim = path.join(tmp, '.asdf', 'shims');
    const realDir = path.join(tmp, 'real-bin');
    for (const d of [miseShim, asdfShim, realDir]) {
      fs.mkdirSync(d, { recursive: true });
      fs.writeFileSync(path.join(d, 'node'), '#!/bin/sh\necho ok\n', { mode: 0o755 });
    }
    const probe = `. ${JSON.stringify(DISPATCH_LIB)} && hov_find_node && printf '%s' "$_HOV_NODE_BIN"`;
    for (const sh of SHELLS) {
      const r = spawnSync(sh[0], [...sh.slice(1), '-c', probe], {
        env: { PATH: `${miseShim}:${asdfShim}:/mnt/c/Program Files/nodejs:${realDir}:/usr/bin:/bin` },
        encoding: 'utf8',
      });
      assert.strictEqual(r.status, 0, `${sh.join(' ')}: ${r.stderr}`);
      assert.strictEqual(r.stdout, path.join(realDir, 'node'));
    }
  } finally {
    rmTmp(tmp);
  }
});

test('hov-statusline.mjs + papercut-hooks.js: CLI --version, --list, unknown subcommand, and closed fd 0 under Node', () => {
  const slEntry = path.join(STATUSLINE_DIR, 'hov-statusline.mjs');
  const pcEntry = path.join(PAPERCUT_PLUGIN_DIR, 'hooks', 'papercut-hooks.js');

  const slVer = spawnSync(REAL_NODE, [slEntry, '--version'], { env: buildEnv(), encoding: 'utf8' });
  assert.strictEqual(slVer.status, 0, slVer.stderr);
  assert.strictEqual(slVer.stdout, 'hov-statusline 1 (node)\n');

  const slList = spawnSync(REAL_NODE, [slEntry, '--list'], { env: buildEnv(), encoding: 'utf8' });
  assert.strictEqual(slList.status, 0);
  assert.deepStrictEqual(slList.stdout.trim().split('\n'), ['local-statusline', 'agy-statusline', 'agy-title']);

  const slBad = spawnSync(REAL_NODE, [slEntry, 'nope'], { env: buildEnv(), input: '{}', encoding: 'utf8' });
  assert.strictEqual(slBad.status, 2);

  const slClosed = runClosedFd0([REAL_NODE, slEntry, 'agy-title'], buildEnv());
  assert.strictEqual(slClosed.status, 0, slClosed.stderr);
  assert.strictEqual(slClosed.stdout, '');

  const pcVer = spawnSync(REAL_NODE, [pcEntry, '--version'], { env: buildEnv(), encoding: 'utf8' });
  assert.strictEqual(pcVer.status, 0, pcVer.stderr);
  assert.strictEqual(pcVer.stdout, 'papercut-hooks 1 (node)\n');

  const pcList = spawnSync(REAL_NODE, [pcEntry, '--list'], { env: buildEnv(), encoding: 'utf8' });
  assert.strictEqual(pcList.status, 0);
  assert.deepStrictEqual(pcList.stdout.trim().split('\n'), [
    'read-ceiling-chunk',
    'structured-output-unwrap',
    'papercut-log',
  ]);

  const pcBad = spawnSync(REAL_NODE, [pcEntry, 'nope'], { env: buildEnv(), input: '{}', encoding: 'utf8' });
  assert.strictEqual(pcBad.status, 2);

  const pcClosed = runClosedFd0([REAL_NODE, pcEntry, 'read-ceiling-chunk'], buildEnv());
  assert.strictEqual(pcClosed.status, 0, pcClosed.stderr);
  assert.strictEqual(pcClosed.stdout, '');
});

test('compiled hov-hooks: differential parity for expanded PreToolUse/PostToolUse/UserPromptSubmit/agy subcommands + post-gate node-hook', { skip: !NATIVE_BIN }, () => {
  const base = mkTmp('expanded-hov-hooks-parity-');
  try {
    const sampleFile = path.join(base, 'sample.txt');
    fs.writeFileSync(sampleFile, 'line1\nline2\n');
    const cases = [
      {
        name: 'settings-guard: ask on settings.json',
        sub: 'settings-guard',
        script: 'PreToolUse/settings-guard.js',
        stdin: JSON.stringify({ tool_name: 'Edit', tool_input: { file_path: '/tmp/foo/settings.json' } }),
      },
      {
        name: 'settings-guard: pass on normal file',
        sub: 'settings-guard',
        script: 'PreToolUse/settings-guard.js',
        stdin: JSON.stringify({ tool_name: 'Edit', tool_input: { file_path: '/tmp/foo/app.ts' } }),
      },
      {
        name: 'read-ceiling-chunk: pass without prior ceiling failure',
        sub: 'read-ceiling-chunk',
        script: 'PreToolUse/read-ceiling-chunk.js',
        stdin: JSON.stringify({ tool_name: 'Read', session_id: '12345678-aaaa-bbbb-cccc-1234567890ab', cwd: base, tool_input: { file_path: sampleFile } }),
      },
      {
        name: 'structured-output-unwrap: pass normal input',
        sub: 'structured-output-unwrap',
        script: 'PreToolUse/structured-output-unwrap.js',
        stdin: JSON.stringify({ tool_name: 'StructuredOutput', tool_input: { ok: true } }),
      },
      {
        name: 'loop-guard: pass when CLAUDE_LOOP_GUARD unset',
        sub: 'loop-guard',
        script: 'PreToolUse/loop-guard.js',
        stdin: JSON.stringify({ tool_name: 'Bash', session_id: 'lg-01', tool_input: { command: 'ls' } }),
      },
      {
        name: 'peer-loop-guard: pass on non-send bash',
        sub: 'peer-loop-guard',
        script: 'PreToolUse/peer-loop-guard.js',
        stdin: JSON.stringify({ tool_name: 'Bash', session_id: 'plg-01', tool_input: { command: 'echo hi' } }),
      },
      {
        name: 'skill-mention-resolver: pass on prompt without slash skill',
        sub: 'skill-mention-resolver',
        script: 'UserPromptSubmit/skill-mention-resolver.js',
        stdin: JSON.stringify({ prompt: 'just a normal question about code' }),
      },
      {
        name: 'agy-papercut-log: emit {} on non-error payload',
        sub: 'agy-papercut-log',
        script: 'agy/agy-papercut-log.js',
        stdin: JSON.stringify({ toolCall: { name: 'run_command', args: { CommandLine: 'ls' } } }),
      },
      {
        name: 'agy-auto-format: emit {} on non-formattable file',
        sub: 'agy-auto-format',
        script: 'agy/agy-auto-format.js',
        stdin: JSON.stringify({ cwd: base, toolCall: { name: 'write_file', args: { Path: sampleFile } } }),
      },
    ];

    for (const c of cases) {
      const hNode = mkTmp('exp-node-');
      const hNat = mkTmp('exp-nat-');
      try {
        const mkEnv = (h) => buildEnv({
          HOME: h,
          USERPROFILE: h,
          CLAUDE_CONFIG_DIR: path.join(h, '.claude'),
          CLAUDE_SEAM_DIR: path.join(h, 'seam'),
          PAPERCUT_STORE: path.join(h, 'papercuts'),
          HOV_HOOKS_DIR: HOOKS_DIR,
          SCRIPTC_DEFERRED_REPORT: 'all',
        });
        const rNode = spawnSync(REAL_NODE, [path.join(HOOKS_DIR, c.script)], { env: mkEnv(hNode), input: c.stdin, encoding: 'utf8' });
        const rNat = spawnSync(NATIVE_BIN, [c.sub], { env: mkEnv(hNat), input: c.stdin, encoding: 'utf8' });
        assert.strictEqual(rNat.status, rNode.status, `${c.name}: status mismatch`);
        assert.strictEqual(rNat.stdout, rNode.stdout, `${c.name}: stdout mismatch`);
        assert.strictEqual(rNat.stderr, rNode.stderr, `${c.name}: stderr mismatch`);
      } finally {
        rmTmp(hNode);
        rmTmp(hNat);
      }
    }

    // End-to-end post-skip-gate native dispatch through `node-hook` (settings-guard matching `settings.json`)
    const home = path.join(base, 'postgate-home');
    const binDir = path.join(home, '.claude', '.hov-stack', 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-postgate');
    fs.mkdirSync(genDir, { recursive: true });
    fs.symlinkSync(HOOKS_DIR, path.join(home, '.claude', 'hooks'));
    const binCopy = path.join(genDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
    fs.writeFileSync(path.join(binDir, 'hov-hooks.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    const nodeLog = path.join(base, 'postgate-node.log');
    fs.writeFileSync(
      path.join(wrapNodeDir, 'node'),
      `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );

    const payload = JSON.stringify({ tool_name: 'Edit', tool_input: { file_path: '/tmp/x/settings.json' } });
    const linkLauncher = path.join(home, '.claude', 'hooks', 'bin', 'node-hook');
    const linkGuard = path.join(home, '.claude', 'hooks', 'PreToolUse', 'settings-guard.js');
    const e2eEnv = buildEnv({
      HOME: home,
      USERPROFILE: home,
      CLAUDE_CONFIG_DIR: path.join(home, '.claude'),
      CLAUDE_SEAM_DIR: path.join(home, 'seam'),
      PATH: `${wrapNodeDir}:/usr/bin:/bin`,
      SCRIPTC_DEFERRED_REPORT: 'all',
    });
    const rNat = spawnSync('/bin/sh', [linkLauncher, linkGuard], { env: e2eEnv, input: payload, encoding: 'utf8' });
    assert.strictEqual(fs.existsSync(nodeLog), false, 'post-gate settings-guard native path must not start node');
    const rNode = spawnSync('/bin/sh', [linkLauncher, linkGuard], { env: { ...e2eEnv, HOV_NATIVE_HOOKS: '0' }, input: payload, encoding: 'utf8' });
    assert.strictEqual(fs.existsSync(nodeLog), true, 'HOV_NATIVE_HOOKS=0 must start node');
    assert.strictEqual(rNat.status, rNode.status);
    assert.strictEqual(rNat.stdout, rNode.stdout);
    assert.strictEqual(rNat.stderr, rNode.stderr);
  } finally {
    rmTmp(base);
  }
});

const STATUSLINE_NATIVE_BIN = process.env.HOV_STATUSLINE_NATIVE_TEST_BIN || '';
test('compiled hov-statusline: byte-for-byte parity across local-statusline, agy-statusline, agy-title and 0-Node launcher e2e', { skip: !STATUSLINE_NATIVE_BIN }, () => {
  const base = mkTmp('statusline-native-parity-');
  try {
    const ver = spawnSync(STATUSLINE_NATIVE_BIN, ['--version'], { env: buildEnv(), encoding: 'utf8' });
    assert.strictEqual(ver.status, 0, ver.stderr);
    assert.strictEqual(ver.stdout, 'hov-statusline 1 (scriptc)\n');

    const futureReset = new Date(Date.now() + 7200 * 1000).toISOString();
    const cases = [
      {
        name: 'local-statusline: standard 3-row HUD',
        sub: 'local-statusline',
        nodeScript: path.join(STATUSLINE_DIR, 'local-statusline.mjs'),
        stdin: JSON.stringify({
          cwd: base,
          session_id: '12345678-abcd-ef01-2345-6789abcdef01',
          session_name: 'Native statusline parity',
          model: { id: 'claude-opus-5', display_name: 'Opus 5' },
          effort: { level: 'xhigh' },
          context_window: { total_input_tokens: 76837, context_window_size: 1000000, used_percentage: 24.5 },
          cost: { total_cost_usd: 1.25 },
          rate_limits: {
            five_hour: { used_percentage: 35, resets_at: Math.floor(Date.now() / 1000) + 3600 },
            seven_day: { used_percentage: 68, resets_at: Math.floor(Date.now() / 1000) + 86400 * 3 },
          },
        }),
      },
      {
        name: 'agy-statusline: translated agy payload with quota + terminal_width',
        sub: 'agy-statusline',
        nodeScript: path.join(STATUSLINE_DIR, 'agy-statusline.mjs'),
        stdin: JSON.stringify({
          cwd: base,
          conversation_id: '12345678-abcd-ef01-2345-6789abcdef01',
          conversation_title: 'Unify native engine',
          model: { id: 'Gemini 4 Neon (XHigh)', display_name: 'Gemini 4 Neon (XHigh)', effort: 'xhigh' },
          workspace: { current_dir: base, project_dir: base },
          context_window: { total_input_tokens: 88244, context_window_size: 1048576, used_percentage: 14.24 },
          quota: {
            'gemini-5h': { remaining_fraction: 0.72, reset_time: futureReset, reset_in_seconds: 7200 },
            'gemini-weekly': { remaining_fraction: 0.90, reset_in_seconds: 500000 },
          },
          terminal_width: 112,
          cost: { total_usd: 0.42 },
        }),
      },
      {
        name: 'agy-title: structured WezTerm title with truncation and plan mode',
        sub: 'agy-title',
        nodeScript: path.join(STATUSLINE_DIR, 'agy-title.mjs'),
        stdin: JSON.stringify({
          cwd: '/tmp/work/hov-stack',
          workspace: { current_dir: '/tmp/work/hov-stack', project_dir: '/tmp/work/hov-stack' },
          agent_state: 'tool_use',
          model: { id: 'Gemini 4 Neon (XHigh)', display_name: 'Gemini 4 Neon (XHigh)', effort: 'xhigh' },
          conversation_title: 'Wire WezTerm · native\nstatusline with a very long conversation title',
          cycle_mode: 'plan',
        }),
      },
      {
        name: 'agy-title: malformed JSON exits 0 silently',
        sub: 'agy-title',
        nodeScript: path.join(STATUSLINE_DIR, 'agy-title.mjs'),
        stdin: '{broken-json',
      },
    ];

    for (const c of cases) {
      const env = buildEnv({
        HOME: base,
        TMPDIR: base,
        COLUMNS: '120',
        COLORTERM: 'truecolor',
        ANTHROPIC_BASE_URL: 'disabled',
        STATUSLINE_PR_CACHE_DIR: path.join(base, 'pr-cache'),
        STATUSLINE_PR_REFRESH: '0',
        HOV_STATUSLINE_DIR: STATUSLINE_DIR,
        SCRIPTC_DEFERRED_REPORT: 'all',
      });
      const rNode = spawnSync(REAL_NODE, [c.nodeScript], { env, input: c.stdin, encoding: 'utf8' });
      const rNat = spawnSync(STATUSLINE_NATIVE_BIN, [c.sub], { env, input: c.stdin, encoding: 'utf8' });
      assert.strictEqual(rNat.status, rNode.status, `${c.name}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${c.name}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${c.name}: stderr mismatch`);
    }

    // End-to-end launcher tests (`agy-statusline.sh`, `agy-title.sh`, `local-statusline.sh`): 0 Node invocations
    const binDir = path.join(base, 'bin');
    const genDir = path.join(binDir, '.hov-statusline.gen-e2e');
    fs.mkdirSync(genDir, { recursive: true });
    const binCopy = path.join(genDir, 'hov-statusline');
    fs.copyFileSync(STATUSLINE_NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    const slSources = nativeTargets.traceTargetSources(STATUSLINE_DIR, 'hov-statusline.mjs');
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(STATUSLINE_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${slSources.join('\n')}\n`);
    fs.writeFileSync(path.join(binDir, 'hov-statusline.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    for (const [shName, payload] of [
      ['agy-title.sh', cases[2].stdin],
      ['agy-statusline.sh', cases[1].stdin],
      ['local-statusline.sh', cases[0].stdin],
    ]) {
      const nodeLog = path.join(base, `node-${shName}.log`);
      fs.writeFileSync(
        path.join(wrapNodeDir, 'node'),
        `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
        { mode: 0o755 },
      );
      const e2eEnv = buildEnv({
        HOME: base,
        TMPDIR: base,
        COLUMNS: '120',
        COLORTERM: 'truecolor',
        ANTHROPIC_BASE_URL: 'disabled',
        STATUSLINE_PR_CACHE_DIR: path.join(base, 'pr-cache'),
        STATUSLINE_PR_REFRESH: '0',
        HOV_NATIVE_BIN_DIR: binDir,
        PATH: `${wrapNodeDir}:/usr/bin:/bin`,
        SCRIPTC_DEFERRED_REPORT: 'all',
      });
      const shPath = path.join(STATUSLINE_DIR, shName);
      const rNat = spawnSync('/bin/sh', [shPath], { env: e2eEnv, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), false, `${shName} native path must not start node`);
      const rNode = spawnSync('/bin/sh', [shPath], { env: { ...e2eEnv, HOV_NATIVE_HOOKS: '0' }, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), true, `${shName} HOV_NATIVE_HOOKS=0 must start node`);
      assert.strictEqual(rNat.status, rNode.status, `${shName}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${shName}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${shName}: stderr mismatch`);
    }
  } finally {
    rmTmp(base);
  }
});

const PAPERCUT_NATIVE_BIN = process.env.PAPERCUT_NATIVE_TEST_BIN || '';
test('compiled papercut-hooks: byte-for-byte parity across Read ceiling, StructuredOutput unwrap, papercut-log and 0-Node run-hook.sh e2e', { skip: !PAPERCUT_NATIVE_BIN }, () => {
  const base = mkTmp('papercut-native-parity-');
  try {
    const ver = spawnSync(PAPERCUT_NATIVE_BIN, ['--version'], { env: buildEnv(), encoding: 'utf8' });
    assert.strictEqual(ver.status, 0, ver.stderr);
    assert.strictEqual(ver.stdout, 'papercut-hooks 1 (scriptc)\n');

    const bigFile = path.join(base, 'big.log');
    fs.writeFileSync(bigFile, Array.from({ length: 3000 }, (_, i) => `line ${i + 1}`).join('\n') + '\n');
    const sid = '12345678-1111-2222-3333-444455556666';
    const failPayload = JSON.stringify({
      hook_event_name: 'PostToolUseFailure',
      session_id: sid,
      cwd: base,
      tool_name: 'Read',
      tool_input: { file_path: bigFile, offset: 1, limit: 2000 },
      error: 'File content (85675 tokens) exceeds maximum allowed tokens (25000). Use offset and limit parameters.',
    });
    const readRetryPayload = JSON.stringify({
      hook_event_name: 'PreToolUse',
      session_id: sid,
      cwd: base,
      tool_name: 'Read',
      tool_input: { file_path: bigFile, offset: 1, limit: 2000 },
    });
    const readSmallPayload = JSON.stringify({
      hook_event_name: 'PreToolUse',
      session_id: sid,
      cwd: base,
      tool_name: 'Read',
      tool_input: { file_path: bigFile, offset: 1, limit: 100 },
    });

    // Step 1: papercut-log captures the ceiling failure identically
    const storeNode = path.join(base, 'store-node');
    const storeNat = path.join(base, 'store-nat');
    const envFor = (store) => buildEnv({ HOME: base, PAPERCUT_STORE: store, SCRIPTC_DEFERRED_REPORT: 'all' });

    const logNode = spawnSync(REAL_NODE, [path.join(PAPERCUT_PLUGIN_DIR, 'hooks', 'papercut-log.js')], { env: envFor(storeNode), input: failPayload, encoding: 'utf8' });
    const logNat = spawnSync(PAPERCUT_NATIVE_BIN, ['papercut-log'], { env: envFor(storeNat), input: failPayload, encoding: 'utf8' });
    assert.strictEqual(logNat.status, logNode.status);
    assert.strictEqual(logNat.stdout, logNode.stdout);
    assert.strictEqual(logNat.stderr, logNode.stderr);

    // Step 2: read-ceiling-chunk denies the oversize retry and passes the small window identically
    for (const [label, payload] of [['oversize retry deny', readRetryPayload], ['small window pass', readSmallPayload]]) {
      const rNode = spawnSync(REAL_NODE, [path.join(PAPERCUT_PLUGIN_DIR, 'hooks', 'read-ceiling-chunk.js')], { env: envFor(storeNode), input: payload, encoding: 'utf8' });
      const rNat = spawnSync(PAPERCUT_NATIVE_BIN, ['read-ceiling-chunk'], { env: envFor(storeNat), input: payload, encoding: 'utf8' });
      assert.strictEqual(rNat.status, rNode.status, `${label}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${label}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${label}: stderr mismatch`);
    }

    // Step 3: End-to-end `plugins/papercut/hooks/run-hook.sh` -> compiled binary with 0 Node starts
    const binDir = path.join(base, 'bin');
    const genDir = path.join(binDir, '.papercut-hooks.gen-e2e');
    fs.mkdirSync(genDir, { recursive: true });
    const binCopy = path.join(genDir, 'papercut-hooks');
    fs.copyFileSync(PAPERCUT_NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    const pcSources = nativeTargets.traceTargetSources(PAPERCUT_PLUGIN_DIR, 'hooks/papercut-hooks.js');
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(PAPERCUT_PLUGIN_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${pcSources.join('\n')}\n`);
    fs.writeFileSync(path.join(binDir, 'papercut-hooks.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    const nodeLog = path.join(base, 'papercut-node.log');
    fs.writeFileSync(
      path.join(wrapNodeDir, 'node'),
      `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );
    const runHook = path.join(PAPERCUT_PLUGIN_DIR, 'hooks', 'run-hook.sh');
    const readHook = path.join(PAPERCUT_PLUGIN_DIR, 'hooks', 'read-ceiling-chunk.js');
    const storeE2eNat = path.join(base, 'store-e2e-nat');
    const storeE2eNode = path.join(base, 'store-e2e-node');
    fs.cpSync(storeNat, storeE2eNat, { recursive: true });
    fs.cpSync(storeNat, storeE2eNode, { recursive: true });
    const e2eEnv = buildEnv({
      HOME: base,
      PAPERCUT_STORE: storeE2eNat,
      HOV_NATIVE_BIN_DIR: binDir,
      PATH: `${wrapNodeDir}:/usr/bin:/bin`,
      SCRIPTC_DEFERRED_REPORT: 'all',
    });
    const e2eNat = spawnSync('/bin/sh', [runHook, readHook], { env: e2eEnv, input: readRetryPayload, encoding: 'utf8' });
    assert.strictEqual(fs.existsSync(nodeLog), false, 'run-hook.sh native path must not start node');
    assert.match(e2eNat.stdout, /permissionDecision.*deny/);

    const e2eNode = spawnSync('/bin/sh', [runHook, readHook], { env: { ...e2eEnv, PAPERCUT_STORE: storeE2eNode, HOV_NATIVE_HOOKS: '0' }, input: readRetryPayload, encoding: 'utf8' });
    assert.strictEqual(fs.existsSync(nodeLog), true, 'run-hook.sh HOV_NATIVE_HOOKS=0 must start node');
    assert.strictEqual(e2eNat.status, e2eNode.status);
    assert.strictEqual(e2eNat.stdout, e2eNode.stdout);
  } finally {
    rmTmp(base);
  }
});

test('node-hook direct PreToolUse/git-guard.js (Codex path) hits native git-guard-raw with 0 Node starts and exact parity', {
  skip: !NATIVE_BIN ? 'set HOV_NATIVE_TEST_BIN to run compiled parity tests' : false,
}, () => {
  const base = mkTmp('node-hook-direct-git-guard-');
  try {
    const binDir = path.join(base, 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-codex');
    fs.mkdirSync(genDir, { recursive: true });
    const binCopy = path.join(genDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
    fs.writeFileSync(path.join(binDir, 'hov-hooks.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    const nodeLog = path.join(base, 'node-hits.log');
    fs.writeFileSync(
      path.join(wrapNodeDir, 'node'),
      `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 },
    );

    const gitGuardJs = path.join(HOOKS_DIR, 'PreToolUse', 'git-guard.js');
    const envBase = buildEnv({
      HOME: base,
      HOV_NATIVE_BIN_DIR: binDir,
      PATH: `${wrapNodeDir}:/usr/bin:/bin`,
      SCRIPTC_DEFERRED_REPORT: 'all',
    });

    const cases = [
      ['allow', JSON.stringify({ tool_name: 'Bash', cwd: base, tool_input: { command: 'git status' } })],
      ['deny-add-all', JSON.stringify({ tool_name: 'Bash', cwd: base, tool_input: { command: 'git add -A' } })],
      ['deny-force-push', JSON.stringify({ tool_name: 'Bash', cwd: base, tool_input: { command: 'git push --force origin feat' } })],
    ];

    for (const [label, payload] of cases) {
      try { fs.unlinkSync(nodeLog); } catch { /* absent */ }
      const rNat = spawnSync('/bin/sh', [LAUNCHER, gitGuardJs], { env: envBase, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), false, `${label}: native path must not start node`);

      const rNode = spawnSync('/bin/sh', [LAUNCHER, gitGuardJs], {
        env: { ...envBase, HOV_NATIVE_HOOKS: '0' },
        input: payload,
        encoding: 'utf8',
      });
      assert.strictEqual(fs.existsSync(nodeLog), true, `${label}: fallback path must start node`);
      assert.strictEqual(rNat.status, rNode.status, `${label}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${label}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${label}: stderr mismatch`);
      if (label.startsWith('deny')) {
        assert.match(rNat.stdout, /"permissionDecision":"deny"/, `${label}: expected deny decision`);
      }
    }

    // Closed fd 0 must fail open cleanly.
    const rClosed = runClosedFd0(['/bin/sh', LAUNCHER, gitGuardJs], envBase);
    assert.strictEqual(rClosed.status, 0, rClosed.stderr);
    assert.strictEqual(rClosed.stdout, '');
  } finally {
    rmTmp(base);
  }
});

test('compiled hov-hooks: heavy-job-headroom, gateway-models-refresh, compact-preserve parity & 0-Node admission-run E2E', {
  skip: !NATIVE_BIN ? 'set HOV_NATIVE_TEST_BIN to run compiled parity tests' : false,
}, () => {
  const base = mkTmp('hov-hooks-cluster2-');
  try {
    // 1. heavy-job-headroom CLI differential parity (memory/swap limit normalization + headroom check)
    const headroomScript = path.join(REPO_ROOT, 'scripts', 'heavy-job-headroom.js');
    const procOk = path.join(base, 'proc-ok');
    const procLow = path.join(base, 'proc-low');
    for (const [dir, availKb] of [[procOk, 16 * 1024 * 1024], [procLow, 100 * 1024]]) {
      fs.mkdirSync(path.join(dir, 'pressure'), { recursive: true });
      fs.writeFileSync(
        path.join(dir, 'meminfo'),
        `MemTotal:       41943040 kB\nMemAvailable:   ${availKb} kB\nSwapFree:       8388608 kB\n`
      );
      fs.writeFileSync(
        path.join(dir, 'pressure', 'memory'),
        'some avg10=0.10 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n'
      );
    }
    const headroomCases = [
      { label: 'ok headroom', args: [], env: { CLAUDE_HEAVY_JOB_TEST_MODE: '1', CLAUDE_HEAVY_JOB_TEST_PROC_ROOT: procOk } },
      { label: 'low headroom pressure (exit 75)', args: [], env: { CLAUDE_HEAVY_JOB_TEST_MODE: '1', CLAUDE_HEAVY_JOB_TEST_PROC_ROOT: procLow } },
      { label: 'normalize-memory-limit 4G', args: ['--normalize-memory-limit', '4G'], env: {} },
      { label: 'normalize-memory-limit off', args: ['--normalize-memory-limit', 'off'], env: {} },
      { label: 'normalize-memory-limit malformed', args: ['--normalize-memory-limit', 'bogus'], env: {} },
      { label: 'normalize-swap-limit default', args: ['--normalize-swap-limit', '', '4294967296'], env: {} },
      { label: 'normalize-swap-limit 2.5GiB', args: ['--normalize-swap-limit', '2.5GiB', '4294967296'], env: {} },
      { label: 'normalize-swap-limit none', args: ['--normalize-swap-limit', 'none', '4294967296'], env: {} },
    ];
    for (const c of headroomCases) {
      const env = buildEnv({ SCRIPTC_DEFERRED_REPORT: 'all', ...c.env });
      const rNode = spawnSync(REAL_NODE, [headroomScript, ...c.args], { env, encoding: 'utf8' });
      const rNat = spawnSync(NATIVE_BIN, ['heavy-job-headroom', ...c.args], { env, encoding: 'utf8' });
      assert.strictEqual(rNat.status, rNode.status, `${c.label}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${c.label}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${c.label}: stderr mismatch`);
    }

    // 2. End-to-end heavy-job-admission-run.sh with fresh hov-hooks generation -> 0 Node starts for all 3 headroom calls
    const binDir = path.join(base, 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-c2');
    fs.mkdirSync(genDir, { recursive: true });
    const binCopy = path.join(genDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), HOV_HOOKS_ROUTES);
    fs.writeFileSync(path.join(binDir, 'hov-hooks.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    const nodeLog = path.join(base, 'node-hits.log');
    const wrapNode = path.join(wrapNodeDir, 'node');
    fs.writeFileSync(
      wrapNode,
      `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 }
    );
    const fakeSysdDir = path.join(base, 'fake-sysd');
    fs.mkdirSync(fakeSysdDir, { recursive: true });
    fs.writeFileSync(
      path.join(fakeSysdDir, 'systemd-run'),
      '#!/bin/sh\nwhile [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n',
      { mode: 0o755 }
    );
    const runtimeDir = path.join(base, 'runtime');
    fs.mkdirSync(runtimeDir, { mode: 0o700 });
    const runner = path.join(HOOKS_DIR, 'lib', 'heavy-job-admission-run.sh');
    const runEnv = buildEnv({
      HOME: base,
      PATH: `${fakeSysdDir}:${wrapNodeDir}:/usr/bin:/bin`,
      HOV_NATIVE_BIN_DIR: binDir,
      CLAUDE_HEAVY_JOB_TEST_MODE: '1',
      CLAUDE_HEAVY_JOB_TEST_PROC_ROOT: procOk,
      CLAUDE_HEAVY_JOB_TEST_RUNTIME_DIR: runtimeDir,
      CLAUDE_CODE_TOOL_MEMORY_LIMIT: '4G',
      HOV_STACK_TOOL_SWAP_LIMIT: '2G',
      SCRIPTC_DEFERRED_REPORT: 'all',
    });
    const rAdmitNat = spawnSync('/bin/bash', [runner, wrapNode, headroomScript, 'echo admitted-ok'], {
      env: runEnv,
      encoding: 'utf8',
    });
    assert.strictEqual(rAdmitNat.status, 0, rAdmitNat.stderr);
    assert.strictEqual(rAdmitNat.stdout.trim(), 'admitted-ok');
    assert.strictEqual(fs.existsSync(nodeLog), false, 'native heavy-job-admission-run.sh must start 0 Node processes');

    const rAdmitNode = spawnSync('/bin/bash', [runner, wrapNode, headroomScript, 'echo admitted-ok'], {
      env: { ...runEnv, HOV_NATIVE_HOOKS: '0' },
      encoding: 'utf8',
    });
    assert.strictEqual(rAdmitNode.status, 0, rAdmitNode.stderr);
    assert.strictEqual(rAdmitNode.stdout, rAdmitNat.stdout);
    const nodeHits = fs.readFileSync(nodeLog, 'utf8').trim().split('\n').filter(Boolean).length;
    assert.strictEqual(nodeHits, 3, `HOV_NATIVE_HOOKS=0 fallback must invoke Node 3 times, got ${nodeHits}`);

    // 3. End-to-end node-hook dispatch for gateway-models-refresh.js & compact-preserve.js (0 Node starts + exact parity)
    for (const [label, relScript, payload] of [
      ['gateway-models-refresh', 'SessionStart/gateway-models-refresh.js', JSON.stringify({ hook_event_name: 'SessionStart', source: 'startup' })],
      ['compact-preserve auto', 'PreCompact/compact-preserve.js', JSON.stringify({ hook_event_name: 'PreCompact', trigger: 'auto', custom_instructions: '' })],
      ['compact-preserve manual focus', 'PreCompact/compact-preserve.js', JSON.stringify({ hook_event_name: 'PreCompact', trigger: 'manual', custom_instructions: 'keep only auth' })],
    ]) {
      try { fs.unlinkSync(nodeLog); } catch { /* absent */ }
      const scriptAbs = path.join(HOOKS_DIR, relScript);
      const hookEnv = buildEnv({
        HOME: base,
        HOV_NATIVE_BIN_DIR: binDir,
        PATH: `${wrapNodeDir}:/usr/bin:/bin`,
        SCRIPTC_DEFERRED_REPORT: 'all',
      });
      const rNat = spawnSync('/bin/sh', [LAUNCHER, scriptAbs], { env: hookEnv, input: payload, encoding: 'utf8' });
      assert.strictEqual(fs.existsSync(nodeLog), false, `${label}: native node-hook must start 0 Node processes`);
      const rNode = spawnSync('/bin/sh', [LAUNCHER, scriptAbs], {
        env: { ...hookEnv, HOV_NATIVE_HOOKS: '0' },
        input: payload,
        encoding: 'utf8',
      });
      assert.strictEqual(fs.existsSync(nodeLog), true, `${label}: HOV_NATIVE_HOOKS=0 must start Node`);
      assert.strictEqual(rNat.status, rNode.status, `${label}: status mismatch`);
      assert.strictEqual(rNat.stdout, rNode.stdout, `${label}: stdout mismatch`);
      assert.strictEqual(rNat.stderr, rNode.stderr, `${label}: stderr mismatch`);
    }
  } finally {
    rmTmp(base);
  }
});

const WSL_CDP_NATIVE_BIN = process.env.WSL_CDP_NATIVE_TEST_BIN || '';
test('compiled wsl-cdp-drive: real WebSocket/CDP parity against fake-browser.mjs and 0-Node wsl-cdp CLI e2e', {
  skip: !WSL_CDP_NATIVE_BIN ? 'set WSL_CDP_NATIVE_TEST_BIN to run compiled wsl-cdp parity tests' : false,
}, async () => {
  const base = mkTmp('wsl-cdp-native-parity-');
  const fakeBrowserMod = await import(path.join(WSL_CDP_PLUGIN_DIR, 'tests', 'fake-browser.mjs'));
  const browser = await fakeBrowserMod.startBrowser();
  try {
    const ver = spawnSync(WSL_CDP_NATIVE_BIN, ['--version'], { env: buildEnv(), encoding: 'utf8' });
    assert.strictEqual(ver.status, 0, ver.stderr);
    assert.strictEqual(ver.stdout, 'wsl-cdp-drive 1 (scriptc)\n');

    // Stage immutable generation + published native-dispatch.sh in sandbox binDir
    const binDir = path.join(base, 'bin');
    const genDir = path.join(binDir, '.wsl-cdp-drive.gen-e2e');
    fs.mkdirSync(genDir, { recursive: true });
    const binCopy = path.join(genDir, 'wsl-cdp-drive');
    fs.copyFileSync(WSL_CDP_NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    const wslSources = nativeTargets.traceTargetSources(WSL_CDP_PLUGIN_DIR, 'wsl-cdp-drive.mjs');
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(WSL_CDP_PLUGIN_DIR)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${wslSources.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), '');
    fs.copyFileSync(DISPATCH_LIB, path.join(binDir, 'native-dispatch.sh'));
    fs.writeFileSync(path.join(binDir, 'wsl-cdp-drive.current'), `${genDir}\n`);

    const wrapNodeDir = path.join(base, 'wrap-node');
    fs.mkdirSync(wrapNodeDir, { recursive: true });
    const nodeLog = path.join(base, 'wsl-node.log');
    fs.writeFileSync(
      path.join(wrapNodeDir, 'node'),
      `#!/bin/sh\necho hit >> ${JSON.stringify(nodeLog)}\nexec ${JSON.stringify(REAL_NODE)} "$@"\n`,
      { mode: 0o755 }
    );

    const cliBin = path.join(WSL_CDP_PLUGIN_DIR, 'wsl-cdp');
    const stateNat = path.join(base, 'state-nat');
    const stateNode = path.join(base, 'state-node');
    const mkCliEnv = (stateDir, extra = {}) => buildEnv({
      HOME: base,
      PATH: `${wrapNodeDir}:/usr/bin:/bin`,
      HOV_NATIVE_BIN_DIR: binDir,
      WSL_CDP_PORT: String(browser.port),
      WSL_CDP_STATE: stateDir,
      WSL_CDP_SESSIONS_DIR: '',
      WSL_CDP_OWNER: 'sess-native-e2e',
      WSL_CDP_OWNER_PID: String(process.pid),
      WSL_CDP_TAB_SWEEP: '0',
      WSL_CDP_TAB_NOW: '1800000000',
      SCRIPTC_DEFERRED_REPORT: 'all',
      ...extra,
    });

    const runCliAsync = (args, env) => new Promise((resolve) => {
      const child = spawn('/bin/bash', [cliBin, ...args], { env });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.stderr.on('data', (d) => { stderr += d; });
      child.on('close', (status) => resolve({ status, stdout, stderr }));
    });

    // Native run through bash CLI: open -> eval -> text -> tabs --mine --long -> hold -> release -> gc --dry-run
    const url = 'https://site.example/native-e2e';
    const openNat = await runCliAsync(['open', url], mkCliEnv(stateNat));
    assert.strictEqual(openNat.status, 0, openNat.stderr);
    const tabNat = openNat.stdout.trim().split('\t')[0];
    assert.ok(tabNat, `expected tab id from native open, got: ${openNat.stdout}`);
    assert.strictEqual(openNat.stdout.trim(), `${tabNat}\t${url}`);

    const evalNat = await runCliAsync(['eval', '1+1', tabNat], mkCliEnv(stateNat));
    assert.strictEqual(evalNat.status, 0, evalNat.stderr);
    assert.strictEqual(evalNat.stdout.trim(), '"evaluated:1+1"');

    const textNat = await runCliAsync(['text', tabNat], mkCliEnv(stateNat));
    assert.strictEqual(textNat.status, 0, textNat.stderr);
    assert.strictEqual(textNat.stdout.trim(), `text of ${url}`);

    const holdNat = await runCliAsync(['hold', tabNat], mkCliEnv(stateNat));
    assert.strictEqual(holdNat.status, 0, holdNat.stderr);
    assert.strictEqual(holdNat.stdout.trim(), `${tabNat}\theld`);

    const tabsNat = await runCliAsync(['tabs', '--mine', '--long'], mkCliEnv(stateNat));
    assert.strictEqual(tabsNat.status, 0, tabsNat.stderr);
    assert.match(tabsNat.stdout, new RegExp(`${tabNat}\\tsess-nat\\tmine\\theld`));

    // Prove 0 Node starts across all 5 native browser CLI commands!
    assert.strictEqual(fs.existsSync(nodeLog), false, 'native wsl-cdp CLI path must start 0 Node processes');

    // Run identical operations under HOV_NATIVE_HOOKS=0 fallback and assert exact parity
    const openNode = await runCliAsync(['open', '--new', url], mkCliEnv(stateNode, { HOV_NATIVE_HOOKS: '0' }));
    assert.strictEqual(openNode.status, 0, openNode.stderr);
    const tabNode = openNode.stdout.trim().split('\t')[0];
    const evalNode = await runCliAsync(['eval', '1+1', tabNode], mkCliEnv(stateNode, { HOV_NATIVE_HOOKS: '0' }));
    const textNode = await runCliAsync(['text', tabNode], mkCliEnv(stateNode, { HOV_NATIVE_HOOKS: '0' }));
    assert.strictEqual(evalNat.stdout, evalNode.stdout);
    assert.strictEqual(textNat.stdout, textNode.stdout);
    assert.strictEqual(fs.existsSync(nodeLog), true, 'HOV_NATIVE_HOOKS=0 must fall back to Node');
  } finally {
    await browser.close();
    rmTmp(base);
  }
});
