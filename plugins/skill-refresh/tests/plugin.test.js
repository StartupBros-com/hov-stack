'use strict';
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const PLUGIN = path.join(__dirname, '..');
const { hooks } = JSON.parse(fs.readFileSync(path.join(PLUGIN, 'hooks/hooks.json'), 'utf8'));
const boundary = { type: 'system', subtype: 'compact_boundary' };
const text = (dir, body) => `Base directory for this skill: ${dir}\n\n${body}`;
const load = (dir, body) => ({ type: 'user', isMeta: true, sourceToolUseID: 'c0', message: { role: 'user', content: [{ type: 'text', text: text(dir, body) }] } });
const kept = (list, dir, body) => ({ type: 'attachment', attachment: { type: 'invoked_skills', skills: [], [list]: [{ name: 'probe', content: text(dir, body) }] } });

/** A home folder with a space in its name, one skill and a chat that loaded its old text. `fire` runs what hooks.json registers. */
function world(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'skill-refresh plugin-'));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const config = path.join(home, '.claude');
  const dir = path.join(config, 'skills', 'probe');
  fs.mkdirSync(dir, { recursive: true });
  const write = (body) => fs.writeFileSync(path.join(dir, 'SKILL.md'), `---\nname: probe\ndescription: d\n---\n\n${body}`);
  const transcript = path.join(home, 't.jsonl');
  const log = (...rows) => fs.writeFileSync(transcript, rows.map((r) => `${JSON.stringify(r)}\n`).join(''));
  const fire = (event, extra = {}, env = {}) => {
    const input = JSON.stringify({ session_id: 's1', transcript_path: transcript, hook_event_name: event, ...extra });
    const said = [];
    for (const group of hooks[event]) {
      if (group.matcher && group.matcher !== '*' && group.matcher !== extra.tool_name) continue;
      const clean = { ...process.env };
      delete clean.CLAUDE_CONFIG_DIR;
      const r = spawnSync('/bin/sh', ['-c', group.hooks[0].command], { input, encoding: 'utf8', env: { ...clean, HOME: home, CLAUDE_PLUGIN_ROOT: PLUGIN, ...env } });
      assert.deepEqual([r.status, r.stderr], [0, ''], group.hooks[0].command);
      if (r.stdout) said.push(JSON.parse(r.stdout));
    }
    assert.ok(said.length < 2, 'said twice');
    return said.length ? said[0].systemMessage || said[0].hookSpecificOutput.additionalContext : null;
  };
  write('# Probe\n\nold\n');
  log(load(dir, '# Probe\n\nold\n'));
  return { home, config, dir, write, log, fire, step: (env) => fire('PostToolUse', { tool_name: 'Bash' }, env) };
}

/** A folder with these tools and nothing else, for PATH. */
function tools(home, names, node) {
  const bin = fs.mkdtempSync(path.join(home, 'bin-'));
  for (const name of names) fs.symlinkSync(execFileSync('/bin/sh', ['-c', `command -v ${name}`], { encoding: 'utf8' }).trim(), path.join(bin, name));
  if (node) fs.writeFileSync(path.join(bin, 'node'), node, { mode: 0o755 });
  return bin;
}

test('an edit reaches the chat at its next step, once', (t) => {
  const w = world(t);
  assert.equal(w.step(), null);
  w.write('# Probe\n\nnew\n');
  assert.match(w.step(), /\/probe skill has changed[\s\S]*- old\n\+ new$/);
  assert.equal(w.step(), null);
});

test('an edit reaches the chat at the next prompt', (t) => {
  const w = world(t);
  w.write('# Probe\n\nnew\n');
  assert.match(w.fire('UserPromptSubmit', { prompt: 'go on' }), /- old\n\+ new$/);
});

test('a compaction and the reload after it each say what has changed', (t) => {
  const w = world(t);
  w.write('# Probe\n\nnew\n');
  assert.match(w.fire('SessionStart', { source: 'compact' }), /- old\n\+ new$/);
  w.log(load(w.dir, '# Probe\n\nold\n'), boundary, kept('reloadTexts', w.dir, '# Probe\n\nold\n'));
  assert.match(w.fire('PostToolUse', { tool_name: 'Skill', tool_input: { skill: 'probe' }, tool_use_id: 'c9' }), /this reload is an old copy[\s\S]*- old\n\+ new$/);
});

test('a skill file that is a link to a private file: the chat gets its path and none of its text', (t) => {
  const w = world(t);
  assert.equal(w.step(), null);
  const file = path.join(w.dir, 'SKILL.md');
  fs.writeFileSync(path.join(w.home, 'credentials'), '# Probe\n\nkey = SECRET\n');
  fs.rmSync(file);
  fs.symlinkSync(path.join(w.home, 'credentials'), file);
  const note = w.step();
  assert.ok(note.includes(file) && !note.includes('SECRET'), note);
  assert.equal(w.step(), null);
});

test('silent when a chat starts, and when there is nothing to read', (t) => {
  const w = world(t);
  w.write('# Probe\n\nnew\n');
  assert.equal(w.fire('SessionStart', { source: 'startup' }), null);
  assert.equal(w.fire('PostToolUse', { tool_name: 'Bash', transcript_path: '/nonexistent' }), null);
});

test('silent beside the whole harness, but only when its settings run the same check', (t) => {
  const w = world(t);
  const there = path.join(w.config, 'hooks', 'PostToolUse');
  fs.mkdirSync(there, { recursive: true });
  fs.writeFileSync(path.join(there, 'skill-watch.js'), '');
  w.write('# Probe\n\nnew\n');
  const settings = path.join(w.config, 'settings.json');
  fs.writeFileSync(settings, JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ command: '"$HOME/.claude/hooks/PostToolUse/skill-watch.js"' }] }] } }));
  assert.equal(w.step(), null);
  fs.writeFileSync(settings, '{}');
  assert.match(w.step(), /- old\n\+ new$/, 'files that nothing runs do not count');
});

test('beside a hov-stack from before #2194, which speaks after a compaction, only the edits in between are told here', (t) => {
  const w = world(t);
  fs.writeFileSync(path.join(w.config, 'settings.json'), JSON.stringify({ hooks: { SessionStart: [{ hooks: [{ command: '"$HOME/.claude/hooks/SessionStart/compact-skills.js"' }] }] } }));
  w.write('# Probe\n\nnew\n');
  assert.equal(w.fire('SessionStart', { source: 'compact' }), null);
  assert.equal(w.step(), null, 'it has been told there');
  w.write('# Probe\n\nnewer\n');
  assert.match(w.step(), /- old\n\+ newer$/);
});

test('without a usable Node the user is told when a chat starts, and no step fails', (t) => {
  const w = world(t);
  w.write('# Probe\n\nnew\n');
  const old = `#!/bin/sh\nexec "${process.execPath}" -e 'Object.defineProperty(process, "versions", { value: { node: "16.20.2" } }); process.argv.splice(1, 0, ""); require(process.argv[2])' "$@"\n`;
  for (const node of [undefined, old, '#!/bin/sh\nexit 126\n']) {
    const env = { PATH: tools(w.home, ['sh', 'tr'], node) };
    assert.match(w.fire('SessionStart', { source: 'startup' }, env), /needs Node\.js 18 or later/);
    assert.equal(w.step(env), null);
  }
  const shims = path.join(w.home, 'mise', 'shims');
  fs.mkdirSync(shims, { recursive: true });
  fs.symlinkSync(process.execPath, path.join(shims, 'node'));
  assert.match(w.step({ PATH: `${shims}:${tools(w.home, ['sh', 'tr'], old)}` }), /- old\n\+ new$/, 'a newer one behind a shim is tried');
});
