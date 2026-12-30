'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { runHook, mkTmp, rmTmp } = require('./lib/harness');
const { run } = require('../SessionStart/compact-recall.js');

const HOOK = 'SessionStart/compact-recall.js';
const payload = (source) => JSON.stringify({ hook_event_name: 'SessionStart', source, session_id: 'x' });
const note = (out) => JSON.parse(out).hookSpecificOutput;

test('compact-recall: speaks only after a compaction', async () => {
  const r = await runHook(HOOK, payload('compact'));
  assert.equal(r.code, 0);
  assert.equal(note(r.stdout).hookEventName, 'SessionStart');
  assert.match(note(r.stdout).additionalContext, /recall(\.py)? WORDS/);
  for (const source of ['startup', 'resume', 'clear']) {
    const quiet = await runHook(HOOK, payload(source));
    assert.deepEqual([quiet.code, quiet.stdout], [0, ''], source);
  }
});

test('compact-recall: names the command that this host can run', () => {
  const dir = mkTmp('recall-path-');
  try {
    fs.writeFileSync(path.join(dir, 'recall'), '#!/bin/sh\n', { mode: 0o755 });
    assert.match(note(run(payload('compact'), { PATH: dir })).additionalContext, /run `recall WORDS` first/);
    const unlinked = note(run(payload('compact'), { PATH: '/nonexistent' })).additionalContext;
    const cmd = /run `(\S+) WORDS` first/.exec(unlinked)[1];
    fs.accessSync(cmd, fs.constants.X_OK);
    assert.ok(!/`recall /.test(unlinked), 'every mention names the runnable copy');
  } finally {
    rmTmp(dir);
  }
});

test('compact-recall: malformed input prints nothing', async () => {
  const r = await runHook(HOOK, 'not-json{{{');
  assert.deepEqual([r.code, r.stdout], [0, '']);
});

test('compact-recall: registered for compactions only', () => {
  const settings = JSON.parse(fs.readFileSync(path.resolve(__dirname, '..', '..', 'settings.json'), 'utf8'));
  const mine = settings.hooks.SessionStart.filter((e) => e.hooks.some((h) => h.command.includes('compact-recall.js')));
  assert.deepEqual(mine.map((e) => e.matcher), ['compact']);
});
