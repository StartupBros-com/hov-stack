'use strict';
// Black-box tests for Antigravity CLI (agy) PostToolUse (auto-format,
// papercut-log) and Stop (verify-on-stop) hook adapters and their sh launchers.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const HOOKS_DIR = path.resolve(__dirname, '..', 'agy');
const AUTO_FORMAT_SH = path.join(HOOKS_DIR, 'agy-auto-format.sh');
const VERIFY_STOP_SH = path.join(HOOKS_DIR, 'agy-verify-on-stop.sh');
const PAPERCUT_SH = path.join(HOOKS_DIR, 'agy-papercut-log.sh');

function mkTmp(prefix) {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

function runSh(script, payload, { env = {}, cwd = os.tmpdir() } = {}) {
  const input = typeof payload === 'string' ? payload : JSON.stringify(payload);
  const res = spawnSync('/bin/sh', [script], {
    input,
    cwd,
    encoding: 'utf8',
    timeout: 15000,
    env: { ...process.env, ...env },
  });
  assert.strictEqual(res.status, 0, `${path.basename(script)} failed: ${res.stderr}`);
  return JSON.parse(res.stdout.trim());
}

// ---------------------------------------------------------------------------
// 1. agy-auto-format.{sh,js}
// ---------------------------------------------------------------------------

test('agy-auto-format formats relative JS/TS Path resolved against input.cwd, not process cwd', () => {
  const dir = mkTmp('agy-fmt-');
  const elsewhere = mkTmp('agy-elsewhere-');
  try {
    // Fake local biome binary that records the exact file path it was asked to format.
    const binDir = path.join(dir, 'node_modules', '.bin');
    fs.mkdirSync(binDir, { recursive: true });
    const logFile = path.join(dir, 'biome.log');
    fs.writeFileSync(path.join(dir, 'biome.json'), '{}\n');
    fs.writeFileSync(
      path.join(binDir, 'biome'),
      `#!/bin/sh\nprintf '%s\\n' "$*" > ${JSON.stringify(logFile)}\n`,
      { mode: 0o755 },
    );
    fs.mkdirSync(path.join(dir, 'src'), { recursive: true });
    const target = path.join(dir, 'src', 'app.ts');
    fs.writeFileSync(target, 'export const x=1;\n');

    // Run from `elsewhere` (simulating agy running hooks with cwd = ~/.gemini/config/).
    const out = runSh(AUTO_FORMAT_SH, {
      hookEventName: 'PostToolUse',
      cwd: dir,
      toolCall: { id: 't1', name: 'edit_file', args: { Path: 'src/app.ts' } },
    }, { cwd: elsewhere });
    assert.deepStrictEqual(out, {});
    assert.ok(fs.existsSync(logFile), 'local biome should have run');
    const args = fs.readFileSync(logFile, 'utf8').trim();
    assert.ok(args.includes('check --write') && args.includes(target), `unexpected biome args: ${args}`);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
    fs.rmSync(elsewhere, { recursive: true, force: true });
  }
});

test('agy-auto-format skips non-JS/TS files and failed calls', () => {
  const dir = mkTmp('agy-fmt-skip-');
  try {
    const binDir = path.join(dir, 'node_modules', '.bin');
    fs.mkdirSync(binDir, { recursive: true });
    const logFile = path.join(dir, 'biome.log');
    fs.writeFileSync(path.join(dir, 'biome.json'), '{}\n');
    fs.writeFileSync(
      path.join(binDir, 'biome'),
      `#!/bin/sh\necho ran > ${JSON.stringify(logFile)}\n`,
      { mode: 0o755 },
    );
    fs.writeFileSync(path.join(dir, 'README.md'), '# hi\n');
    fs.writeFileSync(path.join(dir, 'bad.ts'), 'export const x=1;\n');

    assert.deepStrictEqual(runSh(AUTO_FORMAT_SH, {
      hookEventName: 'PostToolUse',
      cwd: dir,
      toolCall: { id: 't1', name: 'write_file', args: { Path: path.join(dir, 'README.md') } },
    }), {});
    assert.deepStrictEqual(runSh(AUTO_FORMAT_SH, {
      hookEventName: 'PostToolUse',
      cwd: dir,
      error: 'write failed',
      toolCall: { id: 't2', name: 'write_file', args: { Path: path.join(dir, 'bad.ts') } },
    }), {});
    assert.ok(!fs.existsSync(logFile), 'biome must not run on .md or failed edits');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// 2. agy-verify-on-stop.{sh,js}
// ---------------------------------------------------------------------------

function makeVerifyProject(exitCode) {
  const dir = mkTmp('agy-vos-');
  fs.mkdirSync(path.join(dir, '.claude'), { recursive: true });
  const canary = path.join(dir, 'RAN');
  fs.writeFileSync(
    path.join(dir, '.claude', 'verify.sh'),
    `#!/usr/bin/env bash\ntouch ${JSON.stringify(canary)}\necho "check exited ${exitCode}"\nexit ${exitCode}\n`,
  );
  return { dir, canary };
}

test('agy-verify-on-stop drains adapter input without starting Node; only exact 1 skips', () => {
  const { dir, canary } = makeVerifyProject(1);
  try {
    const launches = path.join(dir, 'launches');
    fs.writeFileSync(path.join(dir, 'node'),
      '#!/bin/sh\nprintf x >> "$LAUNCHES"\nexec "$REAL_NODE" "$@"\n', { mode: 0o755 });
    const env = {
      PATH: `${dir}:${process.env.PATH}`, LAUNCHES: launches, REAL_NODE: process.execPath,
      CLAUDE_VERIFY_ON_STOP: '1', HOV_AGY_ADAPTER: '1',
    };
    const payload = { cwd: dir, terminationReason: 'NO_TOOL_CALL', fullyIdle: true };
    const input = JSON.stringify({ ...payload, padding: 'x'.repeat(512 * 1024) });
    // The adapter can supply a minimal PATH containing Node but no utilities.
    for (const PATH of [env.PATH, dir]) {
      const result = spawnSync('/bin/sh', [VERIFY_STOP_SH], {
        input, env: { ...process.env, ...env, PATH }, encoding: 'utf8', timeout: 15000,
      });
      assert.ifError(result.error);
      assert.strictEqual(result.status, 0);
      assert.strictEqual(result.stderr, '');
      assert.strictEqual(result.stdout, '{}\n');
    }
    assert.ok(!fs.existsSync(canary));
    assert.ok(!fs.existsSync(launches), 'adapter Stop must not start Node');

    const direct = runSh(VERIFY_STOP_SH, payload, { env: { ...env, HOV_AGY_ADAPTER: '0' } });
    assert.strictEqual(direct.decision, 'continue');
    assert.ok(fs.existsSync(canary));
    assert.strictEqual(fs.readFileSync(launches, 'utf8'), 'x');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('agy-verify-on-stop translates block -> continue on NO_TOOL_CALL failure', () => {
  const { dir, canary } = makeVerifyProject(1);
  try {
    const out = runSh(VERIFY_STOP_SH, {
      hookEventName: 'Stop',
      cwd: dir,
      conversationId: 'conv-abc12345',
      terminationReason: 'NO_TOOL_CALL',
      fullyIdle: true,
      continuationActive: false,
    }, { env: { CLAUDE_VERIFY_ON_STOP: '1', HOV_AGY_ADAPTER: '' } });
    assert.strictEqual(out.decision, 'continue');
    assert.match(out.reason, /Verification gate FAILED/);
    assert.ok(fs.existsSync(canary));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('agy-verify-on-stop allows stop on passing verify and respects all short-circuit gates', () => {
  const passing = makeVerifyProject(0);
  const failing = makeVerifyProject(1);
  try {
    const env = { CLAUDE_VERIFY_ON_STOP: '1', HOV_AGY_ADAPTER: '' };
    assert.deepStrictEqual(runSh(VERIFY_STOP_SH, {
      cwd: passing.dir, terminationReason: 'NO_TOOL_CALL', fullyIdle: true, continuationActive: false,
    }, { env }), {});
    assert.ok(fs.existsSync(passing.canary), 'passing verify should have run');

    // All gate-skip conditions against failing project must NOT run verify.sh.
    const skipCases = [
      { label: 'continuationActive', payload: { cwd: failing.dir, terminationReason: 'NO_TOOL_CALL', fullyIdle: true, continuationActive: true }, env },
      { label: 'USER_CANCELED', payload: { cwd: failing.dir, terminationReason: 'USER_CANCELED', fullyIdle: true, continuationActive: false }, env },
      { label: 'ERROR', payload: { cwd: failing.dir, terminationReason: 'ERROR', fullyIdle: true, continuationActive: false }, env },
      { label: 'MAX_INVOCATIONS', payload: { cwd: failing.dir, terminationReason: 'MAX_INVOCATIONS', fullyIdle: true, continuationActive: false }, env },
      { label: 'fullyIdle=false', payload: { cwd: failing.dir, terminationReason: 'NO_TOOL_CALL', fullyIdle: false, continuationActive: false }, env },
      { label: 'adapter run', payload: { cwd: failing.dir, terminationReason: 'NO_TOOL_CALL', fullyIdle: true, continuationActive: false }, env: { ...env, HOV_AGY_ADAPTER: '1' } },
      { label: 'missing cwd', payload: { terminationReason: 'NO_TOOL_CALL', fullyIdle: true, continuationActive: false }, env },
    ];
    for (const c of skipCases) {
      assert.deepStrictEqual(runSh(VERIFY_STOP_SH, c.payload, { env: c.env }), {}, c.label);
    }
    assert.ok(!fs.existsSync(failing.canary), 'failing verify must not execute on any skipped gate');
  } finally {
    fs.rmSync(passing.dir, { recursive: true, force: true });
    fs.rmSync(failing.dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// 3. agy-papercut-log.{sh,js}
// ---------------------------------------------------------------------------

test('agy-papercut-log captures non-denial tool errors with unified tool names and redaction', () => {
  const dir = mkTmp('agy-pc-');
  const store = path.join(dir, 'store');
  const ws = '/srv/demo-app';
  try {
    // Real read_file failure -> recorded as Read with unified no_such_file signature.
    assert.deepStrictEqual(runSh(PAPERCUT_SH, {
      hookEventName: 'PostToolUse',
      cwd: ws,
      conversationId: '11111111-2222-3333-4444-555566667777',
      toolCall: { id: 't1', name: 'read_file', args: { Path: '/srv/demo-app/missing.ts', StartLine: 1, EndLine: 50 } },
      error: 'ENOENT: no such file or directory, open \'/srv/demo-app/missing.ts\'',
    }, { env: { PAPERCUT_STORE: store } }), {});

    // PreToolUse denial -> ignored (guards self-log).
    assert.deepStrictEqual(runSh(PAPERCUT_SH, {
      hookEventName: 'PostToolUse',
      cwd: ws,
      conversationId: '11111111-2222-3333-4444-555566667777',
      toolCall: { id: 't2', name: 'run_command', args: { CommandLine: 'git reset --hard' } },
      error: 'tool call denied by pre-tool hook: BLOCKED by dcg',
    }, { env: { PAPERCUT_STORE: store } }), {});

    // User rejection -> ignored.
    assert.deepStrictEqual(runSh(PAPERCUT_SH, {
      hookEventName: 'PostToolUse',
      cwd: ws,
      conversationId: '11111111-2222-3333-4444-555566667777',
      toolCall: { id: 't3', name: 'write_file', args: { Path: '/srv/demo-app/a.ts' } },
      error: 'Operation rejected by user',
    }, { env: { PAPERCUT_STORE: store } }), {});

    // Success payload (no "error" key) -> shell fast-path skips node entirely.
    assert.deepStrictEqual(runSh(PAPERCUT_SH, {
      hookEventName: 'PostToolUse',
      cwd: ws,
      conversationId: '11111111-2222-3333-4444-555566667777',
      toolCall: { id: 't4', name: 'read_file', args: { Path: '/srv/demo-app/ok.ts' } },
    }, { env: { PAPERCUT_STORE: store, PATH: '/usr/bin:/bin', HOV_AGY_NODE_CANDIDATES: '/nonexistent' } }), {});

    // Error with secret -> redacted before writing.
    assert.deepStrictEqual(runSh(PAPERCUT_SH, {
      hookEventName: 'PostToolUse',
      cwd: ws,
      conversationId: '11111111-2222-3333-4444-555566667777',
      toolCall: { id: 't5', name: 'search_web', args: { query: 'test' } },
      error: 'HTTP 401 Bearer sk-secret1234567890abcdef', // gitleaks:allow
    }, { env: { PAPERCUT_STORE: store } }), {});

    const slugFile = path.join(store, '-srv-demo-app.jsonl');
    assert.ok(fs.existsSync(slugFile), 'papercut store file should exist');
    const recs = fs.readFileSync(slugFile, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.strictEqual(recs.length, 2, `expected 2 records (read_file + search_web), got ${JSON.stringify(recs)}`);
    assert.strictEqual(recs[0].tool, 'Read');
    assert.strictEqual(recs[0].sig, 'no_such_file:missing.ts');
    assert.strictEqual(recs[0].session, '66667777');
    assert.deepStrictEqual(recs[0].page, { offset: 1, limit: 50 });
    assert.strictEqual(recs[1].tool, 'search_web');
    assert.ok(!recs[1].err.includes('secret1234567890abcdef'), 'secret must be redacted');
    assert.ok(recs[1].err.includes('<redacted>'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// 4. Missing-node fallback across all 3 launchers
// ---------------------------------------------------------------------------

test('all three agy hook launchers fail open to {} when node is unavailable', () => {
  const emptyBin = mkTmp('agy-nonode-');
  try {
    const env = { PATH: emptyBin, HOV_AGY_NODE_CANDIDATES: '/nonexistent/node' };
    assert.deepStrictEqual(runSh(AUTO_FORMAT_SH, { toolCall: { name: 'edit_file', args: { Path: '/a.ts' } } }, { env }), {});
    assert.deepStrictEqual(runSh(VERIFY_STOP_SH, { cwd: '/tmp', terminationReason: 'NO_TOOL_CALL' }, { env }), {});
    assert.deepStrictEqual(runSh(PAPERCUT_SH, { toolCall: { name: 'read_file' }, error: 'boom' }, { env }), {});
  } finally {
    fs.rmSync(emptyBin, { recursive: true, force: true });
  }
});
