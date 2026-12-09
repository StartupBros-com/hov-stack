'use strict';
// Black-box + unit tests for statusline-stack/agy-title.{sh,mjs}: formats
// Antigravity CLI title JSON payloads into the structured plain-text title
// consumed by windows/wezterm.lua (`parse_agy_title`) and exits 0 silently on
// malformed input or missing node.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const AGY_TITLE_SH = path.resolve(__dirname, '../../statusline-stack/agy-title.sh');

function runTitle(payload, extraEnv = {}) {
  const input = typeof payload === 'string' ? payload : JSON.stringify(payload);
  const res = spawnSync('/bin/sh', [AGY_TITLE_SH], {
    input,
    encoding: 'utf8',
    timeout: 5000,
    env: { ...process.env, ...extraEnv },
  });
  assert.strictEqual(res.status, 0, res.stderr);
  return res.stdout.trim();
}

test('formats full agy payload with repo, normalized state, deduplicated model, and topic', () => {
  const out = runTitle({
    cwd: '/tmp/work/hov-stack',
    workspace: { current_dir: '/tmp/work/hov-stack', project_dir: '/tmp/work/hov-stack' },
    agent_state: 'tool_use',
    model: {
      id: 'Gemini 4 Neon (XHigh)',
      display_name: 'Gemini 4 Neon (XHigh)',
      effort: 'xhigh',
    },
    conversation_title: 'Wire WezTerm · agy\nintegration',
    cycle_mode: 'plan',
  });

  assert.strictEqual(out, '✦ agy · hov-stack · working · Gemini 4 Neon · [plan] Wire WezTerm - agy integration');
});

test('maps waiting, error, running subagent, and idle states accurately', () => {
  assert.strictEqual(
    runTitle({ cwd: '/work/app', agent_state: 'working', tool_confirmation_pending: true }),
    '✦ agy · app · waiting',
  );
  assert.strictEqual(
    runTitle({ cwd: '/work/app', agent_state: 'reviewing' }),
    '✦ agy · app · waiting',
  );
  assert.strictEqual(
    runTitle({ cwd: '/work/app', agent_state: 'authenticating' }),
    '✦ agy · app · waiting',
  );
  assert.strictEqual(
    runTitle({ cwd: '/work/app', agent_state: 'error', tool_confirmation_pending: true }),
    '✦ agy · app · error',
  );
  assert.strictEqual(
    runTitle({
      cwd: '/work/app',
      agent_state: 'idle',
      subagents: [{ name: 'research', role: 'Codebase Researcher', status: 'running' }],
    }),
    '✦ agy · app · working',
  );
  assert.strictEqual(
    runTitle({
      cwd: '/work/app',
      agent_state: 'idle',
      subagents: [{ name: 'research', role: 'Codebase Researcher', status: 'completed' }],
    }),
    '✦ agy · app · idle',
  );
});

test('handles home directory, missing model with topic placeholder, and long conversation title truncation', () => {
  const home = '/tmp/fake-home';
  assert.strictEqual(
    runTitle({ cwd: home, agent_state: 'idle', cycle_mode: 'accept-edits' }, { HOME: home }),
    '✦ agy · ~ · idle · - · edits',
  );

  const longTitle = 'A'.repeat(60);
  const out = runTitle({
    cwd: '/work/repo',
    agent_state: 'working',
    model: { display_name: 'Gemini 4 Argon' },
    conversation_title: longTitle,
  });
  const parts = out.split(' · ');
  assert.strictEqual(parts.length, 5);
  assert.strictEqual(parts[3], 'Gemini 4 Argon');
  assert.ok([...parts[4]].length <= 36, `topic exceeded 36 chars: ${parts[4]}`);
  assert.ok(parts[4].endsWith('…'));
});

test('exits 0 silently on malformed stdin, empty stdin, or missing node', () => {
  const emptyBin = fs.mkdtempSync(path.join(os.tmpdir(), 'agy-title-nonode-'));
  try {
    assert.strictEqual(runTitle(''), '');
    assert.strictEqual(runTitle('{bad-json'), '');
    assert.strictEqual(runTitle('[]'), '');

    const res = spawnSync('/bin/sh', [AGY_TITLE_SH], {
      input: '{"cwd":"/tmp/app","agent_state":"working"}',
      encoding: 'utf8',
      timeout: 5000,
      env: { HOME: emptyBin, PATH: emptyBin, HOV_AGY_NODE_CANDIDATES: '/nonexistent/node' },
    });
    assert.strictEqual(res.status, 0);
    assert.strictEqual(res.stdout, '');
  } finally {
    fs.rmSync(emptyBin, { recursive: true, force: true });
  }
});
