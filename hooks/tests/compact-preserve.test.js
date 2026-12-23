'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { runHook } = require('./lib/harness');

const HOOK = 'PreCompact/compact-preserve.js';

// The whole contract: exit 0 always (exit 2 would BLOCK compaction — for a
// reactive compact that fails the user's request outright), and stdout is
// either empty or the preserve-list.
function assertEmits(res) {
  assert.strictEqual(res.code, 0, `expected exit 0, got ${res.code}; stderr: ${res.stderr}`);
  assert.match(res.stdout, /Preserve these in the summary/);
  assert.match(res.stdout, /verification ledger/i);
}

function assertSilent(res) {
  assert.strictEqual(res.code, 0, `expected exit 0, got ${res.code}; stderr: ${res.stderr}`);
  assert.strictEqual(res.stdout, '', 'expected no output');
}

test('auto trigger: emits preserve-list', async () => {
  assertEmits(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'auto',
      custom_instructions: '',
    })
  );
});

// Items 1 to 5 are pinned word for word. Item 6 was added beside them, and a
// reworded item 2 would change what a summary files as the user's.
test('the list: items 1 to 5 as they were, item 6 keeps the session\'s own decisions apart', async () => {
  const res = await runHook(HOOK, { hook_event_name: 'PreCompact', trigger: 'auto', custom_instructions: '' });
  const lines = res.stdout.trimEnd().split('\n');
  assert.deepStrictEqual(lines.slice(0, 6), [
    'Preserve these in the summary, verbatim where present in the conversation:',
    '1. Work tracking: repo, branch, worktree path, PR/issue numbers with their current review/CI state, and any uncommitted or unpushed work.',
    "2. The user's explicit instructions, approvals, and constraints still in force — quoted, not paraphrased.",
    '3. The verification ledger: claims verified (command run + observed outcome) vs claims still unverified. Never restate an unverified claim as fact.',
    '4. Exact file paths and file:line references central to the task, and resolved locations (credentials, configs, endpoints) that were looked up.',
    '5. The immediate next action that was planned or in progress when compaction hit.',
  ]);
  assert.strictEqual(lines.length, 7, 'one line per item, so the outside-read line stays the last line');
  const six = lines[6];
  assert.match(six, /^6\. Your own earlier decisions, limits and rulings, listed apart under the heading "/);
  // The summarizer is the only reader of this text: what the next window must
  // be told is in the heading the summary is asked to write.
  assert.ok(
    six.includes('"Set by this session, not by the user. Open to change: re-check each against the user\'s goal before relying on it."'),
    `the heading is spelled out in full: ${six}`
  );
  // What goes where: the user's words and what the user approved, a named rule
  // or refusal, everything else. Without the approval clause a plan the user
  // had approved was filed as open to change. With it, real summaries still
  // filed choices approved by a blanket "proceed" under the heading, so the
  // sentence after it closes that reading.
  assert.match(six, /Only two things go under item 2: the user's own words, and a plan or choice of yours the user approved, next to the words that approved it\. Nothing the user instructed or approved goes under the heading, even when the approval was a blanket "proceed"\. A project rule or a tool's refusal is named as that;/);
  assert.match(six, /any other limit on the work \(yours, a helper's, a reviewer's, an outside note's\) goes here\./);
  // A self-set resource limit carried with no measurement read as a standing
  // rule in later windows, so it rides only beside the job's own figure.
  assert.match(six, /goes here\. A limit on resources \(memory, cores, disk, time, money\) goes here only beside the figure measured from the job itself that set it \(its peak memory, its run time\), never the machine's free space at the time; a limit with no such figure is dropped\. A caution/);
  // Without this sentence the line would mark safety cautions as open to change.
  assert.match(six, /A caution about a destructive, irreversible or outward-facing step, or about a secret, keeps its force whoever wrote it: mark it "caution, in force"\.$/);
});

test('manual trigger with user instructions: silent (user focus wins)', async () => {
  assertSilent(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: 'focus on the auth bug fix',
    })
  );
});

// The idle-compact mod's compaction has the same shape as `/compact <focus>`:
// trigger "manual" with custom text. Build that text from the vendored source,
// so a re-vendor that rewords the instructions fails here.
function idleCompactInstructions() {
  const source = fs.readFileSync(
    path.join(__dirname, '..', '..', 'mods', 'idle-compact', 'hooks', 'register.ts'),
    'utf8'
  );
  const at = source.indexOf('const instructions = (at: string, idleMin: number) =>');
  assert.notStrictEqual(at, -1, 'register.ts no longer defines instructions(at, idleMin)');
  const end = source.indexOf('\n\n', at);
  const pieces = [];
  // The body is one template literal followed by plain string literals.
  for (const m of source.slice(at, end).matchAll(/`([^`]*)`|'([^']*)'/g)) {
    pieces.push(m[1] !== undefined ? m[1] : m[2]);
  }
  assert.ok(pieces.length >= 2, `expected the instruction literals, found ${pieces.length}`);
  const text = pieces.join('').replace('${at}', '17:36').replace('${idleMin}', '50');
  assert.doesNotMatch(text, /\$\{/, 'an unfilled placeholder is left in the instructions');
  return text;
}

test('idle-compact mod instructions (manual, custom text): emits preserve-list', async () => {
  const instructions = idleCompactInstructions();
  // What the mod sends, as its own source builds it.
  assert.match(instructions, /^This compaction ran automatically at 17:36, after 50 minutes idle/);
  assertEmits(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: instructions,
    })
  );
});

test('a user focus that only mentions an automatic compaction: still silent', async () => {
  assertSilent(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: 'keep the part where this compaction ran automatically at night',
    })
  );
});

test('manual trigger with empty instructions: emits preserve-list', async () => {
  assertEmits(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: '',
    })
  );
});

test('manual trigger with null instructions (schema allows null): emits', async () => {
  assertEmits(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: null,
    })
  );
});

test('whitespace-only manual instructions count as empty: emits', async () => {
  assertEmits(
    await runHook(HOOK, {
      hook_event_name: 'PreCompact',
      trigger: 'manual',
      custom_instructions: '   \n ',
    })
  );
});

test('malformed stdin: still exits 0 and emits (never blocks, never errors)', async () => {
  assertEmits(await runHook(HOOK, 'this is not json {'));
});

test('empty stdin: still exits 0 and emits', async () => {
  assertEmits(await runHook(HOOK, ''));
});

test('never exits 2 under any input shape', async () => {
  const shapes = [
    { hook_event_name: 'PreCompact' },
    { trigger: 42, custom_instructions: { nested: true } },
    '[]',
    'null',
  ];
  for (const s of shapes) {
    const res = await runHook(HOOK, s);
    assert.strictEqual(res.code, 0, `input ${JSON.stringify(s)} exited ${res.code}`);
  }
});
