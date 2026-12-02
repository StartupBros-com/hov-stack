'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const crypto = require('node:crypto');
const { execFile, spawnSync } = require('node:child_process');
const os = require('node:os');
const path = require('node:path');
const { promisify } = require('node:util');
const { runHook, decisionOf, reasonOf, assertQuietPassThrough } = require('./lib/harness');

const HOOK = 'PreToolUse/pgrep-self-match-guard.js';
const guard = require(path.resolve(__dirname, '..', HOOK));

const bash = (command) => ({ tool_name: 'Bash', tool_input: { command } });
const refused = (command) => guard.selfMatches(command, { platform: 'linux' }).length > 0;
const q = (s) => `'${s.replace(/'/g, `'"'"'`)}'`;

// The guard asks GNU grep, so these run wherever grep does; the real-pgrep checks below need procps.
const LINUX = process.platform === 'linux';
const help = spawnSync('pgrep', ['--help'], { encoding: 'utf8' });
const PROCPS = LINUX && help.status === 0 && /--full/.test(help.stdout);
const HAS_A = PROCPS && help.stdout.includes('--ignore-ancestors');

test('refuses the wait loops that never end (synthetic forms of the census shapes)', { skip: !LINUX }, () => {
  for (const command of [
    'until ! pgrep -f "worker.py job-7 run-3" >/dev/null; do sleep 5; done; cat out.txt',
    "until ! pgrep -f smoke-probe >/dev/null; do sleep 10; done",
    "while pgrep -f 'chain.sh runs/q7.txt' >/dev/null; do sleep 15; done",
    'until ! pgrep -f "frozen/score.sh .*replay/r2/s42_700" > /dev/null; do sleep 15; done',
    "until [ -s /tmp/x/d2.json ] && ! pgrep -f 'prepare-evidence|review-decision' >/dev/null; do sleep 10; done",
  ]) {
    assert.ok(refused(command), command);
  }
});

test('a pattern matches by regex, not by substring: .*, alternation and brackets', { skip: !LINUX }, () => {
  assert.ok(refused('pgrep -f "zzqq-a .*zzqq-b"'));
  assert.ok(refused('pgrep -f "zzqq-c|zzqq-d"'));
  // One bare branch still matches its own text; every branch needs its bracket.
  assert.ok(refused('pgrep -f "[z]zqq-c|zzqq-d"'));
  assert.ok(!refused('pgrep -f "[z]zqq-e|[z]zqq-f"'));
  // The target's text elsewhere in the command defeats the bracket.
  assert.ok(refused('python3 zzqq-job.py & until ! pgrep -f "[z]zqq-job"; do sleep 5; done'));
  assert.ok(!refused('pgrep -f "^/usr/bin/python3 zzqq.py"'));
  assert.ok(!refused('pgrep -f "zzqq-ed\\.py"'));
  assert.ok(!refused('pgrep -f "[[:alpha:]]zzqq-pc"'));
  assert.ok(refused('pgrep -f "\\<zzqq-wa\\>"'));
  assert.ok(refused('pgrep -f "zzqq-iv{1,2}"'));
});

test('-x, -i and the shell\'s own quoting are modelled', { skip: !LINUX }, () => {
  assert.ok(!refused('pgrep -fx zzqq-ex'));
  assert.ok(refused('pgrep -fx ".*zzqq-ex.*"'));
  assert.ok(refused('pgrep -f -i ZZQQ-IC'));
  assert.ok(refused('pgrep -f ZZQQ-NOIC'));
  // Claude Code passes the command inside single quotes, so a quote becomes '"'"'.
  assert.ok(!refused('pgrep -f "zzqq-it\'s"'));
  // procps prints a newline in an argument as a space, a tab as '?'.
  assert.ok(refused(': zzqq-n1\nzzqq-n2; pgrep -f "zzqq-n1 zzqq-n2"'));
  assert.ok(refused(': zzqq-t1\tzzqq-t2; pgrep -f "zzqq-t1[?]zzqq-t2"'));
  assert.ok(refused('pgrep -f -- -zzqq-ld'));
});

test('pkill and pidwait are refused like pgrep, signal forms included', { skip: !LINUX }, () => {
  for (const command of ['pkill -f zzqq-pk', 'pkill -9 -f zzqq-pk', 'pkill -TERM -f zzqq-pk', 'pkill -SIGKILL -f zzqq-pk',
    'pkill --signal TERM -f zzqq-pk', 'pkill -f -e zzqq-pk', 'pidwait -f zzqq-pw', 'kill $(pgrep -f zzqq-sub)', '/usr/bin/pkill -f zzqq-pk']) {
    assert.ok(refused(command), command);
  }
});

test('passes what cannot match the calling shell', { skip: !LINUX }, () => {
  for (const command of [
    'pgrep -A -f zzqq', 'pgrep -fA zzqq', 'pgrep --ignore-ancestors -f zzqq', 'pgrep --ignore-anc -f zzqq', 'pkill -A -f zzqq',
    'pgrep -v -f zzqq', 'pgrep -P 1 -f zzqq', 'pgrep -g 5 -f zzqq', 'pgrep -s 7 -f zzqq', 'pgrep -t pts/3 -f zzqq',
    'pgrep -F /run/zzqq.pid -f zzqq', 'pgrep zzqq', 'pgrep -x zzqq', 'pgrep -l zzqq',
    'pgrep -f "$PAT"', 'pgrep -f "${PAT}x"', 'pgrep -f "$(cat zzqq.txt)"', 'pgrep -f ~/bin/zzqq', 'pgrep -f `cat zzqq.txt`',
    "ssh host-01 'pgrep -f zzqq'", "ssh host-01 'until ! pgrep -f zzqq; do sleep 5; done'",
    "cat > wait.sh <<'EOF'\nuntil ! pgrep -f zzqq; do sleep 1; done\nEOF",
    'echo pgrep is a tool', 'man pgrep', 'command -v pgrep', 'pgrep -f "["', 'pgrep -f zzqq extra-operand', 'pgrep -9 -f zzqq',
    'pgrep --help', 'pgrep -f', 'ls -la',
  ]) {
    assert.ok(!refused(command), command);
  }
  // Process group or session 0 is the caller's own.
  assert.ok(refused('pgrep -g 0 -f zzqq'));
  assert.ok(refused('pgrep -u 1000 -f zzqq'));
});

test('follows wrappers, nested shells, eval, watch and substitutions', { skip: !LINUX }, () => {
  for (const command of [
    "bash -c 'until ! pgrep -f zzqq; do sleep 1; done'",
    "sh -c 'pgrep -f zzqq'",
    "timeout 600 bash -c 'until ! pgrep -f zzqq; do sleep 1; done'",
    'timeout -s KILL 60 pgrep -f zzqq',
    'sudo -u root pgrep -f zzqq', 'env A=1 B=2 pgrep -f zzqq', 'nice -n 5 pgrep -f zzqq', 'nohup pkill -f zzqq', 'setsid pkill -f zzqq',
    'X=1 pgrep -f zzqq', 'if pgrep -f zzqq; then echo up; fi', '{ pgrep -f zzqq; } 2>/dev/null', 'pgrep -f zzqq 2>&1 | head',
    'for p in $(pgrep -f zzqq); do echo $p; done', 'echo "$(pgrep -f zzqq)"', "eval 'pgrep -f zzqq'",
    'watch -n 5 pgrep -f zzqq', "bash <<'EOF'\nuntil ! pgrep -f zzqq; do sleep 1; done\nEOF",
  ]) {
    assert.ok(refused(command), command);
  }
});

test('macOS passes: its pgrep never matches its own ancestors', () => {
  assert.deepStrictEqual(guard.selfMatches('until ! pgrep -f zzqq; do sleep 1; done', { platform: 'darwin' }), []);
});

test('a pathological pattern fails open inside the time budget', { skip: !LINUX }, () => {
  const pad = 'a'.repeat(30000);
  const t0 = Date.now();
  const hits = guard.selfMatches(`: ${pad}; pgrep -f '(a|aa)*\\1\\1c'; pgrep -f '(a|aa)*\\1\\1d'; pgrep -f '(a|aa)*\\1\\1e'`, { platform: 'linux' });
  const ms = Date.now() - t0;
  assert.deepStrictEqual(hits, []);
  assert.ok(ms < 4000, `took ${ms} ms`);
  // Simple patterns are tested before slow ones, so a real self-match still gets its turn.
  assert.ok(refused(`: ${pad}; pgrep -f '(a|aa)*\\1\\1c'; pgrep -f '(a|aa)*\\1\\1d'; pgrep -f '(a|aa)*\\1\\1e'; pgrep -f zzqq`));
});

test('bracketed() brackets every top-level branch, and gives up on a group', () => {
  assert.strictEqual(guard.bracketed('zzqq-c|zzqq-d'), '[z]zqq-c|[z]zqq-d');
  assert.strictEqual(guard.bracketed('lts.py lean'), '[l]ts.py lean');
  assert.strictEqual(guard.bracketed('a(b|c)d|e'), '[a](b|c)d|[e]');
  assert.strictEqual(guard.bracketed('(a|b)c'), null);
});

test('end to end: denies with the fixes, and the guard name on the record', { skip: !LINUX }, async () => {
  const res = await runHook(HOOK, bash('until ! pgrep -f "zzqq-worker run-4" >/dev/null; do sleep 5; done'));
  assert.strictEqual(decisionOf(res), 'block');
  const reason = reasonOf(res);
  assert.match(reason, /matches the command that runs it/);
  assert.match(reason, /while kill -0 <pid>/);
  assert.match(reason, /pgrep -x <name>/);
  assert.match(reason, /'\[z\]zqq-worker run-4'/);
  assert.match(reason, /ALLOW_PGREP_SELF_MATCH=1/);
  assert.doesNotMatch(reason, /add -A/);
  assert.match(reason, /harmless Bash command.*restart/i);
});

test('lookup classification precedes deduplication', () => {
  const table = require('../../bin/procps/options.json');
  for (const command of [
    'pgrep -f zzqq', 'timeout -s TERM 2 pgrep -f zzqq', 'env A=1 nohup nice -n 1 pgrep -fd, zzqq',
    "timeout 2 /bin/sh -c 'pgrep -f zzqq'", 'printf "%s\\n" zzqq | xargs pgrep -f', 'pgrep -f "$PAT"',
  ]) assert.deepStrictEqual(guard.findInvocations(command, table), [], command);
  for (const command of [
    '/usr/bin/pgrep -f zzqq; pgrep -f zzqq', 'pgrep -f zzqq; /usr/bin/pgrep -f zzqq',
    'command -p pgrep -f zzqq', 'env -i pgrep -f zzqq', 'env -uPATH pgrep -f zzqq',
    'env -- PATH=/usr/bin pgrep -f zzqq',
    'PATH+=:/tmp; pgrep -f zzqq', 'BASH_CMDS[pgrep]=/usr/bin/pgrep; pgrep -f zzqq',
    'PATH+=:/tmp pgrep -f zzqq', 'for PATH in /usr/bin; do pgrep -f zzqq; done',
    'hash -p /usr/bin/pgrep pgrep; pgrep -f zzqq', "bash -lc 'pgrep -f zzqq'",
    'xargs pgrep -f zzqq', 'pkill -q 1 -f zzqq',
  ]) assert.strictEqual(guard.findInvocations(command, table).length, 1, command);
});

test('read with a dynamic destination can change pgrep lookup', { skip: !LINUX }, async () => {
  const bin = path.resolve(__dirname, '../../bin/procps');
  const readPath = 'dest=PATH; read -r "$dest" <<< /usr/bin';
  const lookup = await promisify(execFile)('/bin/bash', [
    '-c', `command -v pgrep; ${readPath}; command -v pgrep`,
  ], { env: { PATH: `${bin}:/usr/bin:/bin` }, timeout: 5000 });
  assert.strictEqual(lookup.stdout, `${path.join(bin, 'pgrep')}\n/usr/bin/pgrep\n`);
  assert.strictEqual(lookup.stderr, '');

  const table = require('../../bin/procps/options.json');
  const query = 'pgrep -f zzqq';
  assert.deepStrictEqual(guard.findInvocations(`${readPath}; ${query}`, table), guard.findInvocations(query));
  assert.deepStrictEqual(guard.findInvocations(`read -r value <<< /usr/bin; ${query}`, table), []);
  assert.deepStrictEqual(guard.findInvocations(`${readPath}; pgrep -f "$PAT"`, table), []);
});

test('activation comes from a tool shell and waives only eligible occurrences', { skip: !PROCPS }, async (t) => {
  const root = path.resolve(__dirname, '../..');
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'procps-hook-'));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const session_id = crypto.randomUUID();
  const config = path.join(home, 'config');
  fs.cpSync(path.join(root, 'bin/procps'), path.join(config, 'bin/procps'), {
    recursive: true, verbatimSymlinks: true,
  });
  const env = {
    HOME: home, CLAUDE_CONFIG_DIR: config, XDG_RUNTIME_DIR: home,
    CLAUDE_PID: undefined, ALLOW_PGREP_SELF_MATCH: undefined,
  };
  const run = (command) => runHook(HOOK, { ...bash(command), session_id }, { env });
  const before = await run('pgrep -f zzqq');
  assert.strictEqual(decisionOf(before), 'block', JSON.stringify(before));
  const activation = spawnSync('/bin/bash', ['-c', 'pkill() { command pkill "$@"; }; . "$1"; :', '_', path.join(root, 'claude-env.sh')], {
    env: { ...env, CLAUDE_PID: String(process.pid), CLAUDE_CODE_SESSION_ID: session_id, PATH: '/usr/bin:/bin' },
    stdio: 'ignore', timeout: 5000,
  });
  assert.strictEqual(activation.status, 0, String(activation.stderr));
  for (const command of [
    'pgrep -f zzqq', 'command pkill -f zzqq', "sh -c 'pgrep -f zzqq'",
    "timeout 3 bash -c 'pgrep -f zzqq'", 'env A=1 nohup nice -n 1 pgrep -fd, zzqq',
    'printf "%s\\n" zzqq | xargs pgrep -f', 'pgrep -f "$PAT"',
  ]) assertQuietPassThrough(await run(command));
  for (const command of [
    'pgrep -f zzqq; /usr/bin/pgrep -f zzqq', '/usr/bin/pgrep -f zzqq; pgrep -f zzqq',
    'sudo pgrep -f zzqq', 'doas pgrep -f zzqq', 'command -p pgrep -f zzqq',
    'env -i pgrep -f zzqq', 'env - pgrep -f zzqq', 'env -u PATH pgrep -f zzqq', 'env PATH=/usr/bin pgrep -f zzqq',
    'PATH=/usr/bin pgrep -f zzqq', 'PATH=/usr/bin; pgrep -f zzqq',
    'dest=PATH; read -r "$dest" <<< /usr/bin; pgrep -f zzqq',
    'hash -p /usr/bin/pgrep pgrep; pgrep -f zzqq', "alias pgrep=/usr/bin/pgrep; pgrep -f zzqq",
    'pgrep() { /usr/bin/pgrep "$@"; }; pgrep -f zzqq',
    "bash -lc 'pgrep -f zzqq'", 'pkill -q 2 -f zzqq', 'xargs pgrep -f zzqq',
  ]) assert.strictEqual(decisionOf(await run(command)), 'block', command);

  const receipt = path.join(home, 'hov-procps', session_id);
  const original = fs.readFileSync(receipt, 'utf8');
  const [version, id, pid, start, boot] = original.trimEnd().split(' ');
  for (const invalid of [
    'corrupt\n', [version, id, pid, Number(start) + 1, boot].join(' ') + '\n',
    [version, id, pid, start, crypto.randomUUID()].join(' ') + '\n',
    [version, id, 1, start, boot].join(' ') + '\n', original + 'extra\n',
  ]) {
    fs.writeFileSync(receipt, invalid);
    assert.strictEqual(decisionOf(await run('pgrep -f zzqq')), 'block');
  }
  fs.writeFileSync(receipt, original);
  fs.unlinkSync(path.join(config, 'bin/procps/standin.py'));
  assert.strictEqual(decisionOf(await run('pgrep -f zzqq')), 'block');
});

test('end to end: no bracket advice when the target text appears twice in the command', { skip: !LINUX }, async () => {
  const res = await runHook(HOOK, bash('python3 zzqq-job.py & until ! pgrep -f zzqq-job.py; do sleep 5; done'));
  assert.strictEqual(decisionOf(res), 'block');
  assert.doesNotMatch(reasonOf(res), /cannot match: '/);
});

test('end to end: the override passes, as a leading assignment or in the environment', { skip: !LINUX }, async () => {
  assertQuietPassThrough(await runHook(HOOK, bash('ALLOW_PGREP_SELF_MATCH=1 pgrep -f zzqq')));
  assertQuietPassThrough(await runHook(HOOK, bash('pgrep -f zzqq'), { env: { ALLOW_PGREP_SELF_MATCH: '1' } }));
});

test('end to end: quiet on everything else', async () => {
  assertQuietPassThrough(await runHook(HOOK, bash('ls -la')));
  assertQuietPassThrough(await runHook(HOOK, bash('pgrep -A -f zzqq')));
  assertQuietPassThrough(await runHook(HOOK, { tool_name: 'Read', tool_input: { file_path: '/etc/hostname' } }));
  assertQuietPassThrough(await runHook(HOOK, { tool_name: 'Bash', tool_input: {} }));
  assertQuietPassThrough(await runHook(HOOK, 'not json'));
});

// The guard's verdict against what procps really does, in a shell built the way the guard models
// Claude Code's. Every pattern holds a token no other process has, so a match can only be the shell.
test('agrees with real pgrep, pkill and pidwait', { skip: !PROCPS }, (t) => {
  const probe = (pre) => `${pre} >/dev/null && echo SELF || echo NONE`;
  const cases = [
    probe(`pgrep -f ${q('zzqq-r-lit')}`),
    probe(`pgrep -f ${q('zzqq-r-a .*zzqq-r-b')}`),
    probe(`pgrep -f ${q('zzqq-r-c|zzqq-r-d')}`),
    probe(`pgrep -f ${q('[z]zqq-r-c|zzqq-r-d')}`),
    probe(`pgrep -f ${q('[z]zqq-r-e|[z]zqq-r-f')}`),
    probe(`pgrep -f ${q('^zzqq-r-anch')}`),
    probe(`pgrep -fx ${q('zzqq-r-ex')}`),
    probe(`pgrep -fx ${q('.*zzqq-r-ex.*')}`),
    probe(`pgrep -f -i ${q('ZZQQ-R-IC')}`),
    probe(`pgrep -f ${q('zzqq-r-ed\\.py')}`),
    probe(`pgrep -f "zzqq-r-it's"`),
    `: zzqq-r-n1\nzzqq-r-n2 ; ${probe(`pgrep -f ${q('zzqq-r-n1 zzqq-r-n2')}`)}`,
    `: zzqq-r-t1\tzzqq-r-t2 ; ${probe(`pgrep -f ${q('zzqq-r-t1[?]zzqq-r-t2')}`)}`,
    probe(`bash -c ${q(`pgrep -f ${q('zzqq-r-nest')}`)}`),
    `[ -n "$(pgrep -f ${q('zzqq-r-sub')})" ] && echo SELF || echo NONE`,
    `pkill -f ${q('zzqq-r-pk')}; echo NONE`,
    `timeout 1 pidwait -f ${q('zzqq-r-pw')}; [ $? -eq 124 ] && echo SELF || echo NONE`,
  ];
  if (HAS_A) cases.push(probe(`pgrep -A -f ${q('zzqq-r-A')}`), `pkill -A -f ${q('zzqq-r-pkA')}; echo NONE`);
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'procps-native-'));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  const token = crypto.randomUUID();
  const bad = [];
  for (const testCase of cases) {
    const command = testCase.replaceAll('zzqq', token);
    const want = refused(command) ? 'SELF' : 'NONE';
    const shell = `source ${os.homedir()}/.claude/shell-snapshots/snapshot-bash-0-x.sh 2>/dev/null || true && eval ${q(command)} && pwd -P >| ${q(path.join(tmp, 'cwd'))}`;
    const res = spawnSync('/bin/bash', ['-c', shell], {
      encoding: 'utf8', timeout: 10000, env: { ...process.env, PATH: '/usr/bin:/bin' },
    });
    // A pkill that kills its own shell leaves no output: the shell dies of SIGTERM (exit 144 when a
    // parent shell reports it).
    const got = res.signal === 'SIGTERM' || res.status === 144 ? 'SELF' : (res.stdout || '').trim().split('\n').pop();
    if (got !== want) bad.push(`${JSON.stringify(command)}: guard ${want}, real ${got} (status ${res.status})`);
  }
  assert.deepStrictEqual(bad, []);
});
