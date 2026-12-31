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
 * What it reads it puts into the chat, past any permission rule, and a project's skill can be written by a stranger.
 * So it shows lines only from a file whose own name is SKILL.md. A link to anything else, a key say, is only named:
 * the chat has to open it with Read, where the rules hold.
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
const { updateState } = require('../lib/session-state');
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
  return path.isAbsolute(dir) ? { dir, body: text.slice(line + 1) } : null; // Claude Code writes the whole path
}

/** The contents of a file. Throws at a pipe or a device, which could hold the step up, and at one too long to be a page. */
function page(file) {
  const { O_RDONLY, O_NONBLOCK = 0, O_NOCTTY = 0 } = fs.constants;
  const fd = fs.openSync(file, O_RDONLY | O_NONBLOCK | O_NOCTTY);
  try {
    const is = fs.fstatSync(fd);
    if (!is.isFile() || is.size > MAX_PAGE) throw new Error('not a page');
    return fs.readFileSync(fd);
  } finally {
    fs.closeSync(fd);
  }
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
          if (p) found.push({ ...p, name: s.name, replay });
        }
      }
    } else if (r.type === 'user' && r.isMeta && r.message) {
      const c = r.message.content;
      for (const x of Array.isArray(c) ? c : [{ text: c }]) {
        const p = parsed(x && x.text);
        if (p) found.push({ ...p, load: true, call: r.sourceToolUseID });
      }
    }
  }
  return found;
}

/** Where the skill in `dir` lives now: a plugin's folder is one version of it, and an update adds another. */
function currentDir(dir, cwd) {
  const m = /^(.*[\\/]plugins)[\\/]cache[\\/]([^\\/]+)[\\/]([^\\/]+)[\\/]([^\\/]+)([\\/].*)?$/.exec(dir);
  if (!m) return { dir };
  try {
    const all = JSON.parse(page(`${m[1]}/installed_plugins.json`)).plugins[`${m[3]}@${m[2]}`];
    const mine = dir.slice(0, dir.length - (m[5] || '').length);
    if (all.some((p) => p.installPath === mine)) return { dir };
    // A plugin can be installed for one project only, at a version of its own.
    const here = all.filter((p) => !p.projectPath || cwd === p.projectPath || (String(cwd).startsWith(p.projectPath) && /[\\/]/.test(cwd[p.projectPath.length])));
    if (!here.length) return { dir };
    const last = here.sort((a, b) => String(a.lastUpdated).localeCompare(String(b.lastUpdated))).pop();
    return { dir: last.installPath + (m[5] || ''), from: m[4], to: path.basename(last.installPath) };
  } catch {
    return { dir };
  }
}

function sameLine(old, now) {
  if (old === now) return true;
  if (!FILLED.test(now)) return false;
  // A dollar amount looks like a placeholder. One that is still there was not filled in, and must be the same.
  const amounts = old.match(/\$\d+/g) || [];
  const stays = now.match(/\$\d+/g) || [];
  if (amounts.some((x) => !stays.includes(x))) return false;
  const parts = now.replace(new RegExp(FILLED.source, 'g'), (x) => (amounts.includes(x) ? x : '\0')).split('\0');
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
  const out = [];
  let under = '';
  let i = 0;
  let j = 0;
  const put = (mark, line) => {
    if (!line.trim()) return;
    let h = mark === '-' ? s + j - 1 : s + j; // b[s + j] comes after a line that is gone
    while (h >= 0 && !/^#{1,6} /.test(b[h] || '')) h -= 1;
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
function change(copy, cwd) {
  const now = currentDir(copy.dir, cwd);
  const file = path.join(now.dir, 'SKILL.md');
  let text;
  let own;
  try {
    const at = fs.realpathSync(file);
    own = path.basename(at).toLowerCase() === 'skill.md';
    text = page(at).toString('utf8').replace(/^\uFEFF/, '');
  } catch {
    return undefined;
  }
  const [head] = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/.exec(text) || [''];
  if (/^arguments:/m.test(head)) return undefined; // it names its own placeholders
  text = text.slice(head.length);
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
  // With nothing left of the copy there is no telling that this is the same page, so its text is not shown either.
  const same = changed && changed.filter((l) => l.startsWith('- ')).length < was.filter(Boolean).length;
  return { ...now, file, lines: own && same ? changed : null };
}

const stateDir = () => path.join(process.env.CLAUDE_CONFIG_DIR || path.join(process.env.HOME || os.homedir(), '.claude'), 'run', 'skill-watch');
const print = (dir) => {
  try {
    return createHash('sha256').update(page(path.join(dir, 'SKILL.md'))).digest('hex').slice(0, 16);
  } catch {
    return null;
  }
};

/** Look again at the next step: a skill was loaded, or a compaction changed what the chat holds. */
function lookAgain(sid) {
  if (!SESSION_ID.test(sid || '')) return;
  fs.mkdirSync(stateDir(), { recursive: true });
  fs.writeFileSync(path.join(stateDir(), `${sid}.new`), '');
}

/** Note that the chat has been told of these versions, {home: print}. */
function told(sid, prints) {
  if (SESSION_ID.test(sid || '')) updateState(stateDir(), sid, { reapOlderThanMs: KEEP_MS, requireLock: true }, (state) => ({ ...state, ...prints }));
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
    if (c.unsure) {
      unsure.push(where(c));
      continue;
    }
    const shown = c.is.lines ? c.is.lines.join('\n') : '';
    const moved = c.is.to ? ` Version ${c.is.to} of its plugin is installed now, and its base directory is ${c.is.dir}.` : '';
    const note = `The file of the /${c.name} skill has changed since this chat loaded it, so the copy in this context is old.${moved} `
      + (c.part ? 'These are the changes in the part that is still here' : 'These are all the changes, so there is no need to read the file again')
      + ` ("-" is gone, "+" is current). From now on, follow the skill with them made${c.part ? '' : '; an earlier note about it no longer holds'}.\n\n${shown}`;
    if (!shown || shown.length > MAX_DIFF || note.length > room) long.push(where(c));
    else {
      room -= note.length;
      told.push(note);
    }
  }
  if (long.length) told.push(`Changed since this chat loaded them, by more than can be shown here, so what this context says of them is old: ${long.join(', ')}. Read the file before you follow that skill again.`);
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
      const m = /^(.*[\\/]plugins)[\\/]cache[\\/]/.exec(dir);
      if (m) files.add(`${m[1]}/installed_plugins.json`);
      const now = print(dir);
      if (!now || state[dir] === now) continue;
      const is = change(copy, input.cwd);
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
      state[dir] = now;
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
  const old = [...latest.values()].map((c) => ({ name: c.name || path.basename(c.dir), is: change(c, cwd), part: c.body.includes(CUT) })).filter((c) => c.is);
  lookAgain(sid);
  if (!old.length) return null;
  told(sid, Object.fromEntries(old.map((c) => [c.is.dir, print(c.is.dir)])));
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
  const is = change(found[at], input.cwd);
  if (!is) return null;
  told(input.session_id, { [is.dir]: print(is.dir) });
  if (is.to) {
    return `The /${name} text in this reload is from version ${is.from} of its plugin, and ${is.to} is installed. `
      + `Read ${is.file} now and follow that instead. Its base directory is ${is.dir}.`;
  }
  const shown = is.lines ? is.lines.join('\n') : '';
  if (!shown || shown.length > MAX_DIFF) {
    return `The /${name} text in this reload is an old copy: its file has changed a lot since this chat loaded it. `
      + `Read ${is.file} now and follow that instead.`;
  }
  return `The /${name} text in this reload is an old copy: its file has changed since this chat loaded it. `
    + 'These are all the changes ("-" is gone, "+" is current), so there is no need to read the file again. '
    + `Follow the text with them made; an earlier note about it no longer holds.\n\n${shown}`;
}

function run(rawInput, watch = false) {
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
  }
}

module.exports = { MAX_DIFF, change, copies, diff, run, stretches };

if (require.main === module) {
  const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
  writeHookOutput(run(raw), raw);
}
