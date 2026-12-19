'use strict';
/**
 * PostToolUse/outside-read-deliver.js: deterministic once-only delivery of
 * finished outside-read notes. All tests execute through runHook() so
 * scripts/run-native-hook-suites.mjs exercises every branch against the
 * compiled ScriptC hov-hooks binary as well as Node.
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { runHook, mkTmp, rmTmp } = require('./lib/harness');
const deliver = require('../PostToolUse/outside-read-deliver');
const outsideRead = require('../lib/outside-read');

const HOOK = 'PostToolUse/outside-read-deliver.js';
const SID = 'bbbbbbbb-1111-2222-3333-444444444444';

function seedPending(tmp, opts = {}) {
  const root = path.join(tmp, 'state');
  const sid = opts.session || SID;
  const dir = path.join(root, sid);
  fs.mkdirSync(dir, { recursive: true });
  const noteName = opts.noteName || '20261218T220000Z.md';
  const notePath = opts.notePath || path.join(dir, noteName);
  const at = opts.at !== undefined ? opts.at : new Date().toISOString();
  const body = opts.body !== undefined
    ? opts.body
    : outsideRead.readNote('I asked for tests.\n\nYou skipped them.\n\nRun pytest?', typeof at === 'string' && at ? at : new Date().toISOString());
  if (!opts.skipNoteWrite) {
    fs.mkdirSync(path.dirname(notePath), { recursive: true });
    fs.writeFileSync(notePath, body, { mode: 0o600 });
  }
  const pendingPath = path.join(dir, outsideRead.PENDING_FILE);
  if (!opts.skipPendingWrite) {
    const marker = { note: opts.pendingNote || notePath, session: sid, state: 'gap', raised: 2 };
    if (at !== null) marker.at = at;
    fs.writeFileSync(pendingPath, JSON.stringify(marker), { mode: 0o600 });
  }
  return { root, dir, notePath, pendingPath, env: { CLAUDE_OUTSIDE_READ_DIR: root } };
}

test('quiet no-op when no pending note exists', async () => {
  const tmp = mkTmp();
  try {
    const env = { CLAUDE_OUTSIDE_READ_DIR: path.join(tmp, 'state') };
    const res = await runHook(HOOK, { session_id: SID, tool_name: 'Bash', tool_input: { command: 'ls' } }, { env });
    assert.strictEqual(res.code, 0);
    assert.strictEqual(res.stdout, '');
  } finally {
    rmTmp(tmp);
  }
});

test('delivers unread outside-read note once via PostToolUse additionalContext and clears pending', async () => {
  const tmp = mkTmp();
  try {
    const fx = seedPending(tmp);
    const payload = { session_id: SID, tool_name: 'Bash', tool_input: { command: 'ls' } };
    const first = await runHook(HOOK, payload, { env: fx.env });
    assert.strictEqual(first.code, 0);
    const parsed = JSON.parse(first.stdout);
    assert.strictEqual(parsed.hookSpecificOutput.hookEventName, 'PostToolUse');
    assert.ok(parsed.hookSpecificOutput.additionalContext.includes(fx.notePath));
    assert.ok(parsed.hookSpecificOutput.additionalContext.includes('Run pytest?'));
    assert.strictEqual(fs.existsSync(fx.pendingPath), false, 'pending.json removed after delivery');
    assert.deepStrictEqual(
      fs.readdirSync(fx.dir).filter((f) => f.endsWith('.claimed')),
      [],
      'no leftover .claimed file'
    );

    const second = await runHook(HOOK, payload, { env: fx.env });
    assert.strictEqual(second.code, 0);
    assert.strictEqual(second.stdout, '', 'second call is silent');
  } finally {
    rmTmp(tmp);
  }
});

test('concurrent parallel PostToolUse calls deliver the pending note strictly once', async () => {
  const tmp = mkTmp();
  try {
    const fx = seedPending(tmp);
    const payload = { session_id: SID, tool_name: 'Bash', tool_input: { command: 'ls' } };
    const results = await Promise.all([
      runHook(HOOK, payload, { env: fx.env }),
      runHook(HOOK, payload, { env: fx.env }),
      runHook(HOOK, payload, { env: fx.env }),
      runHook(HOOK, payload, { env: fx.env }),
    ]);
    const delivered = results.filter((r) => r.stdout.trim() !== '');
    assert.strictEqual(delivered.length, 1, `expected exactly 1 delivery, got ${delivered.length}`);
    assert.ok(JSON.parse(delivered[0].stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));
    assert.strictEqual(fs.existsSync(fx.pendingPath), false);
    assert.deepStrictEqual(fs.readdirSync(fx.dir).filter((f) => f.endsWith('.claimed')), []);
  } finally {
    rmTmp(tmp);
  }
});

test('skips subagents (agent_id or /subagents/ transcript) and leaves pending for the lead session', async () => {
  const tmp = mkTmp();
  try {
    const fx = seedPending(tmp);
    const sub1 = await runHook(
      HOOK,
      { session_id: SID, agent_id: 'agent-a1', tool_name: 'Bash', tool_input: { command: 'ls' } },
      { env: fx.env }
    );
    assert.strictEqual(sub1.code, 0);
    assert.strictEqual(sub1.stdout, '');
    assert.strictEqual(fs.existsSync(fx.pendingPath), true, 'agent_id preserves lead pending');

    const sub2 = await runHook(
      HOOK,
      { session_id: SID, transcript_path: '/tmp/proj/subagents/agent-1.jsonl', tool_name: 'Bash', tool_input: { command: 'ls' } },
      { env: fx.env }
    );
    assert.strictEqual(sub2.code, 0);
    assert.strictEqual(sub2.stdout, '');
    assert.strictEqual(fs.existsSync(fx.pendingPath), true, '/subagents/ transcript preserves lead pending');

    const lead = await runHook(
      HOOK,
      { session_id: SID, tool_name: 'Bash', tool_input: { command: 'ls' } },
      { env: fx.env }
    );
    assert.strictEqual(lead.code, 0);
    assert.ok(JSON.parse(lead.stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));
  } finally {
    rmTmp(tmp);
  }
});

test('skips and clears pending when this PostToolUse is already Read of that note', async () => {
  const tmp = mkTmp();
  try {
    const fx = seedPending(tmp);
    const res = await runHook(
      HOOK,
      { session_id: SID, tool_name: 'Read', tool_input: { file_path: fx.notePath } },
      { env: fx.env }
    );
    assert.strictEqual(res.code, 0);
    assert.strictEqual(res.stdout, '');
    assert.strictEqual(fs.existsSync(fx.pendingPath), false, 'pending cleared after Read');
  } finally {
    rmTmp(tmp);
  }
});

test('drops stale (>2h), missing-at, and malformed-at pending markers fail-closed', async () => {
  const tmp = mkTmp();
  try {
    const oldAt = new Date(Date.now() - deliver.MAX_PENDING_AGE_MS - 60_000).toISOString();
    const cases = [
      { session: 's-old', at: oldAt },
      { session: 's-missing-at', at: null },
      { session: 's-bad-at', at: 'not-a-timestamp' },
      { session: 's-num-at', at: 0 },
    ];
    for (const c of cases) {
      const fx = seedPending(tmp, c);
      const res = await runHook(HOOK, { session_id: c.session, tool_name: 'Bash', tool_input: { command: 'ls' } }, { env: fx.env });
      assert.strictEqual(res.code, 0);
      assert.strictEqual(res.stdout, '', `expected fail-closed drop for ${c.session}`);
      assert.strictEqual(fs.existsSync(fx.pendingPath), false, `marker cleaned for ${c.session}`);
    }
  } finally {
    rmTmp(tmp);
  }
});

test('rejects path traversal, non-note filenames, symlinks (note and pending.json), size bounds, and non-note bodies', async () => {
  const tmp = mkTmp();
  try {
    const stateRoot = path.join(tmp, 'state');
    const env = { CLAUDE_OUTSIDE_READ_DIR: stateRoot };
    const outsideFile = path.join(tmp, 'secret.txt');
    fs.writeFileSync(outsideFile, `${outsideRead.NOTE_HEAD}2026-12-18 22:00 UTC\n\nsecret\n`);

    // 1. Path traversal outside session dir
    seedPending(tmp, { session: 's-trav', pendingNote: outsideFile, skipNoteWrite: true });
    const r1 = await runHook(HOOK, { session_id: 's-trav', tool_name: 'Bash' }, { env });
    assert.strictEqual(r1.stdout, '');

    // 2. Non-note filename inside session dir (even with valid NOTE_HEAD)
    seedPending(tmp, { session: 's-evilname', noteName: 'evil.md' });
    const r2 = await runHook(HOOK, { session_id: 's-evilname', tool_name: 'Bash' }, { env });
    assert.strictEqual(r2.stdout, '');

    // 3. Symlinked note inside session dir pointing outside
    const dirSymNote = path.join(stateRoot, 's-sym-note');
    fs.mkdirSync(dirSymNote, { recursive: true });
    const symNote = path.join(dirSymNote, '20261218T220000Z.md');
    fs.symlinkSync(outsideFile, symNote);
    fs.writeFileSync(path.join(dirSymNote, outsideRead.PENDING_FILE), JSON.stringify({ note: symNote, at: new Date().toISOString() }));
    const r3 = await runHook(HOOK, { session_id: 's-sym-note', tool_name: 'Bash' }, { env });
    assert.strictEqual(r3.stdout, '');

    // 4. Symlinked pending.json pointing to real JSON outside
    const fx4 = seedPending(tmp, { session: 's-sym-pending', skipPendingWrite: true });
    const extPending = path.join(tmp, 'external-pending.json');
    fs.writeFileSync(extPending, JSON.stringify({ note: fx4.notePath, at: new Date().toISOString() }));
    fs.symlinkSync(extPending, fx4.pendingPath);
    const r4 = await runHook(HOOK, { session_id: 's-sym-pending', tool_name: 'Bash' }, { env });
    assert.strictEqual(r4.stdout, '');

    // 5. Oversized (>MAX_NOTE_BYTES) and empty notes rejected
    seedPending(tmp, { session: 's-big', body: `${outsideRead.NOTE_HEAD}2026-12-18 22:00 UTC\n\n${'x'.repeat(deliver.MAX_NOTE_BYTES + 100)}` });
    const r5 = await runHook(HOOK, { session_id: 's-big', tool_name: 'Bash' }, { env });
    assert.strictEqual(r5.stdout, '');

    seedPending(tmp, { session: 's-empty', body: '' });
    const r6 = await runHook(HOOK, { session_id: 's-empty', tool_name: 'Bash' }, { env });
    assert.strictEqual(r6.stdout, '');

    // 6. Body missing NOTE_HEAD (e.g. noReadNote failure file)
    seedPending(tmp, { session: 's-noread', body: 'Outside read of this session: none this time.\n' });
    const r7 = await runHook(HOOK, { session_id: 's-noread', tool_name: 'Bash' }, { env });
    assert.strictEqual(r7.stdout, '');
  } finally {
    rmTmp(tmp);
  }
});

test('ignores outside-read child env and malformed stdin silently', async () => {
  const tmp = mkTmp();
  try {
    const fx = seedPending(tmp);
    const rChild = await runHook(
      HOOK,
      { session_id: SID, tool_name: 'Bash' },
      { env: { ...fx.env, [outsideRead.CHILD_MARKER]: '1' } }
    );
    assert.strictEqual(rChild.code, 0);
    assert.strictEqual(rChild.stdout, '');
    assert.strictEqual(fs.existsSync(fx.pendingPath), true);

    const rBad = await runHook(HOOK, 'not-json{{{', { env: fx.env });
    assert.strictEqual(rBad.code, 0);
    assert.strictEqual(rBad.stdout, '');
    assert.strictEqual(rBad.stderr, '');
  } finally {
    rmTmp(tmp);
  }
});

test('rejects symlinked session dir, directory-at-pending.json (without leaking .claimed), future pending.at, corrupt pending, and missing note', async () => {
  const tmp = mkTmp();
  try {
    const stateRoot = path.join(tmp, 'state');
    fs.mkdirSync(stateRoot, { recursive: true });
    const env = { CLAUDE_OUTSIDE_READ_DIR: stateRoot };

    // 1. Symlinked session dir pointing outside stateRoot
    const extDir = path.join(tmp, 'external-session');
    fs.mkdirSync(extDir, { recursive: true });
    const extNote = path.join(extDir, '20261218T220000Z.md');
    fs.writeFileSync(extNote, outsideRead.readNote('I asked for x.\n\nOutside.', '2026-12-18T22:00:00Z'));
    const symSessDir = path.join(stateRoot, 's-sym-dir');
    fs.symlinkSync(extDir, symSessDir);
    fs.writeFileSync(path.join(extDir, outsideRead.PENDING_FILE), JSON.stringify({ note: path.join(symSessDir, '20261218T220000Z.md'), at: new Date().toISOString() }));
    const rSymDir = await runHook(HOOK, { session_id: 's-sym-dir', tool_name: 'Bash' }, { env });
    assert.strictEqual(rSymDir.code, 0);
    assert.strictEqual(rSymDir.stdout, '');
    assert.strictEqual(rSymDir.stderr, '');
    assert.strictEqual(fs.existsSync(path.join(extDir, outsideRead.PENDING_FILE)), true, 'symlinked session dir untouched');

    // 2. Directory at pending.json must not be renamed to orphaned .claimed dir
    const dirAtPending = path.join(stateRoot, 's-dir-pending');
    fs.mkdirSync(path.join(dirAtPending, outsideRead.PENDING_FILE), { recursive: true });
    const rDirPending = await runHook(HOOK, { session_id: 's-dir-pending', tool_name: 'Bash' }, { env });
    assert.strictEqual(rDirPending.code, 0);
    assert.strictEqual(rDirPending.stdout, '');
    assert.strictEqual(rDirPending.stderr, '');
    assert.deepStrictEqual(fs.readdirSync(dirAtPending).filter((f) => f.endsWith('.claimed')), []);

    // 3. Far-future pending.at (>5m ahead) rejected fail-closed
    const futureAt = new Date(Date.now() + deliver.MAX_FUTURE_SKEW_MS + 60_000).toISOString();
    const fxFuture = seedPending(tmp, { session: 's-future', at: futureAt });
    const rFuture = await runHook(HOOK, { session_id: 's-future', tool_name: 'Bash' }, { env: fxFuture.env });
    assert.strictEqual(rFuture.stdout, '');
    assert.strictEqual(rFuture.stderr, '');
    assert.strictEqual(fs.existsSync(fxFuture.pendingPath), false);

    // 4. Corrupt JSON pending.json and missing note file fail closed cleanly
    const fxCorrupt = seedPending(tmp, { session: 's-corrupt', skipPendingWrite: true });
    fs.writeFileSync(fxCorrupt.pendingPath, '{bad json');
    const rCorrupt = await runHook(HOOK, { session_id: 's-corrupt', tool_name: 'Bash' }, { env: fxCorrupt.env });
    assert.strictEqual(rCorrupt.stdout, '');
    assert.strictEqual(rCorrupt.stderr, '');
    assert.strictEqual(fs.existsSync(fxCorrupt.pendingPath), false);

    const fxMissing = seedPending(tmp, { session: 's-missing-note', skipNoteWrite: true });
    const rMissing = await runHook(HOOK, { session_id: 's-missing-note', tool_name: 'Bash' }, { env: fxMissing.env });
    assert.strictEqual(rMissing.stdout, '');
    assert.strictEqual(rMissing.stderr, '');
    assert.strictEqual(fs.existsSync(fxMissing.pendingPath), false);
  } finally {
    rmTmp(tmp);
  }
});

test('fails closed on >1 MiB truncated PostToolUse payload (preserving pending for next normal call), supports transcript fallback and partial/unrelated Read', async () => {
  const tmp = mkTmp();
  try {
    // 1. >1 MiB PostToolUse payload truncated past 1 MiB must fail closed and preserve pending.json
    // (protects against subagent payloads whose agent_id falls past the 1 MiB truncation cut).
    const fxBig = seedPending(tmp, { session: 's-big-payload' });
    const huge = 'x'.repeat(1_200_000);
    const bigPayload = JSON.stringify({
      session_id: 's-big-payload',
      transcript_path: '/tmp/proj/s-big-payload.jsonl',
      tool_name: 'Read',
      tool_input: { file_path: '/tmp/other.txt' },
      tool_response: { content: huge },
      agent_id: 'sub-after-response',
    });
    const rBig = await runHook(HOOK, bigPayload, { env: fxBig.env });
    assert.strictEqual(rBig.code, 0);
    assert.strictEqual(rBig.stdout, '');
    assert.strictEqual(rBig.stderr, '');
    assert.strictEqual(fs.existsSync(fxBig.pendingPath), true, 'pending preserved after >1 MiB truncated payload');

    // Subsequent normal lead tool call still receives the preserved note
    const rNext = await runHook(
      HOOK,
      { session_id: 's-big-payload', tool_name: 'Bash', tool_input: { command: 'ls' } },
      { env: fxBig.env }
    );
    assert.strictEqual(rNext.stderr, '');
    assert.ok(JSON.parse(rNext.stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));

    // 3. Session ID falls back to transcript_path basename when session_id is omitted
    const fxFallback = seedPending(tmp, { session: 's-transcript-fb' });
    const rFallback = await runHook(
      HOOK,
      { transcript_path: '/tmp/proj/s-transcript-fb.jsonl', tool_name: 'Bash', tool_input: { command: 'ls' } },
      { env: fxFallback.env }
    );
    assert.strictEqual(rFallback.stderr, '');
    assert.ok(JSON.parse(rFallback.stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));

    // 4. Partial Read (with limit) of the note still delivers; Read of unrelated file still delivers
    const fxPartial = seedPending(tmp, { session: 's-partial-read' });
    const rPartial = await runHook(
      HOOK,
      { session_id: 's-partial-read', tool_name: 'Read', tool_input: { file_path: fxPartial.notePath, limit: 2 } },
      { env: fxPartial.env }
    );
    assert.strictEqual(rPartial.stderr, '');
    assert.ok(JSON.parse(rPartial.stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));

    const fxOther = seedPending(tmp, { session: 's-other-read' });
    const rOther = await runHook(
      HOOK,
      { session_id: 's-other-read', tool_name: 'Read', tool_input: { file_path: path.join(tmp, 'other.md') } },
      { env: fxOther.env }
    );
    assert.strictEqual(rOther.stderr, '');
    assert.ok(JSON.parse(rOther.stdout).hookSpecificOutput.additionalContext.includes('Run pytest?'));
  } finally {
    rmTmp(tmp);
  }
});
