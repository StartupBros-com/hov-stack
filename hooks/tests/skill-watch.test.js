'use strict';
/** PostToolUse/skill-watch.js and UserPromptSubmit/skill-watch-prompt.js: a chat hears of a change to a skill that it holds. */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');
const { mkTmp, rmTmp } = require('./lib/harness');
const { MAX_DIFF, run } = require('../PostToolUse/skill-refresh.js');

const HOOKS = path.resolve(__dirname, '..');
// The skill-refresh plugin has a launcher of its own, which has to start node in the same cases:
// tests/skill-refresh-plugin.test.sh names it here and runs the two launcher tests again.
const PLUGIN = process.env.SKILL_REFRESH_PLUGIN;
const launcher = (hook) => (PLUGIN ? [path.join(PLUGIN, 'hooks', 'run.sh'), 'watch'] : [path.join(HOOKS, 'bin', 'node-hook'), path.join(HOOKS, hook)]);
const boundary = { type: 'system', subtype: 'compact_boundary' };
const text = (dir, body) => `Base directory for this skill: ${dir}\n\n${body}`;
const load = (dir, body, head = '') => ({ type: 'user', isMeta: true, sourceToolUseID: 'c0', message: { role: 'user', content: [{ type: 'text', text: head + text(dir, body) }] } });
const kept = (dir, body, name = 'probe') => ({ type: 'attachment', attachment: { type: 'invoked_skills', skills: [{ name, content: text(dir, body) }] } });
const toReplay = (dir, body, name = 'probe') => ({ type: 'attachment', attachment: { type: 'invoked_skills', skills: [], reloadTexts: [{ name, content: text(dir, body) }] } });

/** A chat with its transcript, its skills and its own settings folder. `step` is a tool call; notes come back as text or null. */
function world(t) {
  const root = mkTmp('skill-watch-');
  const before = process.env.CLAUDE_CONFIG_DIR;
  process.env.CLAUDE_CONFIG_DIR = root;
  t.after(() => {
    if (before === undefined) delete process.env.CLAUDE_CONFIG_DIR;
    else process.env.CLAUDE_CONFIG_DIR = before;
    rmTmp(root);
  });
  const transcript = path.join(root, 't.jsonl');
  const state = (ext) => path.join(root, 'run', 'skill-watch', `s1.${ext}`);
  const skill = (body, name = 'probe', dir = path.join(root, 'skills', name)) => {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'SKILL.md'), `---\nname: ${name}\ndescription: d\n---\n\n${body}`);
    return dir;
  };
  const log = (...rows) => fs.writeFileSync(transcript, rows.map((r) => `${JSON.stringify(r)}\n`).join(''));
  const input = (extra) => ({ session_id: 's1', transcript_path: transcript, hook_event_name: 'PostToolUse', tool_name: 'Bash', tool_input: { command: 'ls' }, ...extra });
  const ask = (payload, watch) => {
    const raw = JSON.stringify(payload);
    const out = run(raw, watch);
    if (out === raw) return null;
    const o = JSON.parse(out).hookSpecificOutput;
    assert.equal(o.hookEventName, payload.hook_event_name);
    return o.additionalContext;
  };
  return {
    root, state, skill, log, input,
    step: (extra) => ask(input(extra), true),
    prompt: (prompt) => ask(input({ hook_event_name: 'UserPromptSubmit', tool_name: undefined, tool_input: undefined, prompt }), true),
    call: () => ask(input({ tool_name: 'Skill', tool_input: { skill: 'probe' }, tool_use_id: 'c9' })),
    compacted: () => ask(input({ hook_event_name: 'SessionStart', tool_name: undefined, source: 'compact' })),
    settle: () => fs.utimesSync(state('new'), new Date(Date.now() - 60000), new Date(Date.now() - 60000)),
  };
}

test('skill-watch: a change is told once, at the next step or prompt, from the copy that the chat holds', (t) => {
  const w = world(t);
  const dir = w.skill('# Probe\n\n## Rent\n\nby hand\nkeep\n');
  w.log(load(dir, '# Probe\n\n## Rent\n\nby hand\nkeep\n'));
  assert.equal(w.step(), null, 'nothing has changed');
  w.skill('# Probe\n\n## Rent\n\nuse up\nkeep\n');
  const note = w.step();
  assert.ok(note.startsWith('The file of the /probe skill has changed since this chat loaded it'), note);
  assert.ok(note.endsWith('In "## Rent":\n- by hand\n+ use up'), note);
  assert.equal(w.step(), null, 'told once');
  assert.equal(w.prompt('go on'), null, 'and not at the next prompt either');
  w.skill('# Probe\n\n## Rent\n\nuse each\nkeep\n');
  assert.ok(w.prompt('go on').endsWith('- by hand\n+ use each'), 'the second change starts from the loaded text, which is what the chat has');
  w.skill('# Probe\n\n## Rent\n\nby hand\nkeep\n');
  assert.match(w.step(), /^Back to the text that this chat loaded, .*: \/probe\.$/);
  assert.equal(w.step(), null);
});

test('skill-watch: silent for a subagent, a Skill call, the chat\'s own edit, and no usable session', (t) => {
  const w = world(t);
  const dir = w.skill('# Probe\n\nnew\n');
  w.log(load(dir, '# Probe\n\nold\n'));
  assert.equal(w.step({ agent_id: 'sub-1' }), null);
  assert.equal(w.step({ tool_name: 'Skill', tool_input: { skill: 'probe' } }), null);
  for (const session_id of [undefined, '', '../x']) assert.equal(w.step({ session_id }), null);
  assert.ok(!fs.existsSync(w.state('files')), 'none of them counts as a look');
  assert.equal(w.step({ tool_name: 'Edit', tool_input: { file_path: path.join(dir, 'SKILL.md') } }), null);
  assert.equal(w.step(), null, 'its own edit is not told later');
  w.skill('# Probe\n\nnewer\n');
  assert.ok(w.step({ tool_name: 'Read', tool_input: { file_path: path.join(dir, 'SKILL.md'), limit: 1 } }).endsWith('- old\n+ newer'), 'a read may be of one line');
});

test('skill-watch: a skill with named arguments gets a read reminder once per edit', (t) => {
  const w = world(t);
  const dir = w.skill('');
  const file = path.join(dir, 'SKILL.md');
  const write = (verb) => fs.writeFileSync(file, `---\nname: probe\narguments: [issue]\n---\n\n${verb} $issue\n`);
  write('fix');
  w.log(load(dir, 'fix 713\n'));
  assert.equal(w.step(), null, 'no comparison with a filled-in argument');
  assert.equal(w.prompt('go on'), null);
  write('inspect');
  const note = w.prompt('go on');
  assert.match(note, /^What this context says of these skills may be old: \/probe \(.*Read the file/);
  assert.ok(note.includes(file));
  assert.doesNotMatch(note, /713|inspect|\$issue/);
  assert.equal(w.step(), null, 'already told');
  write('review');
  assert.equal(w.step(), note, 'a new fingerprint prompts another read');
  write('resolve');
  assert.equal(w.step({ tool_name: 'Edit', tool_input: { file_path: file } }), null);
  assert.equal(w.step(), null, 'its own edit is not told later');
});

test('skill-watch: dropping arguments does not turn a filled-in copy into a diff', (t) => {
  const w = world(t);
  const dir = w.skill('');
  const file = path.join(dir, 'SKILL.md');
  fs.writeFileSync(file, '---\narguments: [issue]\n---\nfix $issue\n');
  w.log(load(dir, 'fix 713\n'));
  assert.equal(w.step(), null);
  assert.equal(w.compacted(), null);
  w.skill('inspect the next issue\n');
  for (const note of [w.step(), w.compacted()]) {
    assert.ok(note.includes(file));
    assert.doesNotMatch(note, /713|inspect/);
  }
  w.log(boundary, toReplay(dir, 'fix 713\n'));
  const replay = w.call();
  assert.ok(replay.includes(file));
  assert.doesNotMatch(replay, /713|inspect/);
});

test('skill-watch: a named skill keeps its baseline across a plugin update and rollback', (t) => {
  const w = world(t);
  const root = (v) => path.join(w.root, 'plugins', 'cache', 'market', 'pack', v);
  const install = (v) => fs.writeFileSync(path.join(w.root, 'plugins', 'installed_plugins.json'), JSON.stringify({ plugins: { 'pack@market': [{ installPath: root(v) }] } }));
  const make = (v, verb) => {
    const dir = w.skill('', 'probe', path.join(root(v), 'skills', 'probe'));
    fs.writeFileSync(path.join(dir, 'SKILL.md'), `---\narguments: [issue]\n---\n${verb} $issue\n`);
    return dir;
  };
  const old = make('1.0.0', 'fix');
  install('1.0.0');
  w.log(load(old, 'fix 713\n'));
  assert.equal(w.step(), null);
  const next = make('1.1.0', 'inspect');
  install('1.1.0');
  const note = w.step();
  assert.ok(note.includes(next));
  assert.doesNotMatch(note, /713|inspect/);
  assert.equal(w.step(), null);
  install('1.0.0');
  assert.ok(w.step().includes(old));
  assert.equal(w.step(), null);
  const same = make('1.2.0', 'fix');
  install('1.2.0');
  assert.ok(w.step().includes(same), 'even the same text now refers to a different folder');
  assert.equal(w.step(), null);
});

test('skill-watch: a real load resets the named baseline, a replay does not', (t) => {
  const w = world(t);
  const dir = w.skill('');
  const file = path.join(dir, 'SKILL.md');
  const write = (v) => fs.writeFileSync(file, `---\narguments: [issue]\n---\n${v} $issue\n`);
  write('fix');
  w.log(load(dir, 'fix 713\n'));
  assert.equal(w.step(), null);
  write('inspect');
  assert.ok(w.compacted().includes(file));
  assert.equal(w.step(), null, 'compaction already told it');
  w.log({ ...load(dir, 'inspect 713\n'), sourceToolUseID: 'c1' });
  assert.equal(w.step(), null, 'the second Skill call read the current file');
  assert.equal(w.compacted(), null);
  write('fix');
  w.log(boundary, toReplay(dir, 'inspect 713\n'));
  assert.ok(w.call().includes(file), 'the replay of inspect is old after rollback');
  w.log(boundary, toReplay(dir, 'inspect 713\n'), load(dir, 'inspect 713\n', '(Reload of /probe: nothing was run.)\n\n'));
  assert.equal(w.step(), null, 'the replay already told it');
  w.skill('plain\n');
  assert.doesNotMatch(w.step(), /713|plain/);
  w.log({ ...load(dir, 'plain\n'), sourceToolUseID: 'c2' });
  assert.equal(w.step(), null);
  w.skill('new\n');
  assert.match(w.step(), /- plain\n\+ new/);
});

test('skill-watch: a new load can lose its argument header before its first check', (t) => {
  const w = world(t);
  const dir = w.skill('');
  const file = path.join(dir, 'SKILL.md');
  fs.writeFileSync(file, '---\narguments: [issue]\n---\nfix $issue\n');
  w.log(load(dir, 'fix 713\n'));
  assert.equal(w.step(), null);
  w.log({ ...load(dir, 'fix 919\n'), sourceToolUseID: 'c1' });
  w.skill('fix $1\n');
  assert.doesNotMatch(w.step(), /919|\$1/);
  w.skill('plain\n');
  const note = w.step();
  assert.ok(note.includes(file));
  assert.doesNotMatch(note, /919|plain/);
  assert.equal(w.step(), null);
});

test('skill-watch: compaction can see a new load before the next step', (t) => {
  const w = world(t);
  const dir = w.skill('');
  const file = path.join(dir, 'SKILL.md');
  const write = (v) => fs.writeFileSync(file, `---\narguments: [issue]\n---\n${v} $issue\n`);
  write('fix');
  w.log(load(dir, 'fix 713\n'));
  assert.equal(w.step(), null);
  write('inspect');
  w.log({ ...load(dir, 'inspect 713\n'), sourceToolUseID: 'c1' });
  assert.equal(w.compacted(), null);
  write('fix');
  w.log(boundary, toReplay(dir, 'inspect 713\n'));
  const replay = w.call();
  assert.ok(replay.includes(file));
  assert.doesNotMatch(replay, /713|inspect/);
});

test('skill-watch: a later note withdraws an earlier one, and what cannot be compared is not called the same', (t) => {
  const w = world(t);
  const dir = w.skill('# Probe\n\na\nb\nalways use --force\n');
  w.log(load(dir, '# Probe\n\na\nb\n'));
  assert.match(w.step(), /\+ always use --force/);
  w.skill('# Probe\n\na\nb\nc\n');
  assert.match(w.step(), /an earlier note about it no longer holds\.\n\n.*\+ c$/s);
  fs.writeFileSync(path.join(dir, 'SKILL.md'), '---\nname: probe\narguments: [issue]\n---\n\n# Probe\n\nfix $issue\n');
  assert.match(w.step(), /^What this context says of these skills may be old: .*Read the file/, 'the earlier note must not stand');
});

test('skill-watch: a look that ran out of time is no news to withdraw, and the next look says what has changed', (t) => {
  const w = world(t);
  const dir = w.skill('# Probe\n\nold\n');
  const file = path.join(dir, 'SKILL.md');
  w.log(load(dir, '# Probe\n\nold\n'));
  const late = { step: () => run(JSON.stringify(w.input()), true, -1), compacted: () => run(JSON.stringify(w.input({ hook_event_name: 'SessionStart', tool_name: undefined, source: 'compact' })), false, -1) };
  for (const [what, look] of Object.entries(late)) {
    fs.rmSync(w.state('files'), { force: true });
    assert.match(look(), /may be old/, what);
    fs.writeFileSync(file, `---\nname: probe\ndescription: ${what}\n---\n\n# Probe\n\nold\n`);
    assert.equal(w.step(), null, `${what}: nothing was told, so there is nothing to drop`);
  }
  late.step();
  w.skill('# Probe\n\nnew\n');
  assert.ok(w.step().endsWith('- old\n+ new'));
});

test('skill-watch: what a reload or a compaction has told is not told again', (t) => {
  const w = world(t);
  const dir = w.skill('# Probe\n\nnew\n');
  w.log(boundary, toReplay(dir, '# Probe\n\nold\n'));
  assert.equal(w.step(), null, 'a text that is kept for a reload is not in context');
  assert.match(w.call(), /in this reload is an old copy/);
  w.log(boundary, toReplay(dir, '# Probe\n\nold\n'), load(dir, '# Probe\n\nold\n', '(Reload of /probe: nothing was run.)\n\n'));
  assert.equal(w.step(), null);
  w.skill('# Probe\n\nnewer\n');
  w.log(load(dir, '# Probe\n\nold\n'));
  assert.ok(w.compacted().endsWith('- old\n+ newer'));
  w.log(load(dir, '# Probe\n\nold\n'), boundary, kept(dir, '# Probe\n\nold\n'));
  assert.equal(w.step(), null);
});

test('skill-watch: a skill loaded later is watched, also when its text reaches the transcript late', (t) => {
  const w = world(t);
  w.log({ type: 'user', message: { content: 'hello' } });
  assert.equal(w.step(), null);
  const dir = w.skill('# Probe\n\nold\n');
  assert.equal(w.call(), null);
  assert.equal(w.step(), null, 'a step beside the Skill call, before the text is written');
  w.log(load(dir, '# Probe\n\nold\n'));
  w.skill('# Probe\n\nnew\n');
  w.settle();
  assert.ok(w.step().endsWith('- old\n+ new'));
  assert.ok(!fs.existsSync(w.state('new')), 'settled: the shell decides from here');
  assert.equal(w.prompt('/other do it'), null);
  assert.ok(fs.existsSync(w.state('new')), 'a typed skill makes no Skill call');
});

test('skill-watch: a long change gives the path, and several changes share the room', (t) => {
  const w = world(t);
  const long = (word) => `# P\n\n${`${word} is a line of this page\n`.repeat(170)}`;
  const names = ['one', 'two', 'three'];
  w.log(...names.map((n) => load(w.skill(long('new'), n), long('old'))));
  const note = w.step();
  assert.match(note, /^Changed since .*\/one \(.*\/two \(.*\/three \(.*Read the file/, 'each of them is over the room by itself');
  assert.ok(note.length < 1000);
  const rows = names.map((n) => load(w.skill(`# P\n\n${'n'.repeat(3000)}\n`, n), `# P\n\n${'o'.repeat(50)}\n`));
  w.log(...rows);
  const shared = w.step();
  assert.equal(shared.match(/^\+ n+$/gm).length, 2);
  assert.match(shared, /Changed since .*three\/SKILL\.md/s);
  const many = Array.from({ length: 14 }, (_, i) => `s${i}`);
  w.log(...many.map((n, i) => load(w.skill(`# P\n\n${'n'.repeat(i ? 900 : MAX_DIFF - 200)}\n`, n), '# P\n\nold\n')));
  const all = w.step();
  for (const n of many) assert.ok(all.includes(`/${n} `), n);
  assert.ok(shared.length < 10000 && all.length < 10000, `Claude Code cuts at 10,000 characters: ${shared.length} ${all.length}`);
});

test('skill-watch: a copy that a compaction cut is judged by the part that is here, and says so', (t) => {
  const w = world(t);
  const cut = '\n\n[... skill content truncated for compaction';
  const dir = w.skill('# Probe\n\nONE\ntwo\nthree\nfour\n');
  w.log(boundary, kept(dir, `# Probe\n\none\ntwo\nthr${cut}`));
  assert.match(w.step(), /in the part that is still here/);
  w.skill('# Probe\n\none\ntwo\nthree\nFOUR\n');
  const settled = /^What this context says of these skills may be old: \/probe \(.*Read the file/;
  assert.match(w.step(), settled, 'an earlier note may be about text that is cut now');
  assert.equal(w.step(), null);
});

test('skill-watch: past the cut, a compaction\'s note is neither confirmed nor withdrawn, and an untold change waits', (t) => {
  const w = world(t);
  const cut = '\n\n[... skill content truncated for compaction';
  const page = (b, rent) => `# Probe\n\na\n${b}\nc\n${rent}\n`;
  const dir = w.skill(page('b', 'rent'));
  const after = [boundary, kept(dir, `# Probe\n\na\nb\nc${cut}`)];
  w.log(...after);
  w.step();
  w.skill(page('b', 'rent slowly'));
  assert.equal(w.step(), null, 'nothing was said of that part, and the cut text says how to get it back');
  for (const next of [page('b', 'rent --force-all'), page('b', 'rent'), page('B2', 'rent --force')]) {
    w.skill(page('b', 'rent --force'));
    w.log(load(dir, page('b', 'rent')));
    assert.match(w.compacted(), /\+ rent --force$/);
    w.log(...after);
    assert.equal(w.step(), null);
    w.skill(next);
    const note = w.step();
    assert.match(note, /^What this context says of these skills may be old: .*Read the file/);
    assert.doesNotMatch(note, /no longer holds|same as|Back to/);
  }
});

test('skill-watch: an update of a skill\'s plugin is seen in the list of installed plugins', (t) => {
  const w = world(t);
  const root = (v) => path.join(w.root, 'plugins', 'cache', 'market', 'pack', v);
  const install = (v) => fs.writeFileSync(path.join(w.root, 'plugins', 'installed_plugins.json'), JSON.stringify({ plugins: { 'pack@market': [{ installPath: root(v), lastUpdated: '2026-12-01' }] } }));
  const at = (v) => path.join(root(v), 'skills', 'probe');
  w.skill('# Probe\n\nold\n', 'probe', at('1.0.0'));
  install('1.0.0');
  w.log(load(at('1.0.0'), '# Probe\n\nold\n'));
  assert.equal(w.step(), null);
  assert.ok(fs.readFileSync(w.state('files'), 'utf8').includes('installed_plugins.json'));
  w.skill('# Probe\n\nnew\n', 'probe', at('1.1.0'));
  install('1.1.0');
  const note = w.step();
  assert.ok(note.includes(`Version 1.1.0 of its plugin is installed now, and its base directory is ${at('1.1.0')}.`), note);
  assert.ok(note.endsWith('- old\n+ new'));
});

test('skill-watch: a skill that is a link is seen when it points elsewhere, also at older files', (t) => {
  const w = world(t);
  const age = (dir) => { for (const p of [path.join(dir, 'SKILL.md'), dir]) fs.utimesSync(p, new Date(1e12), new Date(1e12)); };
  age(w.skill('# Probe\n\nold\n', 'probe', path.join(w.root, 'a')));
  age(w.skill('# Probe\n\nnew\n', 'probe', path.join(w.root, 'b')));
  const link = path.join(w.root, 'skills', 'probe');
  fs.mkdirSync(path.dirname(link));
  fs.symlinkSync('../a', link);
  fs.utimesSync(path.dirname(link), new Date(1e12), new Date(1e12));
  w.log(load(link, '# Probe\n\nold\n'));
  assert.equal(w.step(), null);
  fs.unlinkSync(link);
  fs.symlinkSync('../b', link);
  assert.ok((w.step() || '').endsWith('- old\n+ new'));
});

test('skill-watch: steps that end together tell the chat once', async (t) => {
  const w = world(t);
  w.log(load(w.skill('# Probe\n\nnew\n'), '# Probe\n\nold\n'));
  const one = () => new Promise((done) => {
    const p = spawn('sh', launcher('PostToolUse/skill-watch.js'), { env: { ...process.env, CLAUDE_CONFIG_DIR: w.root } });
    let out = '';
    p.stdout.on('data', (d) => { out += d; });
    p.on('close', () => done(out));
    p.stdin.end(JSON.stringify(w.input()));
  });
  const all = await Promise.all(Array.from({ length: 8 }, one));
  assert.equal(all.filter(Boolean).length, 1, JSON.stringify(all));
});

test('skill-watch: the launcher starts node exactly when there is something to look at', (t) => {
  const w = world(t);
  const bin = path.join(w.root, 'bin');
  fs.mkdirSync(bin);
  fs.writeFileSync(path.join(bin, 'node'), '#!/bin/sh\necho started\n', { mode: 0o755 });
  const dir = w.skill('# Probe\n\nold\n');
  w.log(load(dir, '# Probe\n\nold\n'));
  const shells = ['sh', 'dash', 'bash'].filter((s) => spawnSync(s, ['-c', ':']).status === 0);
  const starts = (extra, hook = 'PostToolUse/skill-watch.js') => {
    const got = shells.map((s) => spawnSync(s, launcher(hook), {
      input: JSON.stringify(w.input(extra)), encoding: 'utf8', env: { ...process.env, CLAUDE_CONFIG_DIR: w.root, PATH: `${bin}:/usr/bin:/bin`, HOV_NATIVE_HOOKS: '0' },
    }));
    for (const r of got) assert.equal(r.stderr, '');
    assert.equal(new Set(got.map((r) => r.stdout)).size, 1, `${shells} disagree`);
    return got[0].stdout === 'started\n';
  };
  const back = (p, seconds) => fs.utimesSync(p, new Date(Date.now() - seconds * 1000), new Date(Date.now() - seconds * 1000));
  const quiet = () => {
    for (const p of [path.join(dir, 'SKILL.md'), dir, path.dirname(dir)]) back(p, 60);
    back(w.state('files'), 30);
  };
  assert.ok(starts(), 'the first look');
  assert.equal(w.step(), null);
  quiet();
  assert.ok(!starts(), 'nothing is newer');
  assert.ok(!starts({ prompt: 'go on' }, 'UserPromptSubmit/skill-watch-prompt.js'));
  assert.ok(starts({ prompt: '/probe' }, 'UserPromptSubmit/skill-watch-prompt.js'), 'a typed skill');
  assert.ok(starts({ prompt: '\n/probe' }, 'UserPromptSubmit/skill-watch-prompt.js'));
  assert.ok(starts({ session_id: 'another' }), 'another chat has its own list');
  assert.ok(starts({ session_id: '../s1' }), 'no path from an odd id: node answers');
  back(path.join(dir, 'SKILL.md'), 5);
  assert.ok(starts(), 'the file is newer');
  assert.ok(starts({ session_id: undefined }), 'no id: node answers');
  assert.ok(!starts({ agent_id: 'sub-1' }));
  assert.ok(!starts({ tool_name: 'Skill' }));
  quiet();
  const from = Date.now();
  assert.ok(!starts({ tool_response: 'x'.repeat(200000) }));
  assert.ok(Date.now() - from < 1500 * shells.length, 'a long answer from a tool does not slow the shell down');
  back(dir, 5);
  assert.ok(starts(), 'the folder is newer');
  quiet();
  fs.writeFileSync(w.state('new'), '');
  assert.ok(starts(), 'a skill was loaded');
});

test('skill-watch: registered for every step and every prompt', () => {
  const { hooks } = JSON.parse(fs.readFileSync(path.join(HOOKS, '..', 'settings.json'), 'utf8'));
  const on = (event, file) => hooks[event].filter((e) => e.hooks.some((h) => h.command.includes(`/${event}/${file}`))).map((e) => e.matcher);
  assert.deepEqual([on('PostToolUse', 'skill-watch.js'), on('UserPromptSubmit', 'skill-watch-prompt.js')], [['*'], [undefined]]);
});
