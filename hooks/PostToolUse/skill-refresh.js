#!/usr/bin/env node
/**
 * PostToolUse (matcher `Skill`) hook: tell a chat what has changed in a skill since it loaded it.
 * SessionStart/compact-skills.js runs the same code after a compaction, and PostToolUse/skill-watch.js and
 * UserPromptSubmit/skill-watch-prompt.js run it after every step and at every prompt.
 *
 * Claude Code re-reads SKILL.md when a skill is loaded again, with one exception. After a compaction that cut
 * the skill's text short, the next Skill call replays the text kept in the transcript, headed "(Reload of
 * /<name>: nothing was run. Below is the text loaded earlier in this conversation", and never looks at the
 * file. Only a second call reads it. A long chat loads a skill about once per compaction, so it can keep its
 * first copy for days. Reproduced on 2.1.358 on 2026-12-30, with a real and with a linked skill folder. In our
 * own transcripts 2,422 of 2,422 such replays repeated the earlier text, and 1,032 of the 1,762 that could be
 * checked against git were out of date. Reported upstream as anthropics/claude-code#116135.
 *
 * A skill short enough to survive a compaction whole stays in context as its old text, and nothing reloads it.
 * That is what the SessionStart note is for. The record of what will be replayed is written after SessionStart
 * hooks run, so the note goes by the stretch of transcript before the compaction.
 *
 * A skill that changes while its text is in context gets no word from Claude Code either. The watch compares the
 * file with the text in the transcript, so what it says always starts from the copy that the chat holds. To cost
 * nothing on the other calls it keeps a list of the files to look at, whose own time is that of the last look;
 * hooks/bin/node-hook compares the times in the shell and starts node only when a file is newer.
 * tools/skill-freshness is the benchmark that this was chosen by.
 *
 * What it shows goes into the chat past any permission rule, and a project's files can be written by a stranger. So
 * it shows lines only from a SKILL.md that the user keeps among their own skills and plugins, or that really lies in
 * the project, or above it where Claude Code looks for skills too (ours() below). A link to anything else is only named: the chat has to open it with Read, where the
 * rules hold. Reading and comparing have a limit each, so that no file can hold up a step.
 *
 *   consumer     the chat that is about to follow the skill.
 *   gate         none: it adds context, and any error prints nothing.
 *   delete-when  a Skill call after a compaction returns the file as it is.
 */
'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { loadState, updateState } = require('../lib/session-state');
const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');

const BOUNDARY = '"subtype":"compact_boundary"';
const BASE = 'Base directory for this skill: ';
const CHUNK = 1 << 20;
const MAX_BYTES = 64 * CHUNK;
const MAX_DIFF = 8000; // Claude Code cuts a hook's context at 10,000 characters
const MAX_NOTE = 9400; // room for all that one hook says
const MAX_CELLS = 4e6;
const MAX_PAGE = 1 << 20; // no skill is this long
const MAX_MS = 3000; // for all the comparing that one step does
const MAX_LINE = 20000; // with something filled in: looking for its parts takes time by the square of its length
const CONTROL = /[\u0000-\u001f\u007f\u0085\u2028\u2029]/; // in a name or a path it could pass for a line of the note
const SETTLE_MS = 20000; // a skill's text reaches the transcript after the hooks of its Skill call have run
const KEEP_MS = 14 * 24 * 3600 * 1000;
const SESSION_ID = /^[A-Za-z0-9_-]{1,80}$/;
// What Claude Code fills in when it loads a skill: such a line never equals its line in the file.
const FILLED = /\$ARGUMENTS|\$\d+|\$\{(?:CLAUDE_[A-Z_]+|user_config\.[\w.-]+)\}/;
// Filled in with any number of lines: the request, or the output of a command that the skill runs on loading.
const SPREADS = /\$ARGUMENTS|(?:^|\s)!`/;
const RUNS = /^\s*```!/; // opens a block of such commands
const spreads = (line) => SPREADS.test(line) || (FILLED.test(line) && !line.replace(new RegExp(FILLED.source, 'g'), '').trim());
const CUT = '\n\n[... skill content truncated for compaction';

/** The transcript's stretches between compactions, newest first, each as an array of lines. */
function* stretches(file) {
  const fd = fs.openSync(file, 'r');
  try {
    let end = fs.fstatSync(fd).size;
    const stop = Math.max(0, end - MAX_BYTES);
    let rest = Buffer.alloc(0); // the start of a line whose beginning is in an earlier chunk
    let lines = [];
    while (end > stop) {
      const start = Math.max(stop, end - CHUNK);
      const chunk = Buffer.alloc(end - start);
      fs.readSync(fd, chunk, 0, chunk.length, start);
      end = start;
      const buf = Buffer.concat([chunk, rest]);
      const cut = start === 0 ? 0 : buf.indexOf(10) + 1;
      if (start !== 0 && cut === 0) {
        rest = buf;
        continue;
      }
      rest = buf.subarray(0, cut);
      const got = buf.toString('utf8', cut).split('\n');
      for (let i = got.length - 1; i >= 0; i -= 1) {
        if (got[i].includes(BOUNDARY)) {
          yield lines.reverse();
          lines = [];
        } else if (got[i].includes(BASE)) {
          lines.push(got[i]);
        }
      }
    }
    yield lines.reverse();
  } finally {
    fs.closeSync(fd);
  }
}

function parsed(text) {
  const at = typeof text === 'string' ? text.indexOf(BASE) : -1;
  // Only the reload heading may come before it: a page that quotes a skill is not a load of it.
  if (at < 0 || (at > 0 && !text.startsWith('(Reload of /'))) return null;
  const line = text.indexOf('\n', at);
  if (line < 0) return null;
  const dir = text.slice(at + BASE.length, line).trim();
  // Claude Code writes the whole path.
  return path.isAbsolute(dir) && !CONTROL.test(dir) ? { dir, body: text.slice(line + 1) } : null;
}

/** The contents of a file. Throws at a pipe or a device, which could hold the step up, and at one too long to be a page. */
function page(file) {
  const { O_RDONLY, O_NONBLOCK = 0, O_NOCTTY = 0 } = fs.constants;
  const fd = fs.openSync(file, O_RDONLY | O_NONBLOCK | O_NOCTTY);
  try {
    if (!fs.fstatSync(fd).isFile()) throw new Error('not a page');
    // Not by the size it gives: a file in /proc says 0 and can go on for ever.
    const parts = [];
    for (let left = MAX_PAGE; ;) {
      const part = Buffer.alloc(1 << 16);
      const n = fs.readSync(fd, part, 0, part.length, null);
      if (!n) return Buffer.concat(parts);
      left -= n;
      if (left < 0) throw new Error('not a page');
      parts.push(part.subarray(0, n));
    }
  } finally {
    fs.closeSync(fd);
  }
}

const configDir = () => path.resolve(process.env.CLAUDE_CONFIG_DIR || path.join(process.env.HOME || os.homedir(), '.claude'));
const pluginsDir = () => path.resolve(process.env.CLAUDE_CODE_PLUGIN_CACHE_DIR || path.join(configDir(), 'plugins'));
const pluginList = () => path.join(pluginsDir(), 'installed_plugins.json');
const within = (parent, child) => {
  const rel = path.relative(parent, child);
  return rel !== '..' && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel);
};

/** Whether the lines of the skill in `dir`, whose file really is `file`, may be shown to a chat that works in `cwd`. */
function ours(dir, file, cwd) {
  if (path.basename(file).toLowerCase() !== 'skill.md') return false;
  const at = path.resolve(dir);
  const mine = [path.join(configDir(), 'skills'), pluginsDir()];
  if (mine.some((d) => within(d, at) || within(real(d), at))) return true; // the user's own links may lead anywhere
  const above = /^(.*)[\\/]\.claude[\\/]skills[\\/]/.exec(at);
  const of = above && real(above[1]);
  for (const root of [cwd, process.env.CLAUDE_PROJECT_DIR].filter((d) => typeof d === 'string' && path.isAbsolute(d)).map(real)) {
    // A chat opened in the home folder, or above it, is not working on everything in it, nor on what a project there links to.
    const wide = within(root, real(os.homedir()));
    if (!wide && within(root, file)) return true;
    if (wide && above && of !== path.resolve(above[1])) continue;
    // A chat also gets the skills of the folders above the one it works in, and of those below when it goes there.
    if (above && (within(of, root) || within(root, of)) && within(of, file)) return true;
  }
  return false;
}

/**
 * What this stretch says about skills, oldest first: {dir, body} with `name` and `replay` from the record of a
 * compaction, or with `load` for text that was handed over, and its `call` unless the user typed the skill.
 */
function copies(lines) {
  const found = [];
  for (const line of lines) {
    let r;
    try {
      r = JSON.parse(line);
    } catch {
      continue;
    }
    const a = r.attachment;
    if (r.type === 'attachment' && a && a.type === 'invoked_skills') {
      for (const [list, replay] of [[a.skills, false], [a.reloadTexts, true]]) {
        for (const s of Array.isArray(list) ? list : []) {
          const p = parsed(s && s.content);
          if (p && !CONTROL.test(s.name)) found.push({ ...p, name: s.name, replay });
        }
      }
    } else if (r.type === 'user' && r.isMeta && r.message) {
      const c = r.message.content;
      for (const x of Array.isArray(c) ? c : [{ text: c }]) {
        const p = parsed(x && x.text);
        if (p) found.push({ ...p, load: true, call: r.sourceToolUseID,
          loadId: x.text.startsWith(BASE) ? r.uuid || r.sourceToolUseID : undefined });
      }
    }
  }
  return found;
}

/** Where the skill in `dir` lives now: a plugin's folder is one version of it, and an update adds another. */
function currentDir(dir, cwd) {
  const m = /^(.*[\\/]plugins)[\\/]cache[\\/]([^\\/]+)[\\/]([^\\/]+)[\\/]([^\\/]+)([\\/].*)?$/.exec(dir);
  if (!m || real(path.resolve(m[1])) !== real(pluginsDir())) return { dir };
  try {
    const all = JSON.parse(page(pluginList())).plugins[`${m[3]}@${m[2]}`];
    const mine = dir.slice(0, dir.length - (m[5] || '').length);
    if (all.some((p) => real(p.installPath) === real(mine))) return { dir };
    // A plugin can be installed for one project only, at a version of its own.
    const here = all.filter((p) => !p.projectPath || cwd === p.projectPath || (String(cwd).startsWith(p.projectPath) && /[\\/]/.test(cwd[p.projectPath.length])));
    if (!here.length || here.some((p) => CONTROL.test(p.installPath))) return { dir };
    const last = here.sort((a, b) => String(a.lastUpdated).localeCompare(String(b.lastUpdated))).pop();
    return { dir: last.installPath + (m[5] || ''), from: m[4], to: path.basename(last.installPath) };
  } catch {
    return { dir };
  }
}

let until = Infinity;
const LATE = new Error('late');

function sameLine(old, now) {
  if (old === now) return true;
  if (Date.now() > until) throw LATE;
  if (!FILLED.test(now)) return false;
  if (now.length > MAX_LINE || old.length > MAX_LINE) throw LATE;
  // A dollar amount looks like a placeholder. One that is still there was not filled in, and must be the same.
  const amounts = new Set(old.match(/\$\d+/g));
  const stays = new Set(now.match(/\$\d+/g));
  for (const x of amounts) if (!stays.has(x)) return false;
  const parts = now.replace(new RegExp(FILLED.source, 'g'), (x) => (amounts.has(x) ? x : '\0')).split('\0');
  if (!old.startsWith(parts[0]) || !old.endsWith(parts[parts.length - 1])) return false;
  let at = 0;
  for (const p of parts) {
    at = old.indexOf(p, at);
    if (at < 0) return false;
    at += p.length;
  }
  return true;
}

/** Whether `old` can be `now` with text of any length put in where a line takes it. */
function filledIn(old, now) {
  const blocks = [[]];
  let fenced = false;
  for (const line of now) {
    const opens = !fenced && RUNS.test(line);
    if (opens || fenced || spreads(line)) blocks.push([]);
    else blocks[blocks.length - 1].push(line);
    if (opens) fenced = true;
    else if (fenced && line.trim().startsWith('```')) fenced = false;
  }
  const at = (block, i) => i >= 0 && block.every((line, k) => i + k < old.length && sameLine(old[i + k], line));
  const last = blocks.pop();
  if (!blocks.length) return old.length === last.length && at(last, 0);
  if (!at(blocks[0], 0)) return false;
  let from = blocks[0].length;
  for (const block of blocks.slice(1)) {
    while (from + block.length <= old.length && !at(block, from)) from += 1;
    if (from + block.length > old.length) return false;
    from += block.length;
  }
  return old.length - last.length >= from && at(last, old.length - last.length);
}

/** The changed lines from a to b under their headings, or null when there are too many to compare. */
function diff(a, b) {
  let s = 0;
  while (s < a.length && s < b.length && sameLine(a[s], b[s])) s += 1;
  let ea = a.length;
  let eb = b.length;
  while (ea > s && eb > s && sameLine(a[ea - 1], b[eb - 1])) {
    ea -= 1;
    eb -= 1;
  }
  const n = ea - s;
  const m = eb - s;
  if ((n + 1) * (m + 1) > MAX_CELLS) return null;
  const w = m + 1;
  const lcs = new Uint16Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      lcs[i * w + j] = sameLine(a[s + i], b[s + j])
        ? lcs[(i + 1) * w + j + 1] + 1
        : Math.max(lcs[(i + 1) * w + j], lcs[i * w + j + 1]);
    }
  }
  const heads = []; // the last heading at or before each line of b
  for (let k = 0; k < b.length; k += 1) heads.push(/^#{1,6} /.test(b[k]) ? k : k ? heads[k - 1] : -1);
  const out = [];
  let under = '';
  let i = 0;
  let j = 0;
  const put = (mark, line) => {
    if (!line.trim()) return;
    const k = mark === '-' ? s + j - 1 : s + j; // b[s + j] comes after a line that is gone
    const h = k < 0 ? -1 : heads[k];
    const head = h >= 0 && b[h] !== line ? b[h] : '';
    if (head && head !== under) out.push(`In "${head}":`);
    under = head || under;
    out.push(`${mark} ${line}`);
  };
  while (i < n || j < m) {
    if (i < n && j < m && sameLine(a[s + i], b[s + j])) {
      i += 1;
      j += 1;
    } else if (i < n && (j >= m || lcs[(i + 1) * w + j] >= lcs[i * w + j + 1])) {
      put('-', a[s + i]);
      i += 1;
    } else {
      put('+', b[s + j]);
      j += 1;
    }
  }
  return out;
}

/** How the file differs from the copy a chat holds: null when it does not, undefined when that cannot be told. `lines` is null when they are not to be shown. */
function change(copy, cwd, watch = false) {
  try {
    return compare(copy, cwd, watch);
  } catch (e) {
    if (e !== LATE) throw e;
    const now = currentDir(copy.dir, cwd);
    return { ...now, file: path.join(now.dir, 'SKILL.md'), lines: null, late: true }; // changed or not: nobody looked to the end
  }
}

function compare(copy, cwd, watch) {
  if (Date.now() > until) throw LATE;
  const now = currentDir(copy.dir, cwd);
  const file = path.join(now.dir, 'SKILL.md');
  let text;
  let shown;
  try {
    const at = fs.realpathSync(file);
    shown = ours(now.dir, at, cwd);
    text = page(at).toString('utf8').replace(/^\uFEFF/, '');
  } catch {
    return undefined;
  }
  const [head] = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/.exec(text) || [''];
  // Only the watch can compare successive files. The transcript has the values of the named arguments.
  if (/^arguments:/m.test(head)) return watch ? { file, named: true } : undefined;
  text = text.slice(head.length);
  if (watch === 'baseline') return text.trim() === copy.body.trim() ? null : undefined;
  // On Windows the folder may be filled in with the other slash, so both sides get the same one.
  const slashed = copy.dir.replaceAll('\\', '/');
  text = text.replaceAll('${CLAUDE_SKILL_DIR}', slashed);
  text = text.replace(/\\\$(?=\d|ARGUMENTS)/g, '$$');
  let old = copy.body.replaceAll(copy.dir, slashed);
  const args = old.lastIndexOf('\n\nARGUMENTS: ');
  if (args >= 0 && !text.includes('\nARGUMENTS: ')) old = old.slice(0, args);
  const cut = old.lastIndexOf(CUT);
  if (cut >= 0) old = old.slice(0, cut);
  const lines = (t) => t.trim().split('\n').map((l) => l.trimEnd());
  const was = lines(old);
  let is = lines(text);
  if (is.some((l) => spreads(l) || RUNS.test(l))) {
    const full = (t) => t.filter(Boolean);
    if (cut >= 0) return undefined;
    return filledIn(full(was), full(is)) ? null : { ...now, file, lines: null };
  }
  if (cut >= 0) {
    was.pop(); // it ends anywhere in its last line
    is = is.slice(0, was.length);
  }
  const changed = diff(was, is);
  if (changed && !changed.length) return null;
  const fits = changed && changed.reduce((n, l) => n + l.length + 1, -1) <= MAX_DIFF;
  return { ...now, file, lines: shown && fits ? changed : null };
}

const stateDir = () => path.join(configDir(), 'run', 'skill-watch');
const print = (dir) => {
  try {
    return createHash('sha256').update(page(path.join(dir, 'SKILL.md'))).digest('hex').slice(0, 16);
  } catch {
    return null;
  }
};

// Follow the copy's original folder across plugin updates. Even if a later edit drops
// `arguments:`, a diff against the transcript could still repeat the filled-in values.
const namedKey = (copy) => `named:${copy.dir}`;
const watched = (sid) => SESSION_ID.test(sid || '') ? loadState(stateDir(), sid).state : {};

const version = (dir, hash) => `${dir}:${hash}`;
const reloaded = (copy, prior) => prior && copy.loadId && copy.loadId !== prior.loadId;

// A real load can restore ordinary diffs only when the new copy matches the plain file.
// Otherwise the header could have disappeared between the load and our first look.
function newBaseline(copy, cwd, state, dir, current) {
  const key = namedKey(copy);
  if (!reloaded(copy, state[key])) return;
  const is = change(copy, cwd, 'baseline');
  delete state[dir];
  if (is === null) delete state[key];
  else {
    const first = is?.named && copy.dir === dir ? current : undefined;
    state[key] = { loadId: copy.loadId, first, last: first };
  }
}

function onReplay(copy, cwd, state, sid) {
  const key = namedKey(copy);
  if (!state[key]) return change(copy, cwd);
  const { dir } = currentDir(copy.dir, cwd);
  const hash = print(dir);
  if (!hash) return null;
  const current = version(dir, hash);
  if (reloaded(copy, state[key])) {
    // Compaction can be the first observer of a load. Its saved copy has no load id.
    updateState(stateDir(), sid, { reapOlderThanMs: KEEP_MS, requireLock: true }, (live) => {
      newBaseline(copy, cwd, live, dir, current);
      state[key] = live[key];
      return live;
    });
  }
  if (!state[key] || state[key].first === current) return null;
  return { dir, file: path.join(dir, 'SKILL.md'), named: true, key, last: current };
}

/** Look again at the next step: a skill was loaded, or a compaction changed what the chat holds. */
function lookAgain(sid) {
  if (!SESSION_ID.test(sid || '')) return;
  fs.mkdirSync(stateDir(), { recursive: true });
  fs.writeFileSync(path.join(stateDir(), `${sid}.new`), '');
}

/** Remember which versions the chat heard about without changing the baseline of the loaded text. */
function told(sid, changes) {
  if (!SESSION_ID.test(sid || '')) return;
  updateState(stateDir(), sid, { reapOlderThanMs: KEEP_MS, requireLock: true }, (state) => {
    for (const is of changes) {
      if (is.late) continue;
      if (is.named) {
        if (state[is.key]) state[is.key].last = is.last;
      } else state[is.dir] = print(is.dir);
    }
    return state;
  });
}

/** The latest text of each skill in context, by the folder where the skill lives now. */
function held(file, cwd) {
  const latest = new Map();
  const [lines] = stretches(file);
  for (const c of copies(lines)) {
    if (c.replay) continue; // kept to be handed back later, not in context
    const { dir } = currentDir(c.dir, cwd);
    latest.set(dir, { ...c, name: c.name || (latest.get(dir) || {}).name });
  }
  return latest;
}

/** One text for the changed skills, [{name, is, part}]: their changed lines while there is room, else their files. */
function notes(changed, used = 0) {
  const where = ({ name, is }) => `/${name} (${is.file})`;
  let room = MAX_NOTE - used - changed.reduce((n, c) => n + where(c).length + 2, 0);
  const told = [];
  const long = [];
  const unsure = [];
  for (const c of changed) {
    if (c.unsure || c.is.late || c.is.named) {
      unsure.push(where(c));
      continue;
    }
    const shown = c.is.lines ? c.is.lines.join('\n') : '';
    const moved = c.is.to ? ` Version ${c.is.to} of its plugin is installed now, and its base directory is ${c.is.dir}.` : '';
    const note = `The file of the /${c.name} skill has changed since this chat loaded it, so the copy in this context is old.${moved} `
      + (c.part ? 'These are the changes in the part that is still here' : 'These are all the changes, so there is no need to read the file again')
      + ` ("-" is gone, "+" is current). From now on, follow the skill with them made${c.part ? '' : '; an earlier note about it no longer holds'}.\n\n${shown}`;
    if (!shown || note.length > room) long.push(where(c));
    else {
      room -= note.length;
      told.push(note);
    }
  }
  if (long.length) told.push(`Changed since this chat loaded them, so what this context says of them is old, and the changes are not shown here: ${long.join(', ')}. Read the file before you follow that skill again.`);
  if (unsure.length) told.push(`What this context says of these skills may be old: ${unsure.join(', ')}. Read the file before you follow that skill again.`);
  return told;
}

function atStep(file, input) {
  const sid = input.session_id;
  if (!SESSION_ID.test(sid || '') || input.tool_name === 'Skill') return null;
  if (input.hook_event_name === 'UserPromptSubmit' && /^\s*\//.test(input.prompt || '')) lookAgain(sid); // a typed /skill
  const list = path.join(stateDir(), `${sid}.files`);
  const fresh = path.join(stateDir(), `${sid}.new`);
  const time = (p) => (fs.statSync(p, { throwIfNoEntry: false }) || {}).mtimeMs || 0;
  const due = () => {
    if (time(fresh) || !time(list)) return true;
    const last = time(list);
    return fs.readFileSync(list, 'utf8').split('\n').some((p) => p && time(p) > last);
  };
  if (!due()) return null;
  const back = [];
  const changed = [];
  // Without the lock another step of this chat is looking, and will tell it.
  updateState(stateDir(), sid, { reapOlderThanMs: KEEP_MS, requireLock: true }, (state) => {
    if (!due()) return state;
    const start = Date.now();
    if (time(fresh) && start - time(fresh) > SETTLE_MS) fs.rmSync(fresh, { force: true });
    const files = new Set();
    for (const [dir, copy] of held(file, input.cwd)) {
      const skill = path.join(dir, 'SKILL.md');
      // The folder too: a file moved into place can be older than the last look. And the one above it, for a link to another folder.
      files.add(skill).add(dir).add(path.dirname(dir));
      if (/[\\/]plugins[\\/]cache[\\/]/.test(dir)) files.add(pluginList());
      const now = print(dir);
      const key = namedKey(copy);
      if (!now) continue;
      const current = version(dir, now);
      newBaseline(copy, input.cwd, state, dir, current);
      const named = state[key];
      if (named ? named.last === current : state[dir] === now) continue;
      const is = named ? { file: skill, named: true } : change(copy, input.cwd, true);
      if (is?.named) {
        const firstLook = !named && !state[dir] && dir === copy.dir;
        state[key] = { loadId: copy.loadId || named?.loadId, first: firstLook ? current : named?.first, last: current };
        if (firstLook) continue; // a baseline, not evidence of a change
      }
      const name = copy.name || path.basename(copy.dir);
      const part = copy.body.includes(CUT);
      // An earlier note may be about text that a compaction has cut since: only the file can settle that.
      const unsure = state[dir] && (part || is === undefined);
      if (!is && !unsure) {
        if (is === null && state[dir]) {
          back.push(`/${name}`);
          delete state[dir];
        }
        continue;
      }
      if (!is?.late && !is?.named) state[dir] = now;
      // Its own edit is no news: Claude Code lets a chat edit only a file that it has read as it stands.
      const mine = /^(Edit|Write|MultiEdit)$/.test(input.tool_name) && input.tool_input && input.tool_input.file_path;
      if (!mine || real(mine) !== real(skill)) changed.push({ name, is: is || { file: skill }, part, unsure });
    }
    const tmp = `${list}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, `${[...files].join('\n')}\n`);
    // Two seconds back: some shells compare whole seconds, and a file may be changing right now.
    fs.utimesSync(tmp, new Date(start - 2000), new Date(start - 2000));
    fs.renameSync(tmp, list);
    return state;
  });
  const same = back.length ? [`Back to the text that this chat loaded, so drop the changes you were told of: ${back.join(', ')}.`] : [];
  return [...same, ...notes(changed, same.join('').length)].join('\n\n') || null;
}

function real(p) {
  try {
    return fs.realpathSync(p);
  } catch {
    return p;
  }
}

function atCompaction(file, cwd, sid) {
  const latest = new Map();
  let seen = 0;
  for (const lines of stretches(file)) {
    const found = copies(lines);
    for (const c of found) {
      const { dir } = currentDir(c.dir, cwd); // one skill, whichever version of its plugin each copy came from
      latest.set(dir, { ...c, name: c.name || (latest.get(dir) || {}).name });
    }
    seen += 1;
    if (found.length || seen === 2) break; // the new boundary may or may not be written yet
  }
  const state = watched(sid);
  const old = [...latest.values()].map((c) => ({ name: c.name || path.basename(c.dir), is: onReplay(c, cwd, state, sid), part: c.body.includes(CUT) })).filter((c) => c.is);
  lookAgain(sid);
  if (!old.length) return null;
  told(sid, old.map((c) => c.is));
  return notes(old).join('\n\n');
}

function atLoad(file, input) {
  lookAgain(input.session_id);
  // By its exact name: pack:review and the user's own review are two skills. 2,511 of 2,513 replays had it.
  const name = String((input.tool_input && input.tool_input.skill) || '').replace(/^\//, '');
  const [lines] = stretches(file);
  const found = copies(lines).filter((c) => !c.call || c.call !== input.tool_use_id);
  const at = found.findLastIndex((c) => c.replay && c.name === name);
  if (at < 0) return null;
  // Loaded again since the compaction, from whichever version of its plugin: this call read the file.
  const home = (c) => currentDir(c.dir, input.cwd).dir;
  if (found.slice(at + 1).some((c) => c.load && home(c) === home(found[at]))) return null;
  const is = onReplay(found[at], input.cwd, watched(input.session_id), input.session_id);
  if (!is) return null;
  if (!is.late) told(input.session_id, [is]);
  if (is.late || is.named) return `The /${name} text in this reload may be an old copy. Read ${is.file} now and follow that instead.`;
  if (is.to) {
    return `The /${name} text in this reload is from version ${is.from} of its plugin, and ${is.to} is installed. `
      + `Read ${is.file} now and follow that instead. Its base directory is ${is.dir}.`;
  }
  const shown = is.lines ? is.lines.join('\n') : '';
  if (!shown) {
    return `The /${name} text in this reload is an old copy: its file has changed since this chat loaded it, and the changes are not shown here. `
      + `Read ${is.file} now and follow that instead.`;
  }
  return `The /${name} text in this reload is an old copy: its file has changed since this chat loaded it. `
    + 'These are all the changes ("-" is gone, "+" is current), so there is no need to read the file again. '
    + `Follow the text with them made; an earlier note about it no longer holds.\n\n${shown}`;
}

function run(rawInput, watch = false, ms = MAX_MS) {
  until = Date.now() + ms;
  try {
    const input = JSON.parse(rawInput);
    const file = input.transcript_path;
    // A subagent's call carries the lead's transcript, which says nothing about the subagent's own context.
    if (input.agent_id || typeof file !== 'string') return rawInput;
    const event = input.hook_event_name;
    let note = null;
    if (watch) note = atStep(file, input);
    else if (event === 'SessionStart' && input.source === 'compact') note = atCompaction(file, input.cwd, input.session_id);
    else if (event === 'PostToolUse' && input.tool_name === 'Skill') note = atLoad(file, input);
    if (!note) return rawInput;
    return JSON.stringify({ hookSpecificOutput: { hookEventName: event, additionalContext: note } });
  } catch {
    return rawInput;
  } finally {
    until = Infinity;
  }
}

module.exports = { MAX_DIFF, change, copies, diff, run, stretches };

if (require.main === module) {
  const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
  writeHookOutput(run(raw), raw);
}
