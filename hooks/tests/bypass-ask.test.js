'use strict';
// In bypass mode Claude Code can skip a hook's `ask` when the same command also
// writes a file, so askShell() refuses those. Guards only read strings here.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { runHook, buildEnv } = require('./lib/harness');
const { ask } = require('../lib/pretooluse-decision');
const { askShell } = require('../lib/bypass-ask');
const { fileWrite } = require('../lib/heredoc-scan');

const payload = (command, mode) => ({
  ...(mode ? { permission_mode: mode } : {}), session_id: 's', cwd: '/tmp', tool_name: 'Bash', tool_input: { command },
});
const GUARDS = {
  'discord-write-guard': 'discord-cli send 1 --content-file "$(cat body.txt)" --confirm-write',
  'resend-write-guard': 'resend-cli emails send --from "Will <w@example.com>" --html "<a href=\\"x\\">hi</a>" --confirm-send',
  'docker-run-guard': 'docker run --rm --privileged alpine rm -rf /x',
  'whatsapp-guard': 'wacli send text --to 1 --message "a > b; rm x"',
};
// What Claude Code 2.1.358 ran unasked with f in a protected path. S is the send.
const SKIPPED = [
  'S > f', 'S >> f', 'S 2> f', 'S &> f', 'S >| f', 'S >& f', 'S > "$X.txt"', 'S >/dev/stderr', "S; cat <<'EOF' > f\nx\nEOF", 'S | tee f',
  'mkdir d && S', 'S; touch f', 'S && cp a b', 'S; mv a b', 'rm -f a; S', 'S; rmdir d', 'S; sed -i s/a/b/ f', 'S; sed -E -i.bak s/a/b/ f',
  ...['nohup', 'stdbuf -oL', 'command', 'time', 'timeout 5', 'timeout -k 3 5', 'nice', 'nice -n 5', 'env', 'env X=1', 'X=1', '!']
    .map((wrapper) => `${wrapper} touch f; S`),
  'if true; then touch f; fi; S', 'while touch f; do S; done', 'for i in 1; do touch f; done; S', 'S; touch f &', 'X=$(touch f); S',
  'S; \\touch f', "S; 'touch' f",
  // Text that only looks like a comment, and substitutions that run.
  'echo \\;# > f; S', 'echo ${x:- #} > f; S', 'S "$(date > f)"', 'S; cat <<EOF\n$(rm f)\nEOF',
];
// Honoured by Claude Code, or writing nothing.
const ASKED = [
  'S', 'cd d && S', 'S | cat', 'S 2>&1', 'S >&2', 'S >/dev/null', 'S 2>/dev/null >&-', 'S &>/dev/null', 'S && echo "a > b"',
  "echo 'rm f; x > y' && S", 'S # then touch f > g', 'S; sed -n 1p f', 'S "$(cat body.txt)"', "S; cat <<'EOF'\n$(rm f) > x\nEOF",
];
// wacli with an expansion among its own words is denied for that, in every mode.
const shapes = (templates, send) => templates.filter((t) => !(send.startsWith('wacli') && /"\$/.test(t)))
  .map((t) => t.replace(/\bS\b/, () => send));

for (const [name, send] of Object.entries(GUARDS)) {
  const run = (command, mode) => {
    const raw = JSON.stringify(payload(command, mode));
    const out = require(`../PreToolUse/${name}`).run(raw);
    return out === raw ? null : JSON.parse(out).hookSpecificOutput;
  };
  test(`${name}: refuses in bypass mode when the command also writes a file`, () => {
    for (const command of shapes(SKIPPED, send)) {
      const out = run(command, 'bypassPermissions');
      assert.strictEqual(out?.permissionDecision, 'deny', command);
      assert.match(out.permissionDecisionReason, /\(here: .+\), so this was refused, not asked.*own command/s);
    }
  });
  test(`${name}: still asks otherwise`, () => {
    for (const command of shapes(ASKED, send)) {
      assert.strictEqual(run(command, 'bypassPermissions')?.permissionDecision, 'ask', command);
    }
    for (const mode of ['default', 'acceptEdits', 'auto', undefined]) {
      assert.strictEqual(run(`${send} > f`, mode)?.permissionDecision, 'ask', mode);
    }
  });
}

test('the refusal names what it found, and any other answer is byte-identical to ask()', () => {
  assert.match(askShell('why.', payload('S > out.json', 'bypassPermissions')), /\(here: > out\.json\).*why\./);
  for (const command of SKIPPED) {
    for (const mode of ['default', 'acceptEdits', 'auto', 'dontAsk', 'plan', undefined]) {
      assert.strictEqual(askShell('r', payload(command, mode)), ask('r'));
    }
  }
  assert.strictEqual(askShell('r', { permission_mode: 'bypassPermissions', tool_input: {} }), ask('r'));
});

test('fileWrite', () => {
  for (const command of [
    'resend-cli broadcasts rm x', 'docker rm x', 'docker run --rm alpine touch /x', 'git mv a b', 'bash -c "b > f"',
    'a --text "rm the file; mv x > y"', "a 'C:\\' \"> b\"", '(( a > b ))',
    '[[ a > b ]]', 'if [[ -n $n && ( $n > 0 || rm > cp ) ]]; then a; fi',
  ]) assert.strictEqual(fileWrite(command), null, command);
  assert.strictEqual(fileWrite('[[ a > b ]] > f'), '> f');
  assert.strictEqual(fileWrite('[[ a > b ]] && rm f'), 'rm');
  assert.strictEqual(fileWrite('echo [[ > f'), '> f');
  assert.strictEqual(fileWrite('a; rm f'), 'rm');
  assert.strictEqual(fileWrite('nice -n 5 sed -i s/a/b/ f'), 'sed -i');
  assert.match(fileWrite(`a ${'"$('.repeat(80)}b${')"'.repeat(80)}`), /too deep/);
  const start = process.hrtime.bigint();
  assert.strictEqual(fileWrite(`nice -n 5 ${'sed '.repeat(40000)}`), null);
  assert.ok(process.hrtime.bigint() - start < 5_000_000_000n, 'linear in the number of words');
});

test('the refusal reaches the denial log, registered or called directly', async () => {
  for (const [name, send] of Object.entries(GUARDS)) {
    for (const hook of [`PreToolUse/${name}.js`, 'PreToolUse/whatsapp-guard.js']) {
      const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bypass-ask-'));
      await runHook(hook, payload(`${send} > f`, 'bypassPermissions'), { env: { HOME: home } });
      const store = path.join(home, '.claude', 'papercuts');
      const log = fs.readdirSync(store).map((file) => fs.readFileSync(path.join(store, file), 'utf8')).join('');
      assert.match(log, new RegExp(`guard_blocked:(whatsapp-guard|${name}).*refused, not asked`, 's'));
      fs.rmSync(home, { recursive: true, force: true });
    }
  }
});

test('a send to a listed Discord channel still passes with a redirect', () => {
  const overlay = fs.mkdtempSync(path.join(os.tmpdir(), 'bypass-ask-overlay-'));
  fs.writeFileSync(path.join(overlay, 'discord-no-ask-channels'), '555001\n');
  const raw = JSON.stringify(payload('discord-cli send 555001 --content-file f --confirm-write > o', 'bypassPermissions'));
  const guard = path.resolve(__dirname, '../PreToolUse/whatsapp-guard.js');
  const env = buildEnv({ HOV_STACK_OVERLAY: overlay });
  assert.doesNotMatch(spawnSync(process.execPath, [guard], { input: raw, encoding: 'utf8', env }).stdout, /permissionDecision/);
  fs.rmSync(overlay, { recursive: true, force: true });
});

test('the fallback asks of whatsapp-guard refuse too when a classifier cannot load', () => {
  const wrapper = path.resolve(__dirname, '../PreToolUse/whatsapp-guard.js');
  for (const [name, send] of Object.entries(GUARDS).filter(([n]) => n !== 'whatsapp-guard')) {
    const raw = JSON.stringify(payload(`${send} > f`, 'bypassPermissions'));
    const source = `const Module = require('node:module'); const load = Module._load; Module._load = function (request, ...rest) { if (request === './${name}') throw new Error('fixture'); return load.call(this, request, ...rest); }; process.stdout.write(require(${JSON.stringify(wrapper)}).run(${JSON.stringify(raw)}));`;
    const out = spawnSync(process.execPath, ['-e', source], { encoding: 'utf8', env: buildEnv() }).stdout;
    assert.match(out, /"permissionDecision":"deny".*classifier is unavailable/, name);
  }
});

test('the resend guard refuses a command too long to read when it writes a file', () => {
  const long = `resend-cli emails list ${'x'.repeat(33 * 1024)} > f`;
  const out = require('../PreToolUse/resend-write-guard').evaluate(payload(long, 'bypassPermissions'));
  assert.match(out, /"permissionDecision":"deny".*32 KiB/);
});

// settings-guard's own ask needs no refusal: the template's native rules prompt.
test('the template asks natively for the settings files', () => {
  const { permissions } = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../settings.json'), 'utf8'));
  for (const name of ['settings.json', 'settings.local.json', 'managed-settings.json']) {
    assert.ok(permissions.ask.includes(`Edit(//**/${name})`), name);
  }
});
