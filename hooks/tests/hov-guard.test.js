'use strict';
/**
 * hov-guard's command layer, hook side: the switch, which commands reach the checker,
 * and what happens when the checker cannot answer. The judgment itself is the Go
 * `decide` mode's (tools/hov-guard/redirects/decide_test.go), so every checker here is
 * a stand-in script that gives one fixed answer. No command in this file is ever run.
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const {
  runHook, spawnNode, decisionOf, reasonOf, assertPreToolUseDeny, assertQuietPassThrough, mkTmp, rmTmp,
} = require('./lib/harness');
const hovGuard = require('../PreToolUse/hov-guard.js');

const HOOK = 'PreToolUse/hov-guard.js';
const ON = { HOV_GUARD_COMMANDS: 'on' };

const bash = (command, over = {}) => ({
  hook_event_name: 'PreToolUse',
  tool_name: 'Bash',
  cwd: '/home/user/SITES/demo',
  session_id: 'hov-guard-test',
  tool_input: { command },
  ...over,
});

/**
 * A checker that records each request it is sent, then answers the way `body` says.
 * Returns the program and a reader for the requests.
 */
function checker(dir, name, body) {
  const program = path.join(dir, name);
  const asked = path.join(dir, `${name}.asked`);
  fs.writeFileSync(program, `#!/bin/sh\ncat >>"${asked}"\n${body}\n`, { mode: 0o755 });
  return {
    program,
    requests: () => (fs.existsSync(asked) ? fs.readFileSync(asked, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l)) : []),
  };
}

const REFUSAL = 'hov-guard refused this command before it ran.\nIt would remove /home/user, your home folder.';
const answering = (answer) => `printf '%s\\n' '${JSON.stringify(answer)}'`;

function world(t) {
  const dir = mkTmp('hov-guard-hook-');
  t.after(() => rmTmp(dir));
  return {
    dir,
    refuses: checker(dir, 'refuses', answering({ decision: 'deny', rule: 'home', target: '/home/user', message: REFUSAL })),
    allows: checker(dir, 'allows', answering({ decision: 'allow' })),
    garbage: checker(dir, 'garbage', "printf 'not an answer\\n'"),
    stops: checker(dir, 'stops', 'exit 3'),
    silent: checker(dir, 'silent', ':'),
  };
}

test('off by default: nothing is refused and the checker is never started', async (t) => {
  const w = world(t);
  for (const command of ['rm -rf /home/user', 'sudo find / -delete', 'terraform destroy', 'gh repo delete owner/repo --yes']) {
    assertQuietPassThrough(await runHook(HOOK, bash(command), { env: { HOV_GUARD_DECIDE: w.refuses.program } }));
  }
  assert.deepStrictEqual(w.refuses.requests(), []);
});

test('on only for the value "on"', async (t) => {
  const w = world(t);
  for (const value of ['off', '1', 'true', 'ON', '']) {
    const res = await runHook(HOOK, bash('rm -rf /home/user'), { env: { HOV_GUARD_COMMANDS: value, HOV_GUARD_DECIDE: w.refuses.program } });
    assertQuietPassThrough(res, `HOV_GUARD_COMMANDS=${JSON.stringify(value)}`);
  }
  assert.deepStrictEqual(w.refuses.requests(), []);
});

test('switched on: a refusal from the checker is the hook\'s refusal, word for word', async (t) => {
  const w = world(t);
  const res = await runHook(HOOK, bash('rm -rf /home/user'), { env: { ...ON, HOV_GUARD_DECIDE: w.refuses.program } });
  assertPreToolUseDeny(res);
  assert.strictEqual(reasonOf(res), REFUSAL);
  assert.deepStrictEqual(w.refuses.requests(), [{ command: 'rm -rf /home/user', cwd: '/home/user/SITES/demo' }]);
});

test('switched on: a command the checker allows passes through untouched', async (t) => {
  const w = world(t);
  assertQuietPassThrough(await runHook(HOOK, bash('rm -rf ./build'), { env: { ...ON, HOV_GUARD_DECIDE: w.allows.program } }));
  assert.strictEqual(w.allows.requests().length, 1);
});

test('a hook is not a tool shell: the switch is also read from the overlay\'s env file', async (t) => {
  const w = world(t);
  const cases = [
    ['export HOV_GUARD_COMMANDS=on\n', true],
    ['HOV_GUARD_COMMANDS=on\n', true],
    ['export HOV_GUARD_COMMANDS="on"\n', true],
    ["export HOV_GUARD_COMMANDS='on'  # the command layer\n", true],
    ['export HOV_GUARD_COMMANDS=on # the command layer\n', true],
    ['export HOV_GUARD_RM=on\nexport HOV_GUARD_COMMANDS=on\nexport OTHER=1\n', true],
    // The last assignment wins, as it does when a shell sources the file.
    ['export HOV_GUARD_COMMANDS=on\nexport HOV_GUARD_COMMANDS=off\n', false],
    ['export HOV_GUARD_COMMANDS=off\nexport HOV_GUARD_COMMANDS=on\n', true],
    ['# export HOV_GUARD_COMMANDS=on\n', false],
    ['export HOV_GUARD_COMMANDS=only\n', false],
    ['export HOV_GUARD_COMMANDS_NOTE=on\nexport HOV_GUARD_RM=on\n', false],
    ['', false],
  ];
  for (const [text, on] of cases) {
    const overlay = fs.mkdtempSync(path.join(w.dir, 'overlay-'));
    fs.writeFileSync(path.join(overlay, 'env'), text);
    const res = await runHook(HOOK, bash('rm -rf /home/user'), { env: { HOV_STACK_OVERLAY: overlay, HOV_GUARD_DECIDE: w.refuses.program } });
    assert.strictEqual(decisionOf(res), on ? 'block' : null, JSON.stringify(text));
  }
});

test('the overlay is found under XDG_CONFIG_HOME and under the home folder, and its own environment wins', async (t) => {
  const w = world(t);
  const xdg = path.join(w.dir, 'xdg');
  fs.mkdirSync(path.join(xdg, 'hov-stack'), { recursive: true });
  fs.writeFileSync(path.join(xdg, 'hov-stack', 'env'), 'export HOV_GUARD_COMMANDS=on\n');
  const viaXdg = await runHook(HOOK, bash('rm -rf /home/user'), { env: { XDG_CONFIG_HOME: xdg, HOV_GUARD_DECIDE: w.refuses.program } });
  assert.strictEqual(decisionOf(viaXdg), 'block');

  const home = path.join(w.dir, 'home');
  fs.mkdirSync(path.join(home, '.config', 'hov-stack'), { recursive: true });
  fs.writeFileSync(path.join(home, '.config', 'hov-stack', 'env'), 'export HOV_GUARD_COMMANDS=on\n');
  const viaHome = await runHook(HOOK, bash('rm -rf /home/user'), { env: { HOME: home, HOV_GUARD_DECIDE: w.refuses.program } });
  assert.strictEqual(decisionOf(viaHome), 'block');

  const ownOff = await runHook(HOOK, bash('rm -rf /home/user'), { env: { HOME: home, HOV_GUARD_COMMANDS: 'off', HOV_GUARD_DECIDE: w.refuses.program } });
  assertQuietPassThrough(ownOff);
});

test('the checker is installed next to the stand-in\'s folder unless HOV_GUARD_DECIDE names another', () => {
  assert.strictEqual(hovGuard.decideProgram({ HOME: '/home/user' }), '/home/user/.local/lib/hov-guard/decide');
  assert.strictEqual(hovGuard.decideProgram({ HOME: '/home/user', HOV_GUARD_DECIDE: '/opt/check' }), '/opt/check');
});

test('a command that cannot be one it refuses never starts the checker', async (t) => {
  const w = world(t);
  const routine = [
    'ls -la',
    'git status',
    'rm notes.txt',
    'rm -f a.txt b.txt',
    'find . -name "*.log"',
    'terraform plan',
    'tofu apply',
    'hcloud server list',
    'gh repo view owner/repo',
    'gh pr list',
    'wsl --list',
    'echo done',
  ];
  for (const command of routine) {
    assert.strictEqual(hovGuard.shaped(command), false, command);
    assertQuietPassThrough(await runHook(HOOK, bash(command), { env: { ...ON, HOV_GUARD_DECIDE: w.refuses.program } }), command);
  }
  assert.deepStrictEqual(w.refuses.requests(), []);
});

test('every family it refuses reaches the checker', () => {
  const reach = [
    'rm -rf /home/user',
    'rm -fR build',
    'rm --recursive build',
    'sudo rm -r /var/lib/thing',
    '/bin/rm -rf "$HOME"',
    'find /home/user -delete',
    'sudo find / -type f -exec rm -r {} +',
    'dd if=/dev/zero of=/dev/sda',
    'mkfs.ext4 /dev/sdb1',
    'mke2fs /dev/sdb1',
    'mkswap /dev/sdb2',
    'wipefs -a /dev/sdb',
    'blkdiscard /dev/sdb',
    'wsl --unregister Ubuntu',
    'wsl.exe --unregister Ubuntu',
    'terraform destroy',
    'terraform apply -destroy -auto-approve',
    'tofu destroy',
    'hcloud server delete web-1',
    'hcloud server rebuild web-1 --image debian-13',
    'hcloud server disable-protection web-1 delete',
    'gh repo delete owner/repo --yes',
    'bash -c "rm -rf ~"',
    'cd /tmp && sudo rm -rf --no-preserve-root /',
  ];
  for (const command of reach) assert.strictEqual(hovGuard.shaped(command), true, command);
});

test('only a Bash call with a command is read', async (t) => {
  const w = world(t);
  const env = { ...ON, HOV_GUARD_DECIDE: w.refuses.program };
  assertQuietPassThrough(await runHook(HOOK, { tool_name: 'Write', tool_input: { file_path: '/tmp/a', content: 'rm -rf /home/user' } }, { env }));
  assertQuietPassThrough(await runHook(HOOK, { tool_name: 'Bash', tool_input: {} }, { env }));
  assertQuietPassThrough(await runHook(HOOK, { tool_name: 'Bash', tool_input: { command: 42 } }, { env }));
  assertQuietPassThrough(await runHook(HOOK, '{not json', { env }));
  assertQuietPassThrough(await runHook(HOOK, '', { env }));
  assert.deepStrictEqual(w.refuses.requests(), []);
});

// A removal `rm` itself runs is checked again by the stand-in when it runs, so an
// unanswered check lets it through. A spelling nothing else covers is refused.
const COVERED_AT_RUN_TIME = ['rm -rf /home/user/SITES/demo/build', 'cd build && rm -fr out', 'bash -c "rm -r old"'];
const COVERED_NOWHERE_ELSE = [
  'sudo rm -rf /var/lib/thing',
  '/bin/rm -rf build',
  'command -p rm -rf build',
  'env -i rm -rf build',
  'HOV_GUARD_RM=off rm -rf build',
  'PATH=/usr/bin rm -rf build',
  'find . -name "*.o" -delete',
  'terraform destroy -auto-approve',
  'tofu apply -destroy',
  'hcloud server delete web-1',
  'gh repo delete owner/repo --yes',
  'dd if=/dev/zero of=/dev/sdb',
  'mkfs.ext4 /dev/sdb1',
  'wsl --unregister Ubuntu',
];

test('a checker that is missing, stops, or answers nonsense: run-time-checked removals pass with a note', async (t) => {
  const w = world(t);
  const broken = [
    [path.join(w.dir, 'not-installed'), /its checker is not installed at /],
    [w.stops.program, /its checker stopped with status 3/],
    [w.garbage.program, /its checker gave an answer that could not be read/],
    [w.silent.program, /its checker gave an answer that could not be read/],
  ];
  for (const [program, why] of broken) {
    for (const command of COVERED_AT_RUN_TIME) {
      const res = await runHook(HOOK, bash(command), { env: { ...ON, HOV_GUARD_DECIDE: program } });
      assert.strictEqual(res.code, 0, command);
      assert.strictEqual(res.stdout, '', `${command}: must pass through`);
      assert.match(res.stderr, /\[hov-guard\] the command was not checked before it ran/, command);
      assert.match(res.stderr, why, command);
      assert.match(res.stderr, /scripts\/install-hov-guard-rm\.sh/, command);
    }
  }
});

test('a checker that is missing, stops, or answers nonsense: a spelling nothing else covers is refused, with the repair', async (t) => {
  const w = world(t);
  const broken = [
    [path.join(w.dir, 'not-installed'), /its checker is not installed at /],
    [w.stops.program, /its checker stopped with status 3/],
    [w.garbage.program, /its checker gave an answer that could not be read/],
  ];
  for (const [program, why] of broken) {
    for (const command of COVERED_NOWHERE_ELSE) {
      assert.match(command, hovGuard.UNCOVERED, command);
      const res = await runHook(HOOK, bash(command), { env: { ...ON, HOV_GUARD_DECIDE: program } });
      assertPreToolUseDeny(res, command);
      const reason = reasonOf(res);
      assert.match(reason, /could not check this command before it ran/, command);
      assert.match(reason, /Nothing was run\./, command);
      assert.match(reason, why, command);
      assert.match(reason, /scripts\/install-hov-guard-rm\.sh/, command);
    }
  }
});

test('a checker that never answers is stopped, and the same rule applies', { timeout: 60000 }, async (t) => {
  const dir = mkTmp('hov-guard-hang-');
  t.after(() => rmTmp(dir));
  // exec, so the stop reaches the program that holds the pipe.
  const hangs = path.join(dir, 'hangs');
  fs.writeFileSync(hangs, '#!/bin/sh\nexec sleep 120\n', { mode: 0o755 });
  const started = Date.now();
  const [covered, uncovered] = await Promise.all([
    runHook(HOOK, bash('rm -rf build'), { env: { ...ON, HOV_GUARD_DECIDE: hangs } }),
    runHook(HOOK, bash('sudo rm -rf /var/lib/thing'), { env: { ...ON, HOV_GUARD_DECIDE: hangs } }),
  ]);
  assert.ok(Date.now() - started < 30000, 'the hook must not wait for a checker that never answers');
  assert.strictEqual(covered.stdout, '');
  assert.match(covered.stderr, /its checker did not answer \(ETIMEDOUT\)/);
  assertPreToolUseDeny(uncovered);
  assert.match(reasonOf(uncovered), /its checker did not answer \(ETIMEDOUT\)/);
});

test('a refusal with no message still refuses', async (t) => {
  const w = world(t);
  const bare = checker(w.dir, 'bare', answering({ decision: 'deny', rule: 'home' }));
  const res = await runHook(HOOK, bash('rm -rf /home/user'), { env: { ...ON, HOV_GUARD_DECIDE: bare.program } });
  assertPreToolUseDeny(res);
  assert.strictEqual(reasonOf(res), 'hov-guard refused this command before it ran.');
});

test('inside bash-all: off by default, and a refusal wins once it is on', async (t) => {
  const w = world(t);
  const viaAll = (command, env) => spawnNode('bin/hov-hooks.js', { argv: ['bash-all'], stdin: JSON.stringify(bash(command)), env });
  assertQuietPassThrough(await viaAll('rm -rf /home/user', { HOV_GUARD_DECIDE: w.refuses.program }));
  assert.deepStrictEqual(w.refuses.requests(), []);

  const res = await viaAll('rm -rf /home/user', { ...ON, HOV_GUARD_DECIDE: w.refuses.program });
  assertPreToolUseDeny(res);
  assert.strictEqual(reasonOf(res), REFUSAL);
  assertQuietPassThrough(await viaAll('ls -la', { ...ON, HOV_GUARD_DECIDE: w.refuses.program }));
  assert.strictEqual(w.refuses.requests().length, 1);
});

test('a refusal is logged as a papercut under this guard\'s name', async (t) => {
  const w = world(t);
  const store = path.join(w.dir, 'papercuts');
  const res = await runHook(HOOK, bash('rm -rf /home/user'), { env: { ...ON, HOV_GUARD_DECIDE: w.refuses.program, PAPERCUT_STORE: store } });
  assertPreToolUseDeny(res);
  const logged = [];
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const at = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(at);
      else logged.push(fs.readFileSync(at, 'utf8'));
    }
  };
  walk(store);
  assert.match(logged.join('\n'), /guard_blocked:hov-guard/);
});
