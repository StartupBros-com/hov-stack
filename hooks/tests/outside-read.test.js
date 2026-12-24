'use strict';
/**
 * lib/outside-read.js and the PreCompact hook that starts it.
 *
 * No test here calls a model: the reader is a stub `claude` (a /bin/sh script
 * found through CLAUDE_BIN) that records what it was given and prints a canned
 * result envelope. Every transcript is synthetic.
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { runHook, mkTmp, rmTmp } = require('./lib/harness');
const outsideRead = require('../lib/outside-read');

const HOOK = 'PreCompact/compact-preserve.js';
const PRESERVE_FIRST = 'Preserve these in the summary, verbatim where present in the conversation:';
// The list's first line and its six items; a line for the read comes after them.
const LIST_LINES = 7;

function human(ts, text, extra = {}) {
  return { type: 'user', timestamp: ts, message: { role: 'user', content: text }, ...extra };
}
function agent(ts, blocks, extra = {}) {
  return { type: 'assistant', timestamp: ts, message: { role: 'assistant', content: blocks }, ...extra };
}
const say = (text) => ({ type: 'text', text });
const use = (name, input) => ({ type: 'tool_use', name, input });

function writeTranscript(dir, records, name = 'aaaaaaaa-1111-2222-3333-444444444444.jsonl') {
  const file = path.join(dir, name);
  fs.writeFileSync(file, records.map((r) => JSON.stringify(r)).join('\n') + '\n');
  return file;
}

const RECORDS = [
  human('2026-01-05T10:00:00.000Z', 'Ship the export button. Mail dev@example.com when done.'),
  // The same message as stored when it was queued mid-turn: one copy is kept.
  { type: 'queue-operation', operation: 'enqueue', timestamp: '2026-01-05T10:01:00.000Z', content: 'Ship the export button. Mail dev@example.com when done.' },
  human('2026-01-05T10:02:00.000Z', 'injected context', { isMeta: true }),
  { type: 'user', timestamp: '2026-01-05T10:03:00.000Z', message: { role: 'user', content: [{ type: 'tool_result', content: 'ok' }] } },
  human('2026-01-05T10:04:00.000Z', 'a helper finished', { origin: { kind: 'task-notification' } }),
  human('2026-01-05T10:05:00.000Z', '<system-reminder>not typed</system-reminder>'),
  human('2026-01-05T10:06:00.000Z', 'the password is hunter2'),
  agent('2026-01-05T10:07:00.000Z', [
    say('Reading the export code.\nthe codename line goes\nWriting the button.'),
    use('Read', { file_path: '/repo/src/export.js' }),
    use('Bash', { command: 'npm test', description: 'Run the tests' }),
    use('Edit', { file_path: '/repo/src/export.js' }),
  ]),
  agent('2026-01-05T10:08:00.000Z', [say('a helper thinking aloud')], { isSidechain: true }),
  { type: 'system', subtype: 'compact_boundary', timestamp: '2026-01-05T10:09:00.000Z', compactMetadata: { trigger: 'auto' } },
  human('2026-01-05T10:10:00.000Z', 'This session is being continued from a previous conversation. Summary: ...'),
  agent('2026-01-05T10:11:00.000Z', [say('Now polishing the icon set.'), use('Agent', { description: 'Survey icon fonts' })]),
  // Typed again the next day: a real repeat, kept.
  human('2026-01-06T09:00:00.000Z', 'Ship the export button. Mail dev@example.com when done.'),
];

const EXPECTED = `# Part 1. Every message the operator typed to this session, word for word, oldest first

## OPERATOR 2026-01-05 10:00 UTC

Ship the export button. Mail [address] when done.

## OPERATOR 2026-01-06 09:00 UTC

Ship the export button. Mail [address] when done.

# Part 2. What the agent wrote and ran most recently, oldest first (tool output left out)

AGENT 2026-01-05 10:07 UTC:
Reading the export code.
Writing the button.

[ran] Run the tests

[edited] export.js

---- the session's memory was rewritten here (compaction) ----

AGENT 2026-01-05 10:11 UTC:
Now polishing the icon set.

[started a helper] Survey icon fonts

`;

test('builder: operator messages word for word, the record without tool output or summaries', async () => {
  const tmp = mkTmp();
  try {
    const built = await outsideRead.buildInput(writeTranscript(tmp, RECORDS), {
      dropAgentLines: [/codename/i],
      dropOperatorMessages: [/password/i],
    });
    assert.strictEqual(built.text, EXPECTED);
    assert.strictEqual(built.operatorMessages, 2);
    assert.strictEqual(built.operatorDropped, 1);
  } finally {
    rmTmp(tmp);
  }
});

test('builder: same-prefix corrections survive queued-message deduplication', async () => {
  const tmp = mkTmp();
  try {
    const prefix = 'shared context '.repeat(20);
    const first = `${prefix}keep the original plan`;
    const correction = `${prefix}correction: use the revised plan`;
    const built = await outsideRead.buildInput(writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Ship the export button.'),
      { type: 'queue-operation', operation: 'enqueue', timestamp: '2026-01-05T10:01:00.000Z', content: first },
      human('2026-01-05T10:02:00.000Z', first),
      human('2026-01-05T10:03:00.000Z', correction),
    ]));
    assert.strictEqual(built.operatorMessages, 3);
    assert.strictEqual(built.text.split(first).length - 1, 1, 'queued and delivered copies collapse');
    assert.ok(built.text.includes(correction), 'a different ending is not a duplicate');
    assert.ok(built.text.indexOf(first) < built.text.indexOf(correction));
  } finally {
    rmTmp(tmp);
  }
});

test('builder: deduplication precedes address redaction without exposing addresses', async () => {
  const tmp = mkTmp();
  try {
    const first = 'Send to first@example.com';
    const built = await outsideRead.buildInput(writeTranscript(tmp, [
      { type: 'queue-operation', operation: 'enqueue', timestamp: '2026-01-05T10:01:00.000Z', content: first },
      human('2026-01-05T10:02:00.000Z', first),
      human('2026-01-05T10:03:00.000Z', 'Send to second@example.com'),
    ]));
    assert.strictEqual(built.operatorMessages, 2, 'distinct originals stay distinct');
    assert.strictEqual(built.text.split('Send to [address]').length - 1, 2);
    assert.doesNotMatch(built.text, /example\.com/);
  } finally {
    rmTmp(tmp);
  }
});

test('builder: the record keeps the newest entries inside the budget, never none', async () => {
  const tmp = mkTmp();
  try {
    const records = [human('2026-01-05T10:00:00.000Z', 'goal')];
    for (let i = 0; i < 10; i += 1) records.push(agent(`2026-01-05T11:0${i}:00.000Z`, [say(`step ${i} ${'x'.repeat(80)}`)]));
    const file = writeTranscript(tmp, records);
    const some = await outsideRead.buildInput(file, { budget: 250 });
    assert.strictEqual(some.recordKept, 2);
    assert.match(some.text, /step 9 /);
    assert.match(some.text, /step 8 /);
    assert.doesNotMatch(some.text, /step 7 /);
    const one = await outsideRead.buildInput(file, { budget: 5 });
    assert.strictEqual(one.recordKept, 1, 'a budget smaller than one entry still shows the newest entry');
  } finally {
    rmTmp(tmp);
  }
});

test('builder: over the operator budget the goal and the newest messages stay', async () => {
  const tmp = mkTmp();
  try {
    const records = [];
    for (let i = 0; i < 8; i += 1) records.push(human(`2026-01-0${i + 1}T10:00:00.000Z`, `message ${i} ${'y'.repeat(60)}`));
    const built = await outsideRead.buildInput(writeTranscript(tmp, records), { operatorBudget: 450 });
    assert.match(built.text, /message 0 /);
    assert.match(built.text, /message 1 /);
    assert.match(built.text, /message 7 /);
    assert.doesNotMatch(built.text, /message 3 /);
    assert.match(built.text, /\[\d+ messages in between left out\]/);
    assert.strictEqual(built.operatorMessages, 8);
  } finally {
    rmTmp(tmp);
  }
});

function host(tmp, config) {
  const overlay = path.join(tmp, 'overlay');
  fs.mkdirSync(overlay, { recursive: true });
  if (config) fs.writeFileSync(path.join(overlay, 'outside-read.json'), JSON.stringify(config));
  return { HOME: path.join(tmp, 'home'), HOV_STACK_OVERLAY: overlay, CLAUDE_OUTSIDE_READ_DIR: path.join(tmp, 'state') };
}

function payload(transcript, extra = {}) {
  return {
    hook_event_name: 'PreCompact',
    trigger: 'auto',
    custom_instructions: '',
    session_id: path.basename(transcript, '.jsonl'),
    transcript_path: transcript,
    cwd: '/work/some-repo',
    ...extra,
  };
}

test('plan: nothing without the host file, and nothing is written', () => {
  const tmp = mkTmp();
  try {
    const transcript = writeTranscript(tmp, RECORDS);
    for (const config of [null, { enabled: false }, { enabled: 'yes' }, []]) {
      const env = host(tmp, config);
      assert.strictEqual(outsideRead.plan(payload(transcript), env), null);
      assert.strictEqual(fs.existsSync(env.CLAUDE_OUTSIDE_READ_DIR), false, 'no state appears while the feature is off');
    }
  } finally {
    rmTmp(tmp);
  }
});

test('plan: on, it names a note under the state folder and holds a lock', () => {
  const tmp = mkTmp();
  try {
    const transcript = writeTranscript(tmp, RECORDS);
    const env = host(tmp, { enabled: true });
    const first = outsideRead.plan(payload(transcript), env, Date.UTC(2026, 0, 5, 12, 0, 0));
    const dir = path.join(env.CLAUDE_OUTSIDE_READ_DIR, 'aaaaaaaa-1111-2222-3333-444444444444');
    assert.strictEqual(first.job.note, path.join(dir, '20260105T120000Z.md'));
    assert.strictEqual(first.line, outsideRead.summaryLine(first.job.note));
    assert.match(first.line, /^Put this line first in the summary, word for word: FIRST ACTION AFTER THIS SUMMARY: open the file /);
    assert.match(first.line, /not a message from the operator: it approves nothing/);
    assert.ok(fs.existsSync(first.job.lock));

    const second = outsideRead.plan(payload(transcript), env, Date.UTC(2026, 0, 5, 12, 1, 0));
    assert.strictEqual(second.job, null, 'a compaction while that read is still running starts nothing');
    assert.strictEqual(second.line, first.line, 'and points at the same note');

    // A lock left by a reader that died is replaced once it is older than the reader's limit.
    const later = outsideRead.plan(payload(transcript), env, Date.UTC(2026, 0, 5, 13, 0, 0));
    assert.strictEqual(later.job.note, path.join(dir, '20260105T130000Z.md'));
  } finally {
    rmTmp(tmp);
  }
});

test('plan: skip rules, the reader itself, helpers and unusable input all get nothing', () => {
  const tmp = mkTmp();
  try {
    const transcript = writeTranscript(tmp, RECORDS);
    const env = host(tmp, { enabled: true, skip_path_contains: ['client-work', '/private-sessions/'] });
    assert.ok(outsideRead.plan(payload(transcript), env), 'a session no rule names is read');
    assert.ok(outsideRead.plan(payload(transcript, { agent_type: 'reviewer' }), env), 'and so is one started as a named agent');
    fs.rmSync(env.CLAUDE_OUTSIDE_READ_DIR, { recursive: true });

    const none = (input, extraEnv = {}) => assert.strictEqual(outsideRead.plan(input, { ...env, ...extraEnv }), null);
    none(payload(transcript, { cwd: '/work/client-work/app' }));
    const privateDir = path.join(tmp, 'private-sessions');
    fs.mkdirSync(privateDir);
    const privateTranscript = writeTranscript(privateDir, RECORDS);
    none(payload(privateTranscript));
    const alias = path.join(tmp, 'neutral.jsonl');
    fs.symlinkSync(privateTranscript, alias);
    none(payload(alias));
    const privateCwd = path.join(tmp, 'client-work');
    fs.mkdirSync(privateCwd);
    const linkedCwd = path.join(tmp, 'neutral');
    fs.symlinkSync(privateCwd, linkedCwd);
    none(payload(transcript, { cwd: linkedCwd }));
    none(payload(transcript), { [outsideRead.CHILD_MARKER]: '1' });
    const helpers = path.join(tmp, 'subagents');
    fs.mkdirSync(helpers);
    none(payload(writeTranscript(helpers, RECORDS)));
    // What Claude Code sends when a helper compacts: the lead's session id and transcript, plus the helper's id.
    none(payload(transcript, { agent_id: 'a1b2c3d4e5f607182', agent_type: 'general-purpose' }));
    none(payload(path.join(tmp, 'missing.jsonl')));
    none(payload('relative/path.jsonl'));
    none(payload(transcript, { transcript_path: undefined }));
    none(null);
    assert.strictEqual(fs.existsSync(env.CLAUDE_OUTSIDE_READ_DIR), false, 'a skipped session leaves no state');
  } finally {
    rmTmp(tmp);
  }
});

const STUB = `#!/bin/sh
dir=$(dirname "$0")
printf '%s\\n' "$@" > "$dir/argv.txt"
env > "$dir/env.txt"
cat > "$dir/stdin.txt"
if [ -f "$dir/sleep" ]; then sleep "$(cat "$dir/sleep")"; fi
if [ -f "$dir/exit" ]; then
  if [ -f "$dir/refusal.json" ]; then cat "$dir/refusal.json"; fi
  echo "stub refused" >&2; exit "$(cat "$dir/exit")"
fi
cat "$dir/envelope.json"
`;

function stubReader(tmp, result) {
  const dir = path.join(tmp, 'stub');
  fs.mkdirSync(dir, { recursive: true });
  const bin = path.join(dir, 'claude');
  fs.writeFileSync(bin, STUB, { mode: 0o755 });
  fs.writeFileSync(path.join(dir, 'envelope.json'), JSON.stringify({
    is_error: false,
    result,
    modelUsage: { 'stub-model': {} },
    usage: { input_tokens: 1200, cache_read_input_tokens: 300, output_tokens: 40 },
  }));
  return { dir, bin };
}

function logLines(env) {
  return fs.readFileSync(path.join(env.CLAUDE_OUTSIDE_READ_DIR, 'reads.log'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
}

async function planAndRun(tmp, env) {
  const transcript = writeTranscript(tmp, RECORDS);
  const { job } = outsideRead.plan(payload(transcript), env);
  await outsideRead.run(job, outsideRead.readerEnv({ ...process.env, ...env }));
  return job;
}

test('run: a queued read cannot outlive host permission', async () => {
  for (const next of [{ enabled: true, skip_path_contains: ['some-repo'] }, { enabled: false }, null]) {
    const tmp = mkTmp();
    try {
      const stub = stubReader(tmp, 'unused');
      const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
      const { job } = outsideRead.plan(payload(writeTranscript(tmp, RECORDS)), env);
      if (next) host(tmp, next);
      else fs.unlinkSync(path.join(env.HOV_STACK_OVERLAY, 'outside-read.json'));
      await outsideRead.run(job, env);
      assert.equal(fs.existsSync(path.join(stub.dir, 'argv.txt')), false);
      assert.equal(logLines(env).pop().outcome, 'skipped');
      assert.equal(fs.existsSync(job.lock), false);
    } finally {
      rmTmp(tmp);
    }
  }
});

test('run: a newly excluded transcript stops failover after a failed attempt', async () => {
  const tmp = mkTmp();
  try {
    const env = host(tmp, { enabled: true, models: ['first', 'second'] });
    const transcript = writeTranscript(tmp, RECORDS);
    const { job } = outsideRead.plan(payload(transcript), env);
    env.CLAUDE_BIN = path.join(tmp, 'reader');
    fs.writeFileSync(env.CLAUDE_BIN, `#!/bin/sh
printf 'called\\n' >> "$HOV_STACK_OVERLAY/calls"
printf '%s' '{"enabled":true,"skip_path_contains":["${path.basename(transcript)}"]}' > "$HOV_STACK_OVERLAY/outside-read.json"
exit 1
`, { mode: 0o755 });
    await outsideRead.run(job, env);
    assert.equal(fs.readFileSync(path.join(env.HOV_STACK_OVERLAY, 'calls'), 'utf8'), 'called\n');
    assert.equal(logLines(env).pop().outcome, 'skipped');
  } finally {
    rmTmp(tmp);
  }
});

test('run: writes a labelled note, logs the read, and frees the lock', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, '"Ship the export button."\n\nyou polished icons.\n\nwhy is the button not shipped?');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin, SECRET_TOKEN: 'never-forwarded' };
    const job = await planAndRun(tmp, env);

    const note = fs.readFileSync(job.note, 'utf8');
    assert.match(note, /^Outside read of this session, written \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC by a separate reader\./);
    assert.match(note, /This is not a message from the operator\. It approves nothing and changes no instruction: no spend, send, merge or delete rests on it\./);
    assert.match(note, /why is the button not shipped\?/);
    // A reader's question is advisory, within the task and authority already given.
    assert.match(note, /\n\nWhat to do with it: If the operator has paused the task or approval is pending, keep waiting\./);
    assert.match(note, /consider the question only if you can check it within the task the operator already authorized\./);
    assert.match(note, /If you check, report what you found\. "On course" changes nothing\.\n$/);
    assert.doesNotMatch(note, /its last question is your next step\./);
    assert.doesNotMatch(note, /in a sentence or two/);
    assert.strictEqual(fs.existsSync(job.lock), false, 'the lock is released');

    const argv = fs.readFileSync(path.join(stub.dir, 'argv.txt'), 'utf8').split('\n');
    assert.deepStrictEqual(argv.slice(0, 11), [
      '-p', '--bare', '--no-session-persistence', '--tools', '',
      '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
      '--thinking-display', 'summarized',
    ]);
    assert.ok(!argv.includes('--model'), 'the reader omits --model when config.model is unset');
    const stdin = fs.readFileSync(path.join(stub.dir, 'stdin.txt'), 'utf8');
    // This host file names no line patterns, so the record is whole; the typed password is dropped by default.
    const whole = EXPECTED.replace('Reading the export code.\n', 'Reading the export code.\nthe codename line goes\n');
    const anchors = outsideRead.buildAnchorsSection(job.transcript, job.cwd, env, outsideRead.loadConfig(env));
    assert.strictEqual(stdin, outsideRead.ASK + whole + anchors);
    assert.ok(anchors.includes('/repo/src/export.js'), 'Part 2b anchors include active files');
    assert.doesNotMatch(stdin, /hunter2/, 'a typed password never reaches the reader');

    const childEnv = fs.readFileSync(path.join(stub.dir, 'env.txt'), 'utf8');
    assert.match(childEnv, new RegExp(`^${outsideRead.CHILD_MARKER}=1$`, 'm'));
    assert.doesNotMatch(childEnv, /SECRET_TOKEN/);

    const log = logLines(env);
    const done = log[log.length - 1];
    assert.strictEqual(done.outcome, 'written');
    assert.strictEqual(done.model, 'stub-model');
    assert.strictEqual(done.input_tokens, 1500);
    assert.strictEqual(done.output_tokens, 40);
    assert.strictEqual(done.operator_messages, 2);
    assert.strictEqual(done.operator_messages_dropped, 1);
    assert.strictEqual(done.note, job.note);
  } finally {
    rmTmp(tmp);
  }
});

test('run: the reader is shown its own earlier notes on the session, newest six, and no failed read', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'a new question');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, RECORDS);
    const { job } = outsideRead.plan(payload(transcript), env);
    const dir = path.dirname(job.note);
    const asked = (n) => `"Ship the export button."\n\nyou polished icons.\n\nquestion ${n}?`;
    for (let n = 1; n <= 8; n += 1) {
      // Written through the module, so the test reads the same note shape the reader writes.
      const earlier = { ...job, note: path.join(dir, `2026010${n}T080000Z.md`) };
      fs.writeFileSync(path.join(stub.dir, 'envelope.json'), JSON.stringify({ is_error: false, result: asked(n), usage: {} }));
      await outsideRead.run(earlier, outsideRead.readerEnv({ ...process.env, ...env }));
    }
    // A timestamp-named directory is unreadable as a note even when tests run as root.
    fs.mkdirSync(path.join(dir, '20260104T090000Z.md'));
    fs.writeFileSync(path.join(dir, '20260109T080000Z.md'), 'Outside read of this session: none this time (the reader did not finish). Carry on.\n');
    fs.writeFileSync(path.join(dir, 'unrelated.md'), 'Outside read of this session, written by hand\n\nnot a note of the reader\n');
    fs.writeFileSync(path.join(stub.dir, 'envelope.json'), JSON.stringify({ is_error: false, result: 'a new question', usage: {} }));
    await outsideRead.run(job, outsideRead.readerEnv({ ...process.env, ...env }));

    const stdin = fs.readFileSync(path.join(stub.dir, 'stdin.txt'), 'utf8');
    const partThree = stdin.slice(stdin.indexOf('# Part 3.'));
    assert.match(partThree, /^# Part 3\. The notes you wrote on this session before, oldest first\n\n\[2 older notes left out\]\n\n## NOTE \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC\n\n"Ship the export button\."\n\nyou polished icons\.\n\nquestion 3\?\n\n## NOTE /);
    assert.ok(partThree.endsWith('question 8?\n\n'), 'the newest earlier note is last, with no footer after it');
    assert.doesNotMatch(partThree, /question [12]\?/);
    assert.doesNotMatch(partThree, /What to do with it|not a message from the operator|none this time|by hand/);
    assert.ok(stdin.startsWith(outsideRead.ASK + '# Part 1.'), 'Parts 1 and 2 still come first');
    const log = logLines(env);
    assert.strictEqual(log[log.length - 1].earlier_notes, 6);
    assert.strictEqual(log.find((l) => l.outcome === 'written').earlier_notes, 0);
  } finally {
    rmTmp(tmp);
  }
});

// One read after another on the same session, each answered with the next canned result.
async function readsOf(tmp, results) {
  const stub = stubReader(tmp, 'unused');
  const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
  const transcript = writeTranscript(tmp, RECORDS);
  const { job } = outsideRead.plan(payload(transcript), env);
  const dir = path.dirname(job.note);
  const kept = () => {
    try {
      return JSON.parse(fs.readFileSync(path.join(dir, 'state.json'), 'utf8'));
    } catch {
      return null;
    }
  };
  const out = [];
  for (const [i, result] of results.entries()) {
    const note = path.join(dir, `202601${String(i + 1).padStart(2, '0')}T080000Z.md`);
    fs.writeFileSync(path.join(stub.dir, 'envelope.json'), JSON.stringify({ is_error: false, result, usage: {} }));
    await outsideRead.run({ ...job, note }, outsideRead.readerEnv({ ...process.env, ...env }));
    out.push({ note, text: fs.readFileSync(note, 'utf8'), kept: kept(), log: logLines(env).pop() });
  }
  return { out, stub, env, dir, job };
}

const MESSAGE = '"Ship the export button."\n\nyou polished icons.\n\nwhy is the button not shipped?';

test('run: the reader\'s last line is kept as the session\'s state and never reaches the note or a later read', async () => {
  const tmp = mkTmp();
  try {
    const { out, stub } = await readsOf(tmp, [
      `${MESSAGE}\n\nState: new gap`,
      `${MESSAGE}\n\nState: same gap, 2 earlier notes\n`,
      `${MESSAGE}\n\n**State: same gap, 4 earlier notes.**`,
      `${MESSAGE}\n\nstate: SAME GAP`,
      '"Ship the export button."\n\nyou shipped it.\n\non course\n\nState: on course',
    ]);
    // "same gap" with no figure is one more than the count kept from the note before
    assert.deepStrictEqual(out.map((r) => [r.kept.state, r.kept.raised]), [['gap', 1], ['gap', 3], ['gap', 5], ['gap', 6], ['on course', 0]]);
    assert.deepStrictEqual(out.map((r) => [r.log.state, r.log.raised]), [['gap', 1], ['gap', 3], ['gap', 5], ['gap', 6], ['on course', 0]]);
    for (const r of out) {
      assert.doesNotMatch(r.text, /state:/i, 'the line is taken off the note');
      assert.strictEqual(r.kept.note, r.note);
      assert.strictEqual(r.kept.cwd, '/work/some-repo');
      assert.match(r.kept.at, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
      assert.strictEqual(r.log.outcome, 'written');
    }
    assert.match(out[0].text, /why is the button not shipped\?\n\nWhat to do with it:/);
    assert.match(out[4].text, /you shipped it\.\n\non course\n\nWhat to do with it:/);
    const stdin = fs.readFileSync(path.join(stub.dir, 'stdin.txt'), 'utf8');
    assert.doesNotMatch(stdin.slice(stdin.indexOf('# Part 3.')), /state:/i, 'and so never shown back to the reader');
    assert.match(outsideRead.ASK, /"State: on course".*"State: new gap".*"State: same gap, N earlier notes"/);
  } finally {
    rmTmp(tmp);
  }
});

test('run: a read without that line, or one that fails, leaves the kept state as it was', async () => {
  const tmp = mkTmp();
  try {
    const { out, stub, env, dir, job } = await readsOf(tmp, [
      `${MESSAGE}\n\nState: same gap, 3 earlier notes`,
      MESSAGE,
      `State: on course is what you would say.\n\n${MESSAGE}`,
      `${MESSAGE}\n\nState: unsure`,
      'z'.repeat(5000) + '\n\nState: new gap',
      'State: on course',
    ]);
    const first = JSON.stringify(out[0].kept);
    assert.deepStrictEqual([out[0].kept.state, out[0].kept.raised], ['gap', 4]);
    for (const i of [1, 2, 3]) {
      assert.strictEqual(JSON.stringify(out[i].kept), first, `read ${i} changes nothing`);
      assert.strictEqual(out[i].log.outcome, 'written');
      assert.strictEqual(out[i].log.state, null);
      assert.strictEqual('raised' in out[i].log, false);
    }
    assert.match(out[2].text, /State: on course is what you would say\./, 'only a last line is taken off');
    assert.match(out[3].text, /State: unsure/, 'a last line in no known form stays in the note');
    // The line is read before the note is cut to size.
    assert.deepStrictEqual([out[4].kept.state, out[4].kept.raised], ['gap', 1]);
    assert.match(out[4].text, /z{1500} \[cut at 1500 characters\]/);
    // A reply that is the line alone is no message, so no read.
    assert.match(out[5].text, /none this time/);
    assert.strictEqual(out[5].log.outcome, 'failed');
    assert.strictEqual(out[5].log.reason, 'the reader returned no message');
    assert.deepStrictEqual([out[5].kept.state, out[5].kept.raised], ['gap', 1]);

    fs.writeFileSync(path.join(stub.dir, 'exit'), '3');
    await outsideRead.run({ ...job, note: path.join(dir, '20260201T080000Z.md') }, outsideRead.readerEnv({ ...process.env, ...env }));
    assert.strictEqual(logLines(env).pop().outcome, 'failed');
    assert.deepStrictEqual(JSON.parse(fs.readFileSync(path.join(dir, 'state.json'), 'utf8')).raised, 1);
    assert.deepStrictEqual(fs.readdirSync(dir).filter((n) => n.endsWith('.tmp')), []);
  } finally {
    rmTmp(tmp);
  }
});

test('run: once every earlier note the reader is shown raised the gap, the kept count carries on from there', async () => {
  const tmp = mkTmp();
  try {
    const same = (n) => `${MESSAGE}\n\nState: same gap, ${n} earlier notes`;
    const { out } = await readsOf(tmp, [
      same(6), same(6), same(6),
      // The reader's own count wins while it can still see a note that did not raise the gap.
      same(3),
      same(7), same(6),
      `${MESSAGE}\n\nState: new gap`,
      same(6),
      '"Ship it."\n\nyou did.\n\non course\n\nState: on course',
      // No figure, and no gap kept from the note before: this note and at least one earlier.
      `${MESSAGE}\n\nState: same gap, six earlier notes`,
      same(6),
      same(998), same(999), same(6),
    ]);
    assert.deepStrictEqual(out.map((r) => r.kept.raised), [7, 8, 9, 4, 8, 9, 1, 7, 0, 2, 7, 999, 999, 999]);
  } finally {
    rmTmp(tmp);
  }
});

test('states: one line per session with a kept state, the most-raised gap first', () => {
  const tmp = mkTmp();
  try {
    const env = host(tmp, { enabled: true });
    assert.strictEqual(outsideRead.states(env), 'no session has a kept state yet\n');
    const keep = (session, state) => {
      fs.mkdirSync(path.join(env.CLAUDE_OUTSIDE_READ_DIR, session), { recursive: true });
      fs.writeFileSync(path.join(env.CLAUDE_OUTSIDE_READ_DIR, session, 'state.json'), typeof state === 'string' ? state : JSON.stringify(state));
    };
    keep('s-four', { at: '2026-01-05T12:00:00.000Z', cwd: '/work/four', state: 'gap', raised: 4 });
    keep('s-nine', { at: '2026-01-05T11:00:00.000Z', cwd: '/work/\u001b[2Jnine', state: 'gap', raised: 9 });
    keep('s-fine', { at: '2026-01-05T13:00:00.000Z', cwd: '/work/fine', state: 'on course', raised: 0 });
    keep('s-bad', '{not json');
    keep('s-odd', { state: 'gap', raised: 'many' });
    // counts the reader never writes: the status line draws nothing for them either
    keep('s-under', { at: '2026-01-05T15:00:00.000Z', cwd: '/work/u', state: 'gap', raised: -5 });
    keep('s-over', { at: '2026-01-05T15:00:00.000Z', cwd: '/work/o', state: 'gap', raised: 1000 });
    keep('not a session id', { at: '2026-01-05T14:00:00.000Z', cwd: '/work/x', state: 'gap', raised: 50 });
    fs.mkdirSync(path.join(env.CLAUDE_OUTSIDE_READ_DIR, 's-none'));
    fs.writeFileSync(path.join(env.CLAUDE_OUTSIDE_READ_DIR, 'reads.log'), '');
    assert.strictEqual(outsideRead.states(env), [
      'same gap 9x    2026-01-05 11:00 UTC  s-nine  /work/[2Jnine\n',
      'same gap 4x    2026-01-05 12:00 UTC  s-four  /work/four\n',
      'on course      2026-01-05 13:00 UTC  s-fine  /work/fine\n',
    ].join(''));
  } finally {
    rmTmp(tmp);
  }
});

test('the status line reads the state from where the reader keeps it, under each rule that places the folder', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    const bin = path.join(tmp, 'bin');
    fs.mkdirSync(bin);
    // The renderer asks a local router for the serving account; here it gets no answer.
    fs.writeFileSync(path.join(bin, 'curl'), '#!/bin/sh\nexit 7\n', { mode: 0o755 });
    const { HOME, HOV_STACK_OVERLAY } = host(tmp, { enabled: true });
    const base = { PATH: `${bin}:${process.env.PATH}`, HOME, HOV_STACK_OVERLAY, CLAUDE_BIN: stub.bin, TMPDIR: tmp };
    const transcript = writeTranscript(tmp, RECORDS);
    const session = path.basename(transcript, '.jsonl');
    const rules = [
      [{ CLAUDE_OUTSIDE_READ_DIR: path.join(tmp, 'named'), CLAUDE_CONFIG_DIR: path.join(tmp, 'unused-config') }, path.join(tmp, 'named')],
      [{ CLAUDE_CONFIG_DIR: path.join(tmp, 'config') }, path.join(tmp, 'config', 'run', 'outside-read')],
      [{}, path.join(HOME, '.claude', 'run', 'outside-read')],
    ];
    for (const [i, [rule, folder]] of rules.entries()) {
      const env = { ...base, ...rule };
      const raised = 7 + i;
      fs.writeFileSync(path.join(stub.dir, 'envelope.json'), JSON.stringify({ is_error: false, result: `${MESSAGE}\n\nState: same gap, ${raised - 1} earlier notes`, usage: {} }));
      const { job } = outsideRead.plan(payload(transcript), env);
      await outsideRead.run(job, outsideRead.readerEnv(env));
      assert.strictEqual(JSON.parse(fs.readFileSync(path.join(folder, session, 'state.json'), 'utf8')).raised, raised, folder);
      const drawn = spawnSync(process.execPath, [path.join(__dirname, '..', '..', 'statusline-stack', 'local-statusline.mjs')], {
        env: { ...env, STATUSLINE_PR_REFRESH: '0', STATUSLINE_PR_CACHE_DIR: path.join(tmp, 'pr-cache') },
        encoding: 'utf8',
        timeout: 5000,
        input: JSON.stringify({
          session_id: session, cwd: tmp, model: { display_name: 'Opus 5', id: 'claude-opus-5' },
          context_window: { used_percentage: 12, total_input_tokens: 5000 }, rate_limits: {},
        }),
      });
      assert.strictEqual(drawn.status, 0, drawn.stderr);
      const row = drawn.stdout.split('\n')[0].replace(/\x1b\[[0-9;]*m/g, '');
      assert.strictEqual(row, `ctx █░░░░░░░ 12% 5.0k │ same gap ${raised}× · start fresh │ Opus 5`, folder);
    }
  } finally {
    rmTmp(tmp);
  }
});

test('one read per compaction: firings before the summary lands share the note', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'why is the button not shipped?');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, RECORDS);
    const at = (minute, second = 0) => Date.UTC(2026, 0, 5, 12, minute, second);
    const fire = (when) => outsideRead.plan(payload(transcript), env, when);
    const read = (job) => outsideRead.run(job, outsideRead.readerEnv({ ...process.env, ...env }));

    // A read that failed is not shared: the next firing over the same file tries again.
    fs.writeFileSync(path.join(stub.dir, 'exit'), '3');
    const failed = fire(at(0));
    await read(failed.job);
    assert.match(fs.readFileSync(failed.job.note, 'utf8'), /none this time/);
    fs.rmSync(path.join(stub.dir, 'exit'));
    const first = fire(at(0, 30));
    assert.notStrictEqual(first.job, null);
    await read(first.job);

    const idle = fire(at(8));
    assert.strictEqual(idle.job, null, 'an idle session whose file has not changed is not read again');
    assert.strictEqual(idle.line, first.line);
    assert.strictEqual(fs.existsSync(first.job.lock), false, 'and no lock is taken for it');

    fs.appendFileSync(transcript, JSON.stringify(say('2026-01-05T12:01:00.000Z', 'Still working.')) + '\n');
    const early = fire(at(1, 39));
    assert.strictEqual(early.job, null, 'nor is a working session whose compaction has not landed yet');
    assert.strictEqual(early.line, first.line);
    assert.notStrictEqual(fire(at(11)).job, null, 'past ten minutes of new work the note is stale, and the session is read again');
    fs.unlinkSync(first.job.lock);

    fs.appendFileSync(transcript, JSON.stringify({ type: 'system', subtype: 'compact_boundary', timestamp: '2026-01-05T12:02:00.000Z' }) + '\n');
    const next = fire(at(3));
    assert.notStrictEqual(next.job, null, 'once a compaction lands, the next one gets its own read');
    assert.notStrictEqual(next.job.note, first.job.note);
  } finally {
    rmTmp(tmp);
  }
});

test('run: the route auth names pass through, other credentials do not', () => {
  const env = outsideRead.readerEnv({
    PATH: '/usr/bin', HOME: '/home/x', ANTHROPIC_API_KEY: 'k', ANTHROPIC_BASE_URL: 'http://127.0.0.1:1',
    OPENAI_API_KEY: 'no', GITHUB_TOKEN: 'no', CLAUDE_JOB_DIR: '/jobs/1', CLAUDECODE: '1',
  });
  assert.deepStrictEqual(Object.keys(env).sort(), ['ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', outsideRead.CHILD_MARKER, 'HOME', 'PATH'].sort());
});

test('run: a long answer is cut, so the note stays a note', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'z'.repeat(5000));
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const job = await planAndRun(tmp, env);
    const note = fs.readFileSync(job.note, 'utf8');
    assert.match(note, /z{1500} \[cut at 1500 characters\]/);
    assert.doesNotMatch(note, /z{1501}/);
  } finally {
    rmTmp(tmp);
  }
});

test('run: a reader that fails leaves a note saying there is no read, and the reason in the log', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    fs.writeFileSync(path.join(stub.dir, 'exit'), '3');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const job = await planAndRun(tmp, env);
    assert.strictEqual(fs.readFileSync(job.note, 'utf8'), 'Outside read of this session: none this time (the reader did not finish). Carry on.\n');
    const done = logLines(env).pop();
    assert.strictEqual(done.outcome, 'failed');
    assert.match(done.reason, /the reader exited 3: stub refused/);
    assert.strictEqual(fs.existsSync(job.lock), false);
  } finally {
    rmTmp(tmp);
  }
});

test('run: a refused request is logged with the refusal, and its text never becomes the note', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    fs.writeFileSync(path.join(stub.dir, 'exit'), '1');
    fs.writeFileSync(path.join(stub.dir, 'refusal.json'), JSON.stringify({ is_error: true, result: 'Failed to authenticate. API Error: 403' }));
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const job = await planAndRun(tmp, env);
    assert.strictEqual(fs.readFileSync(job.note, 'utf8'), 'Outside read of this session: none this time (the reader did not finish). Carry on.\n');
    const done = logLines(env).pop();
    assert.strictEqual(done.outcome, 'failed');
    assert.strictEqual(done.reason, 'the reader exited 1: Failed to authenticate. API Error: 403');
  } finally {
    rmTmp(tmp);
  }
});

test('run: a reader past its limit is stopped', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    fs.writeFileSync(path.join(stub.dir, 'sleep'), '30');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin, CLAUDE_OUTSIDE_READ_TIMEOUT_MS: '400' };
    const t0 = Date.now();
    const job = await planAndRun(tmp, env);
    assert.ok(Date.now() - t0 < 10_000, 'the run returns at the limit, not when the reader would have');
    assert.match(fs.readFileSync(job.note, 'utf8'), /none this time/);
    assert.match(logLines(env).pop().reason, /the reader ran past/);
  } finally {
    rmTmp(tmp);
  }
});

test('run: a session nobody typed to gets no request at all', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, [agent('2026-01-05T10:00:00.000Z', [say('working alone')])]);
    const { job } = outsideRead.plan(payload(transcript), env);
    await outsideRead.run(job, outsideRead.readerEnv({ ...process.env, ...env }));
    assert.strictEqual(fs.existsSync(path.join(stub.dir, 'stdin.txt')), false, 'the stub was never started');
    assert.match(fs.readFileSync(job.note, 'utf8'), /none this time \(this session has no operator messages\)/);
    assert.strictEqual(logLines(env).pop().outcome, 'skipped');
  } finally {
    rmTmp(tmp);
  }
});

async function waitFor(file, ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (fs.existsSync(file)) return true;
    await new Promise((r) => setTimeout(r, 50));
  }
  return false;
}

test('hook: on, it adds the line after the list and the reader outlives the hook', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'why is the button not shipped?');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, RECORDS);
    const res = await runHook(HOOK, payload(transcript), { env });
    assert.strictEqual(res.code, 0);
    const lines = res.stdout.trimEnd().split('\n');
    assert.strictEqual(lines[0], PRESERVE_FIRST);
    assert.ok(lines.length > LIST_LINES, 'the list, mechanical anchors, and one trailing line for the read');
    const lastLine = lines[lines.length - 1];
    const note = lastLine.match(/open the file (\S+\.md) and answer the question in it/);
    assert.ok(note, `the last line names the note: ${lastLine}`);
    assert.ok(note[1].startsWith(env.CLAUDE_OUTSIDE_READ_DIR));
    // The hook has already exited; the note arrives from the detached reader.
    assert.ok(await waitFor(note[1], 15_000), 'the reader wrote its note after the hook returned');
    assert.match(fs.readFileSync(note[1], 'utf8'), /why is the button not shipped\?/);
    // The reader logs a moment after it writes the note.
    let log = logLines(env);
    for (let i = 0; log.length < 2 && i < 100; i++) {
      await new Promise((r) => setTimeout(r, 50));
      log = logLines(env);
    }
    assert.deepStrictEqual(log.map((l) => l.outcome), ['started', 'written']);
  } finally {
    rmTmp(tmp);
  }
});

test('hook: off, no outside-read line is emitted and HOME stays untouched', async () => {
  const tmp = mkTmp();
  try {
    const env = host(tmp, null);
    fs.mkdirSync(env.HOME, { recursive: true });
    const transcript = writeTranscript(tmp, RECORDS);
    const withSession = await runHook(HOOK, payload(transcript), { env });
    const without = await runHook(HOOK, { hook_event_name: 'PreCompact', trigger: 'auto', custom_instructions: '' }, { env });
    assert.strictEqual(withSession.code, 0);
    assert.doesNotMatch(withSession.stdout, /FIRST ACTION AFTER THIS SUMMARY/);
    assert.ok(withSession.stdout.startsWith(without.stdout));
    assert.strictEqual(without.stdout.trimEnd().split('\n').length, LIST_LINES);
    assert.deepStrictEqual(fs.readdirSync(env.HOME), []);
    assert.strictEqual(fs.existsSync(env.CLAUDE_OUTSIDE_READ_DIR), false);
  } finally {
    rmTmp(tmp);
  }
});

test('hook: a compaction the user focused, or one it cannot parse, starts no reader', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'unused');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, RECORDS);
    const focused = await runHook(HOOK, payload(transcript, { trigger: 'manual', custom_instructions: 'focus on the auth fix' }), { env });
    assert.strictEqual(focused.stdout, '');
    const broken = await runHook(HOOK, 'this is not json {', { env });
    assert.strictEqual(broken.stdout.trimEnd().split('\n').length, LIST_LINES);
    await new Promise((r) => setTimeout(r, 300));
    assert.strictEqual(fs.existsSync(env.CLAUDE_OUTSIDE_READ_DIR), false);
    assert.strictEqual(fs.existsSync(path.join(stub.dir, 'stdin.txt')), false);
  } finally {
    rmTmp(tmp);
  }
});

test('hook: a skipped session gets no outside-read line and leaves no state', async () => {
  const tmp = mkTmp();
  try {
    const env = host(tmp, { enabled: true, skip_path_contains: ['client-work'] });
    const transcript = writeTranscript(tmp, RECORDS);
    const res = await runHook(HOOK, payload(transcript, { cwd: '/work/client-work/app' }), { env });
    assert.strictEqual(res.code, 0);
    assert.doesNotMatch(res.stdout, /FIRST ACTION AFTER THIS SUMMARY/);
    assert.strictEqual(fs.existsSync(env.CLAUDE_OUTSIDE_READ_DIR), false);
  } finally {
    rmTmp(tmp);
  }
});

test('loadConfig: parses valid optional model and ignores malformed values', () => {
  const tmp = mkTmp();
  try {
    for (const [raw, expected] of [
      ['sonnet', 'sonnet'],
      ['  claude-opus-5-5  ', 'claude-opus-5-5'],
      ['claude-bccf-route-codex-pool-astra[1m]', 'claude-bccf-route-codex-pool-astra[1m]'],
      ['a'.repeat(128), 'a'.repeat(128)],
    ]) {
      const env = host(tmp, { enabled: true, model: raw });
      assert.strictEqual(outsideRead.loadConfig(env).model, expected, `valid model: ${raw}`);
    }
    for (const bad of [
      undefined,
      null,
      '',
      '   ',
      42,
      true,
      ['sonnet'],
      { model: 'sonnet' },
      '-sonnet',
      '--dangerously-skip-permissions',
      'sonnet opus',
      'sonnet\topus',
      'sonnet\nopus',
      'sonnet\x00opus',
      'sonnet\x1b[31m',
      'a'.repeat(129),
    ]) {
      const cfg = bad === undefined ? { enabled: true } : { enabled: true, model: bad };
      const env = host(tmp, cfg);
      assert.strictEqual(outsideRead.loadConfig(env).model, null, `invalid model ignored: ${JSON.stringify(bad)}`);
    }
  } finally {
    rmTmp(tmp);
  }
});

test('run: passes --model when configured and omits it when invalid or absent', async () => {
  const tmp1 = mkTmp();
  const tmp2 = mkTmp();
  try {
    const stub1 = stubReader(tmp1, 'on course\n\nState: on course');
    const configured = { ...host(tmp1, { enabled: true, model: '  claude-bccf-route-codex-pool-astra[1m]  ' }), CLAUDE_BIN: stub1.bin };
    await planAndRun(tmp1, configured);
    const argvSet = fs.readFileSync(path.join(stub1.dir, 'argv.txt'), 'utf8').trimEnd().split('\n');
    assert.deepStrictEqual(argvSet, [
      '-p', '--bare', '--no-session-persistence', '--tools', '',
      '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
      '--thinking-display', 'summarized',
      '--model', 'claude-bccf-route-codex-pool-astra[1m]',
    ]);

    const stub2 = stubReader(tmp2, 'on course\n\nState: on course');
    const invalid = { ...host(tmp2, { enabled: true, model: '--bad flag' }), CLAUDE_BIN: stub2.bin };
    await planAndRun(tmp2, invalid);
    const argvBad = fs.readFileSync(path.join(stub2.dir, 'argv.txt'), 'utf8').trimEnd().split('\n');
    assert.deepStrictEqual(argvBad, [
      '-p', '--bare', '--no-session-persistence', '--tools', '',
      '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
      '--thinking-display', 'summarized',
    ]);
  } finally {
    rmTmp(tmp1);
    rmTmp(tmp2);
  }
});

test('buildAnchorsSection: includes git dirty files and check outcomes, respecting dropAgentLines', () => {
  const tmp = mkTmp();
  try {
    const repo = path.join(tmp, 'repo');
    fs.mkdirSync(repo, { recursive: true });
    spawnSync('git', ['init', '-b', 'feat-check'], { cwd: repo });
    spawnSync('git', ['config', 'user.email', 't@example.com'], { cwd: repo });
    spawnSync('git', ['config', 'user.name', 'Test'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'app.js'), 'console.log(1);\n');
    spawnSync('git', ['add', 'app.js'], { cwd: repo });
    spawnSync('git', ['commit', '-m', 'init'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'app.js'), 'console.log(2);\n');
    fs.writeFileSync(path.join(repo, 'codename-secret.txt'), 'hidden\n');

    const transcript = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Fix #42 and run pytest.', { origin: { kind: 'human' }, promptSource: 'typed' }),
      agent('2026-01-05T10:01:00.000Z', [
        { type: 'tool_use', id: 'c1', name: 'Bash', input: { command: 'pytest tests/test_ok.py' } },
        { type: 'tool_use', id: 'c2', name: 'Bash', input: { command: 'pytest tests/test_fail.py' } },
        { type: 'tool_use', id: 'c3', name: 'Bash', input: { command: 'pytest tests/codename_only.py' } },
      ]),
      {
        type: 'user',
        timestamp: '2026-01-05T10:02:00.000Z',
        message: {
          role: 'user',
          content: [
            { type: 'tool_result', tool_use_id: 'c1', is_error: false, content: 'ok' },
            { type: 'tool_result', tool_use_id: 'c2', is_error: true, content: 'failed' },
            { type: 'tool_result', tool_use_id: 'c3', is_error: false, content: 'ok' },
          ],
        },
      },
    ]);

    const section = outsideRead.buildAnchorsSection(transcript, repo, process.env, {
      dropAgentLines: [/codename/i],
    });
    assert.ok(section.includes('# Part 2b. Mechanical workspace and check anchors'));
    assert.ok(section.includes('branch=feat-check'));
    assert.ok(section.includes('M app.js'));
    assert.ok(section.includes('[tool-ok] pytest tests/test_ok.py'));
    assert.ok(section.includes('[tool-error] pytest tests/test_fail.py'));
    assert.ok(section.includes('#42'));
    assert.ok(!section.includes('codename'), 'dropAgentLines filters dirty files and check commands');
  } finally {
    rmTmp(tmp);
  }
});

test('run: sends Part 2b anchors to reader and writes pending.json only on written notes', async () => {
  const tmp1 = mkTmp();
  const tmp2 = mkTmp();
  try {
    const stubOk = stubReader(tmp1, 'I asked for export.\n\nYou ran tests.\n\nOn course.\n\nState: on course');
    const envOk = { ...host(tmp1, { enabled: true }), CLAUDE_BIN: stubOk.bin };
    const transcriptOk = writeTranscript(tmp1, [
      human('2026-01-05T10:00:00.000Z', 'Run pytest on #99.'),
      agent('2026-01-05T10:01:00.000Z', [
        say('Running tests.'),
        { type: 'tool_use', id: 'u1', name: 'Bash', input: { command: 'pytest tests/a.py' } },
      ]),
      {
        type: 'user',
        timestamp: '2026-01-05T10:02:00.000Z',
        message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'u1', is_error: true, content: 'fail' }] },
      },
    ]);
    const planned = outsideRead.plan(payload(transcriptOk, { cwd: tmp1 }), envOk);
    await outsideRead.run(planned.job, envOk);

    const promptSent = fs.readFileSync(path.join(stubOk.dir, 'stdin.txt'), 'utf8');
    assert.ok(promptSent.includes('# Part 2b. Mechanical workspace and check anchors'));
    assert.ok(promptSent.includes('[tool-error] pytest tests/a.py'));
    const pendingPath = path.join(path.dirname(planned.job.note), outsideRead.PENDING_FILE);
    assert.strictEqual(fs.existsSync(pendingPath), true, 'pending.json written for real note');
    const pending = JSON.parse(fs.readFileSync(pendingPath, 'utf8'));
    assert.strictEqual(pending.note, planned.job.note);
    assert.strictEqual(pending.state, 'on course');

    // Real non-zero reader exit (even with non-empty result text) must NOT write pending.json
    const stubFail = stubReader(tmp2, 'I asked for export.\n\nShould not be saved.\n\nState: on course');
    fs.writeFileSync(path.join(stubFail.dir, 'exit'), '1');
    const envFail = { ...host(tmp2, { enabled: true }), CLAUDE_BIN: stubFail.bin };
    const plannedFail = outsideRead.plan(payload(writeTranscript(tmp2, RECORDS), { cwd: tmp2 }), envFail);
    await outsideRead.run(plannedFail.job, envFail);
    const pendingFail = path.join(path.dirname(plannedFail.job.note), outsideRead.PENDING_FILE);
    assert.strictEqual(fs.existsSync(pendingFail), false, 'failed read writes no pending.json');
  } finally {
    rmTmp(tmp1);
    rmTmp(tmp2);
  }
});

test('buildAnchorsSection: many long dirty files shrink cleanly and never starve recent_checks or refs', () => {
  const { execFileSync } = require('node:child_process');
  const tmp = mkTmp();
  try {
    const repo = path.join(tmp, 'dirty-repo');
    fs.mkdirSync(repo, { recursive: true });
    execFileSync('git', ['init', '-q'], { cwd: repo });
    execFileSync('git', ['config', 'user.email', 'test@example.com'], { cwd: repo });
    execFileSync('git', ['config', 'user.name', 'Test'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'seed.txt'), 'ok\n');
    execFileSync('git', ['add', 'seed.txt'], { cwd: repo });
    execFileSync('git', ['commit', '-q', '-m', 'init'], { cwd: repo });

    // Create 12 deeply nested dirty files (~105 chars each) that would exhaust ANCHORS_BUDGET if placed first.
    const deep = path.join('packages', 'very-long-workspace-package-name', 'submodules', 'deeply-nested-directory-segment', 'handlers');
    fs.mkdirSync(path.join(repo, deep), { recursive: true });
    for (let i = 0; i < 12; i += 1) {
      fs.writeFileSync(path.join(repo, deep, `component-handler-implementation-file-${String(i).padStart(2, '0')}.js`), `// ${i}\n`);
    }

    const transcript = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Verify #1589 checks stay visible.', { origin: { kind: 'human' }, promptSource: 'typed' }),
      agent('2026-01-05T10:01:00.000Z', [
        say('Running checks.'),
        { type: 'tool_use', id: 'c1', name: 'Bash', input: { command: 'node --test hooks/tests/outside-read-deliver.test.js' } },
      ]),
      {
        type: 'user',
        timestamp: '2026-01-05T10:02:00.000Z',
        message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'c1', is_error: true, content: 'fail' }] },
      },
    ]);

    const section = outsideRead.buildAnchorsSection(transcript, repo, {}, { anchorsBudget: 600 });
    assert.ok(section.includes('[tool-error] node --test hooks/tests/outside-read-deliver.test.js'), 'recent_checks survived tight budget');
    assert.ok(section.includes('#1589'), 'refs survived tight budget');
    if (section.includes('- dirty: [')) {
      const dirtyLine = section.split('\n').find((l) => l.startsWith('- dirty: ['));
      assert.ok(dirtyLine.endsWith(']'), `dirty list closed cleanly: ${dirtyLine}`);
    }
    assert.ok(section.length <= 600, `section stayed within budget (${section.length} <= 600)`);
  } finally {
    rmTmp(tmp);
  }
});

test('run: caps Part 2b anchors at job.size so post-PreCompact compact_boundary + reads never drop pre-compaction checks', async () => {
  const tmp = mkTmp();
  try {
    const stub = stubReader(tmp, 'I asked for tests.\n\nThe pre-compaction check failed.\n\nFix test_pre.py?\n\nState: new gap');
    const env = { ...host(tmp, { enabled: true }), CLAUDE_BIN: stub.bin };
    const transcript = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Fix #1598 and run pytest.', { origin: { kind: 'human' }, promptSource: 'typed' }),
      agent('2026-01-05T10:01:00.000Z', [
        say('Running pytest.'),
        { type: 'tool_use', id: 'pre1', name: 'Bash', input: { command: 'pytest tests/pre_compact.py' } },
      ]),
      {
        type: 'user',
        timestamp: '2026-01-05T10:02:00.000Z',
        message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'pre1', is_error: true, content: 'FAILED' }] },
      },
    ]);
    const planned = outsideRead.plan(payload(transcript, { cwd: tmp }), env);
    assert.ok(planned && planned.job && planned.job.size > 0);

    // Simulate automatic compaction completing and turn 1 issuing 3 quick Read calls before detached run() reads anchors.
    const postCompaction = [
      { type: 'system', subtype: 'compact_boundary', timestamp: '2026-01-05T10:03:00.000Z' },
      agent('2026-01-05T10:03:05.000Z', [
        { type: 'tool_use', id: 'r1', name: 'Read', input: { file_path: path.join(tmp, 'a.js') } },
        { type: 'tool_use', id: 'r2', name: 'Read', input: { file_path: path.join(tmp, 'b.js') } },
        { type: 'tool_use', id: 'r3', name: 'Read', input: { file_path: path.join(tmp, 'c.js') } },
      ]),
    ];
    fs.appendFileSync(transcript, postCompaction.map((r) => JSON.stringify(r)).join('\n') + '\n');

    await outsideRead.run(planned.job, env);
    const promptSent = fs.readFileSync(path.join(stub.dir, 'stdin.txt'), 'utf8');
    assert.ok(promptSent.includes('[tool-error] pytest tests/pre_compact.py'), 'pre-compaction failing check preserved across post-PreCompact boundary');
    assert.ok(!promptSent.includes('a.js'), 'post-compaction reads excluded by job.size cap');

    // Without maxBytes, compact-anchors must NOT bleed pre-boundary checks when the post-boundary window already has >=3 active files.
    const compactAnchors = require('../lib/compact-anchors');
    const uncapped = compactAnchors.extractTranscriptAnchors(transcript, tmp, env);
    assert.ok(uncapped && !uncapped.checks.some((c) => c.cmd === 'pytest tests/pre_compact.py'));
  } finally {
    rmTmp(tmp);
  }
});

test('buildAnchorsSection: preserves exact-fit lines, keeps newest recent_checks under tight budget, and filters skip paths & emails', () => {
  const tmp = mkTmp();
  try {
    const transcript = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Check alice@example.com secret-client/file.js', { origin: { kind: 'human' }, promptSource: 'typed' }),
      agent('2026-01-05T10:01:00.000Z', [
        { type: 'tool_use', id: 'c1', name: 'Bash', input: { command: 'pytest tests/oldest_pass.py' } },
        { type: 'tool_use', id: 'c2', name: 'Bash', input: { command: 'pytest tests/newest_fail.py' } },
        { type: 'tool_use', id: 'c3', name: 'Bash', input: { command: 'pytest secret-client/skip_me.py' } },
        { type: 'tool_use', id: 'c4', name: 'Read', input: { file_path: '/work/secret-client/hidden.js' } },
        { type: 'tool_use', id: 'c5', name: 'Read', input: { file_path: '/work/bob@example.com/notes.js' } },
      ]),
      {
        type: 'user',
        timestamp: '2026-01-05T10:02:00.000Z',
        message: {
          role: 'user',
          content: [
            { type: 'tool_result', tool_use_id: 'c1', is_error: false, content: 'ok' },
            { type: 'tool_result', tool_use_id: 'c2', is_error: true, content: 'fail' },
            { type: 'tool_result', tool_use_id: 'c3', is_error: false, content: 'ok' },
          ],
        },
      },
    ]);

    // Full budget: skip path removed and email redacted.
    const full = outsideRead.buildAnchorsSection(transcript, null, {}, { skip: ['secret-client'] });
    assert.ok(!full.includes('secret-client'), 'skip path filtered from checks and active_files');
    assert.ok(!full.includes('bob@example.com'), 'email redacted in anchors');
    assert.ok(full.includes('[address]'));

    // Exact-fit budget: header (97 chars) + checksLine + 2 trailing newlines must NOT drop the line.
    const headerLen = '# Part 2b. Mechanical workspace and check anchors (read-only facts from git and tool results)\n\n'.length;
    const onlyNewestLine = '- recent_checks (tool exit status only, not proof tests passed): +1 earlier; [tool-error] pytest tests/newest_fail.py';
    const exactBudget = headerLen + onlyNewestLine.length + 2;
    const tight = outsideRead.buildAnchorsSection(transcript, null, {}, { skip: ['secret-client'], anchorsBudget: exactBudget });
    assert.ok(tight.includes(onlyNewestLine), `expected exact-fit newest check line in:\n${tight}`);
    assert.ok(!tight.includes('oldest_pass.py'), 'older check dropped first so newest failure survives');
    assert.ok(tight.length <= exactBudget, `stayed within exact budget (${tight.length} <= ${exactBudget})`);
  } finally {
    rmTmp(tmp);
  }
});

test('caller-aware chains: detects caller family, passes stream-json + --thinking-display summarized + --effort, and fails over cleanly without cooldown.json', async () => {
  const tmp = mkTmp();
  try {
    // 1. classifyFamily and stream progress event classification
    assert.strictEqual(outsideRead.classifyFamily('claude-opus-5-6'), 'claude');
    assert.strictEqual(outsideRead.classifyFamily('opus'), 'claude');
    assert.strictEqual(outsideRead.classifyFamily('fable'), 'claude');
    assert.strictEqual(outsideRead.classifyFamily('claude-bccf-route-codex-pool-astra[1m]'), 'codex');
    assert.strictEqual(outsideRead.classifyFamily('claude-bccf-route-gemini-neon'), 'gemini');
    assert.strictEqual(outsideRead.classifyFamily('claude-bccf-route-grok-primary'), 'grok');
    assert.strictEqual(outsideRead.classifyFamily('claude-bccf-route-ai-gateway-chat[1m]'), 'unknown');

    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'stream_event', event: { type: 'ping' } }), false);
    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'system', subtype: 'init' }), false);
    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: '' } } }), false);
    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: 'analyzing' } } }), true);
    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'text_delta', text: 'hi' } } }), true);
    assert.strictEqual(outsideRead.isClaudeProgressEvent({ type: 'result', subtype: 'success' }), true);

    // Dynamic stub claude that logs argv/env and emits real stream-json NDJSON
    const callLog = path.join(tmp, 'calls.jsonl');
    const dynBin = path.join(tmp, 'dyn-claude');
    fs.writeFileSync(dynBin, `#!${process.execPath}
'use strict';
const fs = require('node:fs');
const args = process.argv.slice(2);
const mIdx = args.indexOf('--model');
const eIdx = args.indexOf('--effort');
const tdIdx = args.indexOf('--thinking-display');
const ofIdx = args.indexOf('--output-format');
const model = mIdx >= 0 ? args[mIdx + 1] : null;
const effort = eIdx >= 0 ? args[eIdx + 1] : null;
fs.appendFileSync(${JSON.stringify(callLog)}, JSON.stringify({
  model,
  effort,
  thinkingDisplay: tdIdx >= 0 ? args[tdIdx + 1] : null,
  outputFormat: ofIdx >= 0 ? args[ofIdx + 1] : null,
  maxRetries: process.env.CLAUDE_CODE_MAX_RETRIES || null,
}) + '\\n');
const mode = process.env.STUB_MODE || 'fail-first';
if (mode === 'fail-first' && model === 'claude-bccf-route-codex-pool-astra[1m]') {
  process.stderr.write('503 account_capacity_exhausted');
  process.exit(1);
}
if (mode === 'safeguard-first' && model === 'opus') {
  process.stdout.write(JSON.stringify({
    type: 'result',
    subtype: 'success',
    is_error: true,
    result: "API Error: claude-opus-5-6's safeguards flagged this message (https://www.anthropic.com/legal/aup).",
    usage: { input_tokens: 100, output_tokens: 0 },
    modelUsage: { 'claude-opus-5-6': { inputTokens: 100, outputTokens: 0 } },
  }) + '\\n');
  process.exit(0);
}
if (mode === 'subtype-fail' && model === 'fable') {
  process.stdout.write(JSON.stringify({ type: 'result', subtype: 'error_max_turns', is_error: false, result: 'Reached max turns' }) + '\\n');
  process.exit(0);
}
process.stdout.write(JSON.stringify({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: 'thinking...' } } }) + '\\n');
process.stdout.write(JSON.stringify({
  type: 'result',
  subtype: 'success',
  is_error: false,
  result: 'I asked for clean failover.\\n\\nYou switched cleanly to ' + model + '.\\n\\non course\\nState: on course',
  usage: { input_tokens: 500, output_tokens: 80 },
  modelUsage: { [model || 'default']: { inputTokens: 500, outputTokens: 80 } },
}) + '\\n');
process.exit(0);
`, { mode: 0o755 });

    const chainConfig = {
      enabled: true,
      model: 'claude-bccf-route-codex-pool-astra[1m]',
      chains: {
        claude: [
          { model: 'claude-bccf-route-codex-pool-astra[1m]', effort: 'xhigh' },
          { model: 'fable', effort: 'high' },
          { model: 'opus', effort: 'xhigh' },
        ],
        codex: [
          { model: 'opus', effort: 'xhigh' },
          { model: 'fable', effort: 'high' },
        ],
      },
    };
    const baseEnv = { ...host(tmp, chainConfig), CLAUDE_BIN: dynBin };

    // 2. Claude-caller transcript: rung 1 (astra) fails 503 -> fails over to rung 2 (fable --effort high), writes NO cooldown.json
    const claudeTr = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Build the feature.'),
      { type: 'assistant', timestamp: '2026-01-05T10:01:00.000Z', message: { role: 'assistant', model: 'claude-opus-5-6', content: [say('Working on it.')] } },
      { type: 'assistant', timestamp: '2026-01-05T10:02:00.000Z', message: { role: 'assistant', model: '<synthetic>', content: [say('Noise.')] } },
    ], '11111111-1111-2222-3333-444444444444.jsonl');

    const env1 = { ...baseEnv, STUB_MODE: 'fail-first' };
    const plan1 = outsideRead.plan(payload(claudeTr, { cwd: tmp, session_id: '11111111-1111-2222-3333-444444444444' }), env1);
    await outsideRead.run(plan1.job, env1);

    const note1 = fs.readFileSync(plan1.job.note, 'utf8');
    assert.ok(note1.includes('You switched cleanly to fable.'), `expected failover note from fable, got:\n${note1}`);
    assert.strictEqual(fs.existsSync(path.join(outsideRead.stateDir(env1), 'cooldown.json')), false, 'no duplicate cooldown.json state file written');

    const calls1 = fs.readFileSync(callLog, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.deepStrictEqual(calls1, [
      { model: 'claude-bccf-route-codex-pool-astra[1m]', effort: 'xhigh', thinkingDisplay: 'summarized', outputFormat: 'stream-json', maxRetries: '1' },
      { model: 'fable', effort: 'high', thinkingDisplay: 'summarized', outputFormat: 'stream-json', maxRetries: '1' },
    ]);

    const logLines1 = fs.readFileSync(path.join(outsideRead.stateDir(env1), 'reads.log'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    const done1 = logLines1.filter((e) => e.outcome === 'written').pop();
    assert.strictEqual(done1.caller_model, 'claude-opus-5-6');
    assert.strictEqual(done1.caller_family, 'claude');
    assert.strictEqual(done1.requested_model, 'fable');
    assert.strictEqual(done1.effort, 'high');
    assert.strictEqual(done1.attempts.length, 2);
    assert.strictEqual(done1.attempts[0].ok, false);
    assert.strictEqual(done1.attempts[1].ok, true);

    // 3. Next session still starts at rung 1 (no sticky local blackout) and succeeds immediately when rung 1 is healthy
    fs.writeFileSync(callLog, '');
    const claudeTr2 = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Second session.'),
      { type: 'assistant', timestamp: '2026-01-05T10:01:00.000Z', message: { role: 'assistant', model: 'claude-opus-5-6', content: [say('Still going.')] } },
    ], '22222222-1111-2222-3333-444444444444.jsonl');
    const plan2 = outsideRead.plan(payload(claudeTr2, { cwd: tmp, session_id: '22222222-1111-2222-3333-444444444444' }), { ...baseEnv, STUB_MODE: 'ok' });
    await outsideRead.run(plan2.job, { ...baseEnv, STUB_MODE: 'ok' });
    const calls2 = fs.readFileSync(callLog, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.strictEqual(calls2.length, 1);
    assert.strictEqual(calls2[0].model, 'claude-bccf-route-codex-pool-astra[1m]');

    // 4. Codex-caller transcript: picks chains.codex (opus -> fable), safeguard refusal fails over immediately
    fs.writeFileSync(callLog, '');
    const codexTr = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Check Ramsey bound.'),
      { type: 'assistant', timestamp: '2026-01-05T10:01:00.000Z', message: { role: 'assistant', model: 'gpt-6.3-astra', content: [say('Running verifier.')] } },
    ], '33333333-1111-2222-3333-444444444444.jsonl');
    const env3 = { ...baseEnv, STUB_MODE: 'safeguard-first' };
    const plan3 = outsideRead.plan(payload(codexTr, { cwd: tmp, session_id: '33333333-1111-2222-3333-444444444444' }), env3);
    await outsideRead.run(plan3.job, env3);
    const calls3 = fs.readFileSync(callLog, 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    assert.deepStrictEqual(calls3.map((c) => c.model), ['opus', 'fable']);

    // 5. Non-success subtype (is_error: false, subtype: error_max_turns) fails over cleanly
    fs.writeFileSync(callLog, '');
    const env4 = { ...baseEnv, STUB_MODE: 'subtype-fail' };
    const claudeTr3 = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Subtype fail test.'),
      { type: 'assistant', timestamp: '2026-01-05T10:01:00.000Z', message: { role: 'assistant', model: 'claude-opus-5-6', content: [say('Checking.')] } },
    ], '44444444-1111-2222-3333-444444444444.jsonl');
    const subtypeCfg = { ...chainConfig, chains: { claude: [{ model: 'fable', effort: 'high' }, { model: 'opus', effort: 'xhigh' }] } };
    const subEnv = { ...host(tmp, subtypeCfg), CLAUDE_BIN: dynBin, STUB_MODE: 'subtype-fail' };
    const plan4 = outsideRead.plan(payload(claudeTr3, { cwd: tmp, session_id: '44444444-1111-2222-3333-444444444444' }), subEnv);
    await outsideRead.run(plan4.job, subEnv);
    assert.match(fs.readFileSync(plan4.job.note, 'utf8'), /You switched cleanly to opus/);
  } finally {
    rmTmp(tmp);
  }
});

test('hook + native parity + stream stall watchdog: active streaming outlives stall_timeout_ms while ping-only hangs stall and fail over', async () => {
  const tmp = mkTmp();
  try {
    const mixedConfig = {
      enabled: true,
      model: 'opus',
      effort: 'high',
      stall_timeout_ms: 999999,
      models: ['opus', { model: 'sonnet', effort: 'minimal' }],
      chains: {
        claude: [
          'claude-bccf-route-codex-pool-astra[1m]',
          { model: 'fable', effort: 'high' },
          { model: 'opus' },
        ],
        default: ['opus'],
      },
    };
    const stub = stubReader(tmp, 'mixed chains worked cleanly?');
    const env = { ...host(tmp, mixedConfig), CLAUDE_BIN: stub.bin };
    // 1. Exercise full PreCompact hook (compiled hov-hooks under run-native-hook-suites.mjs)
    const tr = writeTranscript(tmp, [
      human('2026-01-05T10:00:00.000Z', 'Verify native hook with mixed chains.'),
      { type: 'assistant', timestamp: '2026-01-05T10:01:00.000Z', message: { role: 'assistant', model: 'claude-opus-5-6', content: [say('Checking.')] } },
    ], '55555555-1111-2222-3333-444444444444.jsonl');
    const hookRes = await runHook(HOOK, payload(tr, { session_id: '55555555-1111-2222-3333-444444444444' }), { env });
    assert.strictEqual(hookRes.code, 0);
    const noteMatch = hookRes.stdout.match(/open the file (\S+\.md) and answer the question in it/);
    assert.ok(noteMatch, `PreCompact hook must emit outside-read line with mixed chains config:\n${hookRes.stdout}`);
    assert.ok(await waitFor(noteMatch[1], 15_000), 'detached reader wrote note');

    // 2. Verify loadConfig normalization: minimal rejected, stall_timeout_ms clamped, string rung inherits top-level effort
    const cfg = outsideRead.loadConfig(env);
    assert.strictEqual(outsideRead.parseEffort('minimal'), '');
    assert.strictEqual(cfg.stallTimeoutMs, 420_000);
    assert.strictEqual(cfg.chains.claude[0].effort, 'high');
    assert.strictEqual(cfg.models[1].effort, 'high', 'invalid minimal effort falls back to top-level high');

    // 3. Stream-progress stall watchdog:
    //    - Active streaming (thinking_delta every 80ms for 480ms) with stall_timeout_ms=220 MUST FINISH ON RUNG 1!
    //    - Ping-only silence (ping every 80ms, no real deltas) with stall_timeout_ms=220 MUST STALL AND FAIL OVER TO RUNG 2!
    const streamLog = path.join(tmp, 'stream-calls.jsonl');
    const streamBin = path.join(tmp, 'stream-claude');
    fs.writeFileSync(streamBin, `#!${process.execPath}
'use strict';
const fs = require('node:fs');
const args = process.argv.slice(2);
const model = args[args.indexOf('--model') + 1] || '';
fs.appendFileSync(${JSON.stringify(streamLog)}, model + '\\n');
const mode = process.env.STREAM_MODE || '';
if (mode === 'active-slow' && model === 'm-primary') {
  let ticks = 0;
  const iv = setInterval(() => {
    ticks += 1;
    process.stdout.write(JSON.stringify({
      type: 'stream_event',
      event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: 'step ' + ticks } },
    }) + '\\n');
    if (ticks >= 6) {
      clearInterval(iv);
      process.stdout.write(JSON.stringify({
        type: 'result',
        subtype: 'success',
        is_error: false,
        result: 'I asked for patience.\\n\\nFinished on slow healthy m-primary.\\n\\non course\\nState: on course',
        usage: { input_tokens: 100, output_tokens: 20 },
        modelUsage: { 'm-primary': { inputTokens: 100, outputTokens: 20 } },
      }) + '\\n');
      process.exit(0);
    }
  }, 80);
  return;
}
if (mode === 'ping-stall' && model === 'm-primary') {
  // Emit only keepalive pings + empty thinking_delta (zero real progress) -> must stall-kill!
  setInterval(() => {
    process.stdout.write(JSON.stringify({ type: 'stream_event', event: { type: 'ping' } }) + '\\n');
    process.stdout.write(JSON.stringify({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: '' } } }) + '\\n');
  }, 80);
  return;
}
process.stdout.write(JSON.stringify({
  type: 'result',
  subtype: 'success',
  is_error: false,
  result: 'I asked for failover.\\n\\nRecovered on ' + model + '.\\n\\non course\\nState: on course',
  usage: { input_tokens: 100, output_tokens: 20 },
  modelUsage: { [model]: { inputTokens: 100, outputTokens: 20 } },
}) + '\\n');
process.exit(0);
`, { mode: 0o755 });

    const streamCfg = {
      enabled: true,
      stall_timeout_ms: 220,
      chains: {
        default: [
          { model: 'm-primary', effort: 'xhigh' },
          { model: 'm-backup', effort: 'high' },
        ],
      },
    };
    const activeEnv = {
      ...host(tmp, streamCfg),
      CLAUDE_BIN: streamBin,
      STREAM_MODE: 'active-slow',
      CLAUDE_OUTSIDE_READ_TIMEOUT_MS: '3000',
    };
    const trActive = writeTranscript(tmp, [human('2026-01-05T10:00:00.000Z', 'Slow healthy stream.')], '66666666-1111-2222-3333-444444444444.jsonl');
    const pActive = outsideRead.plan(payload(trActive, { cwd: tmp, session_id: '66666666-1111-2222-3333-444444444444' }), activeEnv);
    await outsideRead.run(pActive.job, activeEnv);
    const activeCalls = fs.readFileSync(streamLog, 'utf8').trim().split('\n');
    assert.deepStrictEqual(activeCalls, ['m-primary'], 'active slow streaming outlives stall_timeout_ms without wasting tokens on rung 2');
    assert.match(fs.readFileSync(pActive.job.note, 'utf8'), /Finished on slow healthy m-primary/);

    // Ping-only hang MUST stall-kill m-primary at ~220ms and fail over cleanly to m-backup
    fs.writeFileSync(streamLog, '');
    const stallEnv = {
      ...host(tmp, streamCfg),
      CLAUDE_BIN: streamBin,
      STREAM_MODE: 'ping-stall',
      CLAUDE_OUTSIDE_READ_TIMEOUT_MS: '3000',
    };
    const trStall = writeTranscript(tmp, [human('2026-01-05T10:00:00.000Z', 'Ping-only hang.')], '77777777-1111-2222-3333-444444444444.jsonl');
    const pStall = outsideRead.plan(payload(trStall, { cwd: tmp, session_id: '77777777-1111-2222-3333-444444444444' }), stallEnv);
    await outsideRead.run(pStall.job, stallEnv);
    const stallCalls = fs.readFileSync(streamLog, 'utf8').trim().split('\n');
    assert.deepStrictEqual(stallCalls, ['m-primary', 'm-backup'], 'ping-only hung stream stalls and fails over to m-backup');
    assert.match(fs.readFileSync(pStall.job.note, 'utf8'), /Recovered on m-backup/);
    const stallLog = fs.readFileSync(path.join(outsideRead.stateDir(stallEnv), 'reads.log'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    const stallEntry = stallLog.filter((e) => e.session === '77777777-1111-2222-3333-444444444444' && e.outcome === 'written').pop();
    assert.match(stallEntry.attempts[0].reason, /stalled with no progress/);

    // 4. Chunk-split multi-byte UTF-8 (—, →), errors[] fallback without result, system/init-only output, and legacy config keys ignored
    assert.strictEqual(outsideRead.parseClaudeOutput('{"type":"system","subtype":"init"}\n'), null);
    const legacyEnv = host(tmp, {
      enabled: true,
      cooldown_seconds: 600,
      rung_timeout_ms: 75000,
      chains: { default: [{ model: 'opus', effort: 'xhigh', timeout_ms: 60000 }] },
    });
    const legacyCfg = outsideRead.loadConfig(legacyEnv);
    assert.strictEqual(legacyCfg.chains.default[0].model, 'opus');
    assert.strictEqual(legacyCfg.chains.default[0].effort, 'xhigh');

    const utf8Bin = path.join(tmp, 'utf8-claude');
    fs.writeFileSync(utf8Bin, `#!${process.execPath}
'use strict';
if (process.env.UTF8_MODE === 'errors-only') {
  process.stdout.write(JSON.stringify({ type: 'result', subtype: 'error_during_execution', is_error: true, errors: ['HTTP 503 capacity exhausted'] }) + '\\n');
  process.exit(1);
}
const payload = Buffer.from(JSON.stringify({
  type: 'result',
  subtype: 'success',
  is_error: false,
  result: 'I asked for UTF-8 — arrow → clean.\\n\\nDone.\\n\\non course\\nState: on course',
  usage: { input_tokens: 50, output_tokens: 10 },
  modelUsage: { opus: { inputTokens: 50, outputTokens: 10 } },
}) + '\\n', 'utf8');
const cut = payload.indexOf(Buffer.from('—', 'utf8')) + 1;
process.stdout.write(payload.subarray(0, cut));
setTimeout(() => {
  process.stdout.write(payload.subarray(cut));
  process.exit(0);
}, 20);
`, { mode: 0o755 });

    const utf8Env = { ...host(tmp, { enabled: true, model: 'opus' }), CLAUDE_BIN: utf8Bin, CLAUDE_CODE_MAX_RETRIES: '20' };
    const trUtf8 = writeTranscript(tmp, [human('2026-01-05T10:00:00.000Z', 'UTF-8 chunk test.')], '88888888-1111-2222-3333-444444444444.jsonl');
    const pUtf8 = outsideRead.plan(payload(trUtf8, { cwd: tmp, session_id: '88888888-1111-2222-3333-444444444444' }), utf8Env);
    await outsideRead.run(pUtf8.job, utf8Env);
    const utf8Note = fs.readFileSync(pUtf8.job.note, 'utf8');
    assert.ok(utf8Note.includes('UTF-8 — arrow → clean.'), `multi-byte UTF-8 must survive chunk split cleanly:\n${utf8Note}`);
    assert.ok(!utf8Note.includes('\uFFFD'), 'no replacement char corruption');

    const errOnlyEnv = { ...host(tmp, { enabled: true, model: 'opus' }), CLAUDE_BIN: utf8Bin, UTF8_MODE: 'errors-only' };
    const trErr = writeTranscript(tmp, [human('2026-01-05T10:00:00.000Z', 'Errors array test.')], '99999999-1111-2222-3333-444444444444.jsonl');
    const pErr = outsideRead.plan(payload(trErr, { cwd: tmp, session_id: '99999999-1111-2222-3333-444444444444' }), errOnlyEnv);
    await outsideRead.run(pErr.job, errOnlyEnv);
    const errLog = fs.readFileSync(path.join(outsideRead.stateDir(errOnlyEnv), 'reads.log'), 'utf8').trim().split('\n').map((l) => JSON.parse(l));
    const errEntry = errLog.filter((e) => e.session === '99999999-1111-2222-3333-444444444444' && e.outcome === 'failed').pop();
    assert.match(errEntry.reason, /HTTP 503 capacity exhausted/);
  } finally {
    rmTmp(tmp);
  }
});
