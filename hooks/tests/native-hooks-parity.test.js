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
 *      across all 7 guards + `bash-all`, comparing stdout, stderr, exit code,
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
const { spawnSync } = require('node:child_process');

const { buildEnv, mkTmp, rmTmp } = require('./lib/harness');
const manifest = require('../lib/native-hooks-manifest');
const hovHooks = require('../bin/hov-hooks');

const HOOKS_DIR = path.resolve(__dirname, '..');
const LAUNCHER = path.join(HOOKS_DIR, 'bin', 'node-hook');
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

function traceLocalRequires(entryAbs) {
  const seen = new Set();
  const stack = [fs.realpathSync(entryAbs)];
  const re = /\brequire\(\s*['"](\.[^'"]+)['"]\s*\)/g;
  while (stack.length > 0) {
    const file = stack.pop();
    if (seen.has(file)) continue;
    seen.add(file);
    const src = fs.readFileSync(file, 'utf8');
    let m;
    while ((m = re.exec(src)) !== null) {
      const target = m[1];
      let resolved = path.resolve(path.dirname(file), target);
      if (!fs.existsSync(resolved) && fs.existsSync(`${resolved}.js`)) {
        resolved = `${resolved}.js`;
      }
      assert.ok(fs.existsSync(resolved), `Unresolved local require('${target}') from ${file}`);
      stack.push(fs.realpathSync(resolved));
    }
  }
  const hooksReal = fs.realpathSync(HOOKS_DIR);
  return [...seen]
    .map((abs) => {
      const rel = path.relative(hooksReal, abs).split(path.sep).join('/');
      assert.ok(!rel.startsWith('..'), `Compiled source escapes hooks/: ${abs}`);
      return rel;
    })
    .sort();
}

test('manifest: NATIVE_HOOK_SOURCES matches the exact transitive local require() graph of hov-hooks.js', () => {
  const traced = traceLocalRequires(HOV_HOOKS_JS);
  assert.deepStrictEqual(manifest.NATIVE_HOOK_SOURCES, traced);
  assert.deepStrictEqual([...manifest.NATIVE_HOOK_SOURCES].sort(), manifest.NATIVE_HOOK_SOURCES);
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

  // Rewrite (grep-cost-guard opaque pattern)
  const rwOut = hovHooks.runBashAll(mkPayload('grep -E "$PAT" file.txt'));
  assert.strictEqual(hovHooks.classifyOutput(rwOut, '').rank, 2, `expected rewrite, got ${rwOut}`);

  // Ask beats rewrite: discord write + opaque grep in one compound command
  const askBeatRw = hovHooks.runBashAll(
    mkPayload('grep -E "$PAT" file.txt && discord-cli send --channel 123456 --text hi'),
  );
  assert.strictEqual(hovHooks.classifyOutput(askBeatRw, '').rank, 3, `expected ask > rewrite, got ${askBeatRw}`);

  // Deny beats ask + rewrite: git push --force + discord write + opaque grep
  const denyBeatAsk = hovHooks.runBashAll(
    mkPayload('git push --force origin main && discord-cli send --channel 123456 --text hi && grep -E "$PAT" file.txt'),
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

  const minimalEnv = buildEnv({ HOOK_PROFILE: 'minimal' });
  const rMin = spawnSync(REAL_NODE, [HOV_HOOKS_JS, 'git-guard'], { env: minimalEnv, input: forcePush, encoding: 'utf8' });
  assert.strictEqual(rMin.status, 0);
  assert.strictEqual(rMin.stdout, '', 'HOOK_PROFILE=minimal must silence git-guard');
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
    fs.mkdirSync(path.join(dir, 'lib'), { recursive: true });
    for (const f of [
      'PreToolUse/grep-cost-guard.js',
      'PreToolUse/heavy-job-admission.js',
      'PreToolUse/whatsapp-guard.js',
      'PreToolUse/shape-rewrite.js',
      'PreToolUse/git-guard.js',
      'PreToolUse/other-guard.js',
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

  const binPath = path.join(home, '.claude', '.hov-stack', 'bin', 'hov-hooks');
  fs.writeFileSync(
    binPath,
    '#!/bin/sh\nprintf "NATIVE:%s|DIR=%s|NODE=%s|IN=%s" "$1" "$HOV_HOOKS_DIR" "$HOV_NODE_BIN" "$(cat; echo x)"\n',
    { mode: 0o755 },
  );
  fs.writeFileSync(`${binPath}.root`, `${fs.realpathSync(realHooks)}\n`);
  fs.writeFileSync(`${binPath}.files`, `${tracked.join('\n')}\n`);

  const env = buildEnv({
    HOME: home,
    PATH: `${shimsDir}:${realNodeDir}:/usr/bin:/bin`,
    SHIM_LOG: path.join(base, 'shim.log'),
    NODE_LOG: path.join(base, 'node.log'),
  });
  return { base, home, realHooks, otherHooks, realNodeDir, binPath, tracked, env };
}

test('node-hook native dispatch: all 5 registered Bash guards exec hov-hooks via symlinked ~/.claude/hooks with 0 node/shim calls', () => {
  const w = makeStubWorld();
  try {
    const linkHooks = path.join(w.home, '.claude', 'hooks');
    const cases = [
      ['grep-cost-guard', [`${linkHooks}/PreToolUse/grep-cost-guard.js`], ''],
      ['heavy-job-admission', [`${linkHooks}/PreToolUse/heavy-job-admission.js`], path.join(w.realNodeDir, 'node')],
      ['whatsapp-guard', [`${linkHooks}/PreToolUse/whatsapp-guard.js`], ''],
      ['shape-rewrite', [`${linkHooks}/PreToolUse/shape-rewrite.js`], ''],
      ['git-guard', [`${linkHooks}/run-with-flags.js`, 'pre:git-guard', 'PreToolUse/git-guard.js', 'standard,strict'], ''],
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
          `NATIVE:${sub}|DIR=${linkHooks}|NODE=${wantNode}|IN=${input}x`,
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
      assert.match(run(sh, [`${linkHooks}/PreToolUse/other-guard.js`]).stdout, /^NODE:/, `${label} non-native guard`);

      // 4. Inherited _hn_* env vars cannot hijack dispatch or fake freshness
      const hijack = run(sh, [`${linkHooks}/PreToolUse/other-guard.js`], {
        _hn_nsub: 'grep-cost-guard',
        _hn_ndir: linkHooks,
        _hn_nok: '1',
        _hn_ncnt: '99',
        _hn_nbin: w.binPath,
      });
      assert.match(hijack.stdout, /^NODE:/, `${label} env leak cannot hijack non-native hook`);

      // 5. Closed fd 0 falls open cleanly to Node
      const closed = runClosedFd0([...sh, LAUNCHER, ...gcg], w.env);
      assert.strictEqual(closed.status, 0, `${label} closed fd 0: ${closed.stderr}`);
      assert.match(closed.stdout, /^NODE:/, `${label} closed fd 0 falls back to Node`);
    }

    // 6. Touching ANY tracked source file newer than hov-hooks (-nt) forces fallback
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

    // 8. Empty .files sidecar forces fallback
    const savedFiles = fs.readFileSync(`${w.binPath}.files`, 'utf8');
    fs.writeFileSync(`${w.binPath}.files`, '\n');
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'empty .files must fall back to Node');
    fs.writeFileSync(`${w.binPath}.files`, savedFiles);

    // 9. Missing .root sidecar forces fallback
    const savedRoot = fs.readFileSync(`${w.binPath}.root`, 'utf8');
    fs.unlinkSync(`${w.binPath}.root`);
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'missing .root must fall back to Node');
    fs.writeFileSync(`${w.binPath}.root`, savedRoot);

    // 10. Non-executable binary forces fallback
    fs.chmodSync(w.binPath, 0o644);
    assert.match(run(SHELLS[0], gcg).stdout, /^NODE:/, 'non-executable binary must fall back to Node');
  } finally {
    rmTmp(w.base);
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

test('compiled native binary: byte-identical differential matrix across all 7 guards + bash-all', { skip: !NATIVE_BIN }, () => {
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
    { name: 'shape: rewrite cmdsub in worktree', sub: 'shape-rewrite', nodeArgs: ['PreToolUse/shape-rewrite.js'], stdin: bash('echo $(date)', { cwd: wtRoot }) },
    { name: 'shape: malformed json', sub: 'shape-rewrite', nodeArgs: ['PreToolUse/shape-rewrite.js'], stdin: '{bad' },

    // --- bash-all (Node hov-hooks.js vs compiled hov-hooks) ---
    { name: 'bash-all: allow ls', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('ls -la') },
    { name: 'bash-all: deny force push', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('git push --force origin main') },
    { name: 'bash-all: ask beats rewrite', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('grep -E "$PAT" a.txt && discord-cli send --channel 123456 --text hi') },
    { name: 'bash-all: deny beats ask', sub: 'bash-all', nodeArgs: ['bin/hov-hooks.js', 'bash-all'], stdin: bash('git push --force origin main && discord-cli send --channel 123456 --text hi') },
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
          CLAUDE_SEAM_DIR: path.join(homeNode, 'seam'),
          PAPERCUT_STORE: path.join(homeNode, 'papercuts.jsonl'),
          TMPDIR: '/tmp',
          ...(c.env || {}),
        };
        const extraNativeEnv = {
          HOME: homeNative,
          USERPROFILE: homeNative,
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

        // Compare seam heartbeat guard name & papercut records written under HOME
        const nodeFiles = readTreeRaw(homeNode);
        const natFiles = readTreeRaw(homeNative);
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
    fs.mkdirSync(binDir, { recursive: true });
    fs.symlinkSync(HOOKS_DIR, path.join(home, '.claude', 'hooks'));

    // Copy compiled binary into throwaway HOME and stamp fresh .root + .files
    const binCopy = path.join(binDir, 'hov-hooks');
    fs.copyFileSync(NATIVE_BIN, binCopy);
    fs.chmodSync(binCopy, 0o755);
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(binCopy, future, future);
    fs.writeFileSync(`${binCopy}.root`, `${fs.realpathSync(HOOKS_DIR)}\n`);
    fs.writeFileSync(`${binCopy}.files`, `${manifest.NATIVE_HOOK_SOURCES.join('\n')}\n`);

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
      assert.strictEqual(rNative.status, rNode.status, `exit mismatch (${cmd})`);
      assert.strictEqual(rNative.stdout, rNode.stdout, `stdout mismatch (${cmd})`);
      assert.strictEqual(rNative.stderr, rNode.stderr, `stderr mismatch (${cmd})`);
    }
  } finally {
    rmTmp(base);
  }
});
