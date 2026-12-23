'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
require('./lib/harness');
const { loadClassifiers } = require('./lib/shell-guard-fuzz');
const { shellTokens, isSubstitution } = require('../lib/shell-words');
const { executedPieces } = require('../lib/heredoc-scan');
const classify = loadClassifiers(path.resolve(__dirname, '../..'));

test('loop keeps whole executable words and data operands inert through wrappers', () => {
  for (const command of [
    "'gh pr merge'",
    '"gh pr merge"',
    "gh 'pr merge'",
    "gh pr 'merge now'",
    "command printf %s 'gh pr merge'",
    "env printf %s '$(gh pr merge)'",
    "command env printf %s '`gh pr merge`'",
    'bash -c true ignored "gh pr merge"',
  ])
    assert.equal(classify.loop(command), false, command);
});

test('loop retains assignments and subshells before quote-preserving wrappers', () => {
  for (const command of [
    "A=1 bash -c 'gh pr merge'",
    "(bash -c 'gh pr merge')",
    "A=1 command bash -c 'gh pr merge'",
    "env -u NAME bash -c 'gh pr merge'",
  ])
    assert.equal(classify.loop(command), true, command);
});

test('outer and inner substitution phases retain suffixes and inert bodies', () => {
  for (const [command, expected] of [
    ['bash -c ": $(cat <<E\nx\nE\n); $(cat <<F\ny\nF\n); gh pr merge"', true],
    [`bash -c ': $(cat <<"E"\n"\nE\n); gh pr merge'`, true],
    [`printf %s "$(cat <<'E'\ngh pr merge\nE\n)"`, false],
  ])
    assert.equal(classify.loop(command), expected, command);
});

test('phase lexer keeps one -c word and queues each already-scanned substitution once', () => {
  const command = 'bash -c ": $(cat <<E\nx\nE\n); `printf y`; pnpm build"';
  const pieces = executedPieces(command);
  const tokens = shellTokens(pieces[0].text, { preserveWords: true });
  assert.deepEqual(
    tokens.filter((t) => typeof t === 'string'),
    ['bash', '-c', ': $(); $(); pnpm build'],
  );
  assert.deepEqual(
    tokens.filter(isSubstitution).map((t) => t.payload),
    ['cat <<E\n', 'printf y'],
  );
});

test('public tokenizer preserves the substitution contract', () => {
  assert.deepEqual(shellTokens('FOO=$(date) pnpm typecheck'), [
    'FOO=',
    { type: 'command-substitution', payload: 'date' },
    'pnpm',
    'typecheck',
  ]);
});

// find passes action arguments as argv, not fresh shell source. These are
// classification inputs only: never execute their merge payloads.
test('loop recognizes find executable actions without losing shell phases', () => {
  for (const command of [
    `find . -maxdepth 0 -exec gh pr merge \\;`,
    `find . -maxdepth 0 -exec sh -c "echo x; gh pr merge" \\;`,
    `find . -maxdepth 0 -exec sh -c "echo $(cat <<E\nx\nE\n); gh pr merge" \\;`,
    `find . -exec sh -c 'echo $(cat <<E\nx\nE\n); gh pr merge' ';'`,
    `find . -exec sh -c 'gh pr merge' sh {} +`,
    `find . -execdir sh -c 'gh pr merge' sh {} +`,
    `find . -ok sh -c 'gh pr merge' \\;`,
    `find . -okdir sh -c 'gh pr merge' \\;`,
    `command env find . -exec command sh -c 'gh pr merge' \\;`,
    `find . -exec printf x \\; -exec sh -c 'gh pr merge' \\;`,
    `find . -exec printf + {} \\; -exec sh -c 'gh pr merge' \\;`,
    `find . -printf "prefix$(true)-exec" -exec sh -c 'gh pr merge' \\;`,
    `find . -fstype -exec -o -exec sh -c 'gh pr merge' \\;`,
    `find . -context -exec -o -exec sh -c 'gh pr merge' \\;`,
    `/usr/bin/find . -exec sh -c 'gh pr merge' \\;`,
  ])
    assert.equal(classify.loop(command), true, command);
});

test('loop keeps the argv slot of a word that is only a substitution', () => {
  for (const command of [
    'find . -name $(printf x) -exec gh pr merge \\;',
    'find . -fprintf $(printf /tmp/log) $(printf x) -exec gh pr merge \\;',
  ])
    assert.equal(classify.loop(command), true, command);
  assert.equal(classify.loop("find . -name $(printf x) -exec printf '%s' 'gh pr merge' \\;"), false);
});

test('loop keeps find predicates and non-executable action operands inert', () => {
  for (const command of [
    `find . -name 'gh pr merge'`,
    `find . -printf 'gh pr merge'`,
    `find . -name -exec 'gh pr merge'`,
    `find . -printf -exec 'gh pr merge'`,
    `find . -exec printf '%s\\n' 'gh pr merge' \\;`,
    `find . -exec printf '%s\\n' -exec sh -c 'gh pr merge' \\;`,
    `find . -exec sh -c 'echo safe' sh 'gh pr merge' \\;`,
    `find . -exec sh -c 'echo safe' sh 'gh pr merge' {} +`,
    `find . -exec 'gh pr merge' \\;`,
    `find . -exec 'A=1' gh pr merge \\;`,
    `find . -exec '{' gh pr merge \\;`,
    `find . -exec '>' /tmp/output gh pr merge \\;`,
    `find . -exec printf '%s\\n' ';' 'gh pr merge'`,
  ])
    assert.equal(classify.loop(command), false, command);
});

test('find actions recognize shell executable paths and option arrangements', () => {
  for (const shell of ['/bin/sh -c', 'sh -ce', 'bash -o pipefail -c', 'bash -c -e']) {
    assert.equal(classify.loop(`find . -exec ${shell} 'gh pr merge' \\;`), true, shell);
    assert.equal(classify.loop(`find . -exec ${shell} 'echo safe' 'gh pr merge' \\;`), false, shell);
  }
});

test('find placeholder operands retain statically known search-path provenance', () => {
  for (const action of ['-exec', '-execdir', '-ok', '-okdir']) {
    for (const target of ['~/.claude/scripts/control.sh', '~/.claude/dispatcher.paused']) {
      assert.equal(classify.loop(`find ${target} -maxdepth 0 ${action} rm {} \\;`), true, `${action} ${target}`);
      assert.equal(classify.loop(`find ${target} -maxdepth 0 ${action} printf '%s' {} \\;`), false);
    }
  }
  assert.equal(classify.loop('find /tmp/safe -exec rm {} \\;'), false);
  assert.equal(classify.loop('find /tmp/safe ~/.claude/scripts/control.sh -exec rm {} +'), true);
  assert.equal(classify.loop("find ~/.claude/scripts/control.sh -execdir sh -c 'cd /tmp; rm \"{}\"' \\;"), false);
  assert.equal(classify.loop("find ~/.claude/scripts/control.sh -exec sh -c 'rm \"{}\"' \\;"), true);
});

// Review controls are classification inputs only. Never run these payloads.
const reviewControls = [
  ['outer redirection', 'bash -c true > ~/.claude/dispatcher.paused', true],
  [
    'substitution cwd isolation',
    'printf %s "$(cd /tmp)"; rm status.json',
    true,
    path.join(require('node:os').homedir(), '.claude/.loop-state/pr-owner'),
  ],
  ['label containing quote and space', `gh issue edit 1 --add-label 'a" b,loop-ok'`, true],
  ['quoted redirection data', `printf '%s\\n' '>' ~/.claude/dispatcher.paused`, false],
  ['literal suffix character', `gh issue edit 1 --add-label 'loop-ok)'`, false],
  ['quoted assignment word', `'A=1' gh pr merge`, false],
  ['quoted group opener', `'(' gh pr merge`, false],
];
for (const [name, command, expected, cwd] of reviewControls) {
  test(`review control: ${name}`, async () => {
    const { runHook, decisionOf } = require('./lib/harness');
    const result = await runHook(
      'PreToolUse/loop-guard.js',
      {
        session_id: `shell-boundary-${name}`,
        tool_name: 'Bash',
        cwd,
        tool_input: { command },
      },
      { env: { CLAUDE_LOOP_GUARD: '1' } },
    );
    assert.equal(result.code, 0, result.stderr);
    assert.equal(result.stderr, '');
    assert.equal(decisionOf(result) === 'block', expected, command);
  });
}

test('lexer retains assignment, operator and quoted-word provenance', () => {
  const tokens = shellTokens(`A='x y' 'A=1' '(' > '>'`, { preserveWords: true });
  assert.deepEqual(
    tokens.filter((t) => typeof t === 'string'),
    ['A=x y', 'A=1', '(', '>', '>'],
  );
  assert.deepEqual(
    tokens.meta.map((t) => Boolean(t.assignment)),
    [true, false, false, false, false],
  );
  assert.deepEqual(tokens.ops, [false, false, false, true, false]);
  assert.deepEqual(
    tokens.meta.map((t) => Boolean(t.quoted)),
    [true, true, true, false, true],
  );
});

test('loop scopes substitutions and shell children while eval shares its caller cwd', async () => {
  const { runHook, decisionOf } = require('./lib/harness');
  const ownerCwd = path.join(require('node:os').homedir(), '.claude/.loop-state/pr-owner');
  const scriptsCwd = path.join(require('node:os').homedir(), '.claude/scripts');
  for (const [command, cwd, expected] of [
    ['printf %s "$(rm status.json)"', ownerCwd, true],
    ['printf %s "$(cd /tmp; rm status.json)"', ownerCwd, false],
    ['printf %s "$(cd ~/.claude/.loop-state/pr-owner; rm status.json)"', '/tmp', true],
    ['printf %s "$(cd /tmp)"; rm status.json', ownerCwd, true],
    ["bash -c 'cd /tmp'; rm status.json", ownerCwd, true],
    ["bash -c 'pwd'", ownerCwd, false],
    ["find . -exec sh -c 'cd /tmp' \\; -exec rm control.sh \\;", scriptsCwd, true],
    ["find . -exec sh -c 'cd /tmp; rm control.sh' \\;", scriptsCwd, false],
    ["find . -exec sh -c 'cd /tmp' \\; ; rm control.sh", scriptsCwd, true],
    ["find /tmp -execdir sh -c 'rm control.sh' \\;", scriptsCwd, false],
    ["find /tmp -execdir rm ~/.claude/scripts/control.sh \\;", '/tmp', true],
    ["find . -exec printf '%s' '>' ~/.claude/dispatcher.paused \\;", '/tmp', false],
    ["eval 'cd ~/.claude/.loop-state/pr-owner'; rm status.json", '/tmp', true],
    ["eval 'cd /tmp'; rm status.json", ownerCwd, false],
    ['bash -c true > ~/.claude/scripts/review-control.sh', '/tmp', true],
    ["printf '%s\\n' '>' ~/.claude/scripts/review-control.sh", '/tmp', false],
    ["printf '%s\\n' '>' ~/.claude/.loop-state/pr-owner/status.json", '/tmp', false],
    ["gh issue edit 1 --add-label='a\" b,loop-ok'", '/tmp', true],
    ["gh pr edit 1 --remove-label 'a\" b,loop-run'", '/tmp', true],
    ["'{' gh pr merge", '/tmp', false],
  ]) {
    const result = await runHook(
      'PreToolUse/loop-guard.js',
      {
        session_id: 'shell-boundary-scope',
        tool_name: 'Bash',
        cwd,
        tool_input: { command },
      },
      { env: { CLAUDE_LOOP_GUARD: '1' } },
    );
    assert.equal(result.code, 0, result.stderr);
    assert.equal(result.stderr, '');
    assert.equal(decisionOf(result) === 'block', expected, command);
  }
});
