'use strict';
// Black-box tests for statusline-stack/agy-statusline.{sh,mjs}: translates
// Antigravity CLI statusLine JSON payloads into local-statusline.mjs without
// probing HoV Router or invoking `agy usage`.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const AGY_SH = path.resolve(__dirname, '../../statusline-stack/agy-statusline.sh');
const ANSI = /\x1b\]8;;[^\x1b]*\x1b\\|\x1b\[[0-9;]*m/g;

function mkFixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'agy-sl-test-'));
  const bin = path.join(dir, 'bin');
  fs.mkdirSync(bin);
  const curlLog = path.join(dir, 'curl.log');
  const agyLog = path.join(dir, 'agy.log');
  fs.writeFileSync(path.join(bin, 'curl'), `#!/bin/sh\necho "$*" >> ${JSON.stringify(curlLog)}\nexit 99\n`, { mode: 0o755 });
  fs.writeFileSync(path.join(bin, 'agy'), `#!/bin/sh\necho "$*" >> ${JSON.stringify(agyLog)}\nexit 99\n`, { mode: 0o755 });
  const { COLUMNS: _c, COLORTERM: _ct, STATUSLINE_PRIVATE: _sp, ...inherited } = process.env;
  return {
    dir,
    curlLog,
    agyLog,
    env: {
      ...inherited,
      HOME: dir,
      TMPDIR: dir,
      PATH: `${bin}:${process.env.PATH}`,
      STATUSLINE_PR_CACHE_DIR: path.join(dir, 'pr-cache'),
      STATUSLINE_PR_REFRESH: '0',
    },
  };
}

function runStatusline(f, payload, extraEnv = {}) {
  const input = typeof payload === 'string' ? payload : JSON.stringify(payload);
  const res = spawnSync('/bin/sh', [AGY_SH], {
    input,
    encoding: 'utf8',
    timeout: 5000,
    env: { ...f.env, ...extraEnv },
  });
  assert.strictEqual(res.status, 0, res.stderr);
  return res.stdout.replace(ANSI, '');
}

test('renders official agy statusLine payload cleanly with zero curl or agy CLI calls', () => {
  const f = mkFixture();
  try {
    const futureReset = new Date(Date.now() + 7200 * 1000).toISOString();
    const out = runStatusline(f, {
      cwd: f.dir,
      session_id: '12345678-abcd-ef01-2345-6789abcdef01',
      conversation_id: '12345678-abcd-ef01-2345-6789abcdef01',
      transcript_path: path.join(f.dir, 'transcript.jsonl'),
      conversation_title: 'Unify agy harness',
      model: {
        id: 'Gemini 4 Argon (Medium)',
        display_name: 'Gemini 4 Argon (Medium)',
        effort: 'medium',
      },
      workspace: { current_dir: f.dir, project_dir: f.dir },
      context_window: {
        total_input_tokens: 88244,
        total_output_tokens: 61074,
        context_window_size: 1048576,
        used_percentage: 14.24,
        remaining_percentage: 85.76,
      },
      quota: {
        'gemini-5h': { remaining_fraction: 0.72, reset_time: futureReset, reset_in_seconds: 7200 },
        'gemini-weekly': { remaining_fraction: 0.90, reset_in_seconds: 500000 },
        'gemini-weekly-disabled': { remaining_fraction: 0.0, disabled: true },
      },
      terminal_width: 120,
      cost: { total_usd: 0.4213, subagent_usd: 0, estimated: false },
    });

    // Line 1: ctx bar, deduplicated model + effort (no "(Medium) medium"), cost
    assert.match(out, /ctx .*14% 88k\/1M/);
    assert.match(out, /Gemini 4 Argon medium/);
    assert.doesNotMatch(out, /\(Medium\) medium/);
    assert.match(out, /\$0\.42/);
    // Line 2: conversation title
    assert.match(out, /Unify agy harness/);
    // Line 3: 5h (28% used) and 7d (10% used, ignoring disabled 100% bucket), plus session id
    assert.match(out, /5h .*28%/);
    assert.match(out, /7d .*10%/);
    assert.match(out, /12345678/);
    // Zero network / agy CLI subprocesses
    assert.ok(!fs.existsSync(f.curlLog), 'must not invoke curl to probe HoV Router');
    assert.ok(!fs.existsSync(f.agyLog), 'must not invoke agy usage');
  } finally {
    fs.rmSync(f.dir, { recursive: true, force: true });
  }
});

test('selects binding (highest-used) bucket when multiple buckets share a cadence and respects terminal_width', () => {
  const f = mkFixture();
  try {
    const out = runStatusline(f, {
      cwd: f.dir,
      conversation_id: 'abcdef12-0000-0000-0000-000000000000',
      model: { id: 'gemini-4', display_name: 'Gemini 4 Neon', effort: 'xhigh' },
      context_window: { total_input_tokens: 12000, context_window_size: 1000000, used_percentage: 1.2 },
      quota: {
        'flash-5h': { remaining_fraction: 0.95, reset_in_seconds: 3600 },
        'pro-5h': { remaining_fraction: 0.25, reset_in_seconds: 3600 },
      },
      terminal_width: 60,
    });
    assert.match(out, /5h .*75%/, 'should surface binding 75% used bucket over 5% bucket');
    for (const line of out.split('\n')) {
      assert.ok(line.length <= 60, `line exceeded terminal_width 60: ${line.length} (${line})`);
    }
  } finally {
    fs.rmSync(f.dir, { recursive: true, force: true });
  }
});

test('exits 0 silently on malformed stdin, empty stdin, or missing node', () => {
  const f = mkFixture();
  const emptyBin = fs.mkdtempSync(path.join(os.tmpdir(), 'agy-sl-nonode-'));
  try {
    assert.strictEqual(runStatusline(f, ''), '');
    assert.strictEqual(runStatusline(f, '{not-json'), '');
    assert.strictEqual(runStatusline(f, '[]'), '');
    const res = spawnSync('/bin/sh', [AGY_SH], {
      input: '{"cwd":"/tmp"}',
      encoding: 'utf8',
      timeout: 5000,
      env: { HOME: f.dir, PATH: emptyBin, HOV_AGY_NODE_CANDIDATES: '/nonexistent/node' },
    });
    assert.strictEqual(res.status, 0);
    assert.strictEqual(res.stdout, '');
  } finally {
    fs.rmSync(f.dir, { recursive: true, force: true });
    fs.rmSync(emptyBin, { recursive: true, force: true });
  }
});
