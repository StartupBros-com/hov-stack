'use strict';
// In bypass mode Claude Code skips a hook's `ask` when the same command also
// writes a file, so ask() refuses those commands. Guards only read strings here.
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { runHook, buildEnv } = require('./lib/harness');
const { ask, mayWriteFile } = require('../lib/pretooluse-decision');

const payload = (command, mode) => ({
  ...(mode ? { permission_mode: mode } : {}), session_id: 's', cwd: '/tmp', tool_name: 'Bash', tool_input: { command },
});
const GUARDS = {
  'discord-write-guard': 'discord-cli send 1 --content-file f --confirm-write',
  'resend-write-guard': 'resend-cli emails send --from a@example.com --to d@example.com --subject s --html "<p>hi</p>" --confirm-send',
  'docker-run-guard': 'docker run --rm --privileged alpine',
  'whatsapp-guard': 'wacli send text --to 1 --message "a > b; rm x"',
};
const SKIPPED = [
  (c) => `${c} > /tmp/o`, (c) => `${c} >> /tmp/o`, (c) => `${c} 2> /tmp/o`, (c) => `${c} &> /tmp/o`, (c) => `${c} >| /tmp/o`,
  (c) => `for i in 1; do ${c} > /tmp/o; done`, (c) => `if true; then ${c} >/tmp/o; fi`, (c) => `timeout 5 ${c} > "/tmp/a b/o"`,
  (c) => `mkdir -p /tmp/d && ${c}`, (c) => `${c}; touch /tmp/o`, (c) => `${c} && cp a b`, (c) => `${c}; mv a b`,
  (c) => `rm -f a; ${c}`, (c) => `${c}; sed -i s/a/b/ f`, (c) => `${c} | tee /tmp/o`, (c) => `${c}; cat <<'EOF' > /tmp/o\nx\nEOF`,
];
const HONOURED = [
  (c) => c, (c) => `cd /tmp && ${c}`, (c) => `${c} | cat`, (c) => `${c} 2>&1`, (c) => `${c} > /dev/null`,
  (c) => `${c} 2>/dev/null`, (c) => `${c} >/dev/null 2>&1`, (c) => `${c} && echo "a > b"`, (c) => `echo 'rm f; x > y' && ${c}`,
];

for (const [name, send] of Object.entries(GUARDS)) {
  const run = (command, mode) => {
    const raw = JSON.stringify(payload(command, mode));
    const out = require(`../PreToolUse/${name}`).run(raw);
    return out === raw ? null : JSON.parse(out).hookSpecificOutput;
  };
  test(`${name}: refuses in bypass mode when the command also writes a file`, () => {
    for (const shape of SKIPPED) {
      const out = run(shape(send), 'bypassPermissions');
      assert.strictEqual(out?.permissionDecision, 'deny', shape(send));
      assert.match(out.permissionDecisionReason, /refused, not asked.*own command/s);
    }
  });
  test(`${name}: still asks where Claude Code honours the question`, () => {
    for (const shape of HONOURED) {
      assert.strictEqual(run(shape(send), 'bypassPermissions')?.permissionDecision, 'ask', shape(send));
    }
    for (const shape of [...SKIPPED, ...HONOURED]) {
      for (const mode of ['default', 'acceptEdits', 'auto', 'dontAsk', undefined]) {
        assert.strictEqual(run(shape(send), mode)?.permissionDecision, 'ask', `${mode} ${shape(send)}`);
      }
    }
  });
  test(`${name}: the refusal reaches the denial log, registered or called directly`, async () => {
    for (const hook of [`PreToolUse/${name}.js`, 'PreToolUse/whatsapp-guard.js']) {
      const home = fs.mkdtempSync(path.join(os.tmpdir(), 'bypass-ask-'));
      await runHook(hook, payload(`${send} > /tmp/o`, 'bypassPermissions'), { env: { HOME: home } });
      const store = path.join(home, '.claude', 'papercuts');
      const log = fs.readdirSync(store).map((file) => fs.readFileSync(path.join(store, file), 'utf8')).join('');
      assert.match(log, new RegExp(`guard_blocked:(whatsapp-guard|${name})`));
      assert.match(log, /refused, not asked/);
      fs.rmSync(home, { recursive: true, force: true });
    }
  });
}

test('a send to a listed Discord channel still passes with a redirect', () => {
  const overlay = fs.mkdtempSync(path.join(os.tmpdir(), 'bypass-ask-overlay-'));
  fs.writeFileSync(path.join(overlay, 'discord-no-ask-channels'), '555001\n');
  const raw = JSON.stringify(payload('discord-cli send 555001 --content-file f --confirm-write > /tmp/o', 'bypassPermissions'));
  const env = buildEnv({ HOV_STACK_OVERLAY: overlay });
  const guard = path.resolve(__dirname, '../PreToolUse/whatsapp-guard.js');
  const out = spawnSync(process.execPath, [guard], { input: raw, encoding: 'utf8', env }).stdout;
  assert.doesNotMatch(out, /permissionDecision/);
  fs.rmSync(overlay, { recursive: true, force: true });
});

test('the fallback asks of whatsapp-guard refuse too when a classifier cannot load', () => {
  const wrapper = path.resolve(__dirname, '../PreToolUse/whatsapp-guard.js');
  for (const [name, send] of Object.entries(GUARDS).filter(([n]) => n !== 'whatsapp-guard')) {
    const raw = JSON.stringify(payload(`${send} > /tmp/o`, 'bypassPermissions'));
    const source = `const Module = require('node:module'); const load = Module._load; Module._load = function (request, ...rest) { if (request === './${name}') throw new Error('fixture'); return load.call(this, request, ...rest); }; process.stdout.write(require(${JSON.stringify(wrapper)}).run(${JSON.stringify(raw)}));`;
    const out = spawnSync(process.execPath, ['-e', source], { encoding: 'utf8', env: buildEnv() }).stdout;
    assert.match(out, /"permissionDecision":"deny".*classifier is unavailable/, name);
  }
});

test('the resend guard refuses a command too long to read when it writes a file', () => {
  const long = `resend-cli emails list ${'x'.repeat(33 * 1024)} > /tmp/o`;
  const out = require('../PreToolUse/resend-write-guard').evaluate(payload(long, 'bypassPermissions'));
  assert.match(out, /"permissionDecision":"deny".*32 KiB/);
});

test('settings-guard keeps asking in bypass mode, where a native rule prompts', () => {
  for (const tool of ['Edit', 'Write', 'MultiEdit']) {
    const raw = JSON.stringify({ permission_mode: 'bypassPermissions', tool_name: tool, tool_input: { file_path: '/h/.claude/settings.json' } });
    assert.match(require('../PreToolUse/settings-guard').run(raw), /"permissionDecision":"ask"/);
  }
});

test('the template asks natively for the settings files', () => {
  const { permissions } = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../settings.json'), 'utf8'));
  for (const name of ['settings.json', 'settings.local.json', 'managed-settings.json']) {
    assert.ok(permissions.ask.includes(`Edit(//**/${name})`), name);
  }
});

test('ask() without the payload is unchanged, and an honoured one is byte-identical', () => {
  assert.strictEqual(ask('r', payload('ls', 'bypassPermissions')), ask('r'));
  assert.strictEqual(ask('r', payload('ls > f', 'default')), ask('r'));
  assert.strictEqual(ask('r', { permission_mode: 'bypassPermissions', tool_input: { file_path: 'f' } }), ask('r'));
});

test('mayWriteFile', () => {
  const WRITES = [
    'a > f', 'a>f', 'a >> f', 'a 2> f', 'a &> f', 'a >| f', 'a >& f', 'a <> f', 'a >"$f"', "a > 'x y'", 'a > /dev/nullx',
    'a > /dev/null > f', 'a > /dev/null/../f', 'a >\\\n f', '(a > f)', 'a > >(b)',
    'mkdir d', 'touch f', 'cp a b', 'mv a b', 'rm f', 'rmdir d', 'sed -n 1p f', 'a | tee f', 'tee <<EOF\nx\nEOF',
    'a;rm f', 'a&&rm f', 'a||rm f', 'a\nrm f', '$(rm f)', '`rm f`', '/bin/rm f', '\\rm f', 'r\\\nm f', "r''m f", '"rm" f', "$'rm' f", '$"rm" f', 'X=1 cp a b',
    'find . -exec rm {} +',
    // Quoting that cannot be read for certain: any > or command word counts.
    "echo ' > f", 'echo " ; rm f', "a $'\\'' > f", 'a \\" "> f"', 'a "\\"" ">"', "a \\' 'rm'", 'cat <<EOF\n"\nEOF\nrm f',
    "cat <<'EOF'\n> x\nEOF", 'echo "$(date > f)"', 'echo "`rm f`"', 'a "$(b)" "x > y"', "a $'x' 'rm f'",
    // A quote inside a comment opens nothing.
    'a # "\nb > f # "', 'a $(b)# > f', "a # it's\nrm f", 'a # x \\\nrm f',
  ];
  const CLEAN = [
    'a', 'a | cat', 'a 2>&1', 'a >&2', 'a 1>&-', 'a > /dev/null', 'a >/dev/null 2>&1', 'a &>/dev/null', 'a >> /dev/null;b',
    'a --html "<p>hi</p>"', 'a --text "a > b"', "a --text 'rm the file; mv x > y'", 'a "cp is a word here"', 'a "x\\\\" ">"',
    'docker run --rm x', 'a --confirm-send', 'a term formrm', 'a < f', 'a # > f, then rm it', 'a "$(cat f)"', 'a "$HOME" $X "${Y}"',
    "a 'C:\\' \"> b\"", 'bash -c "b > f"', 'a \\ # "\n> f # "',
  ];
  for (const command of WRITES) assert.strictEqual(mayWriteFile(command), true, JSON.stringify(command));
  for (const command of CLEAN) assert.strictEqual(mayWriteFile(command), false, JSON.stringify(command));
});
