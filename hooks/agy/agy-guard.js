'use strict';
/**
 * PreToolUse guard for the Antigravity CLI (agy). Registered through
 * hooks/agy/agy-guard.sh in agy's hooks.json (hooks/agy/README is HARNESS.md,
 * "Antigravity parity").
 *
 * agy FAILS OPEN on every hook failure (crash, timeout, missing command), so this
 * hook never throws or hangs: any error, unrecognised input or a missed internal
 * deadline prints the fallback decision and exits 0.
 *
 * Fallback decision: "deny" when HOV_AGY_ADAPTER=1 (an unattended adapter run),
 * "force_ask" otherwise (the operator's own sessions, so a broken guard prompts
 * rather than locking them out).
 *
 * Env switches:
 *   HOV_AGY_ADAPTER=1      adapter run: deny instead of ask, refuse the
 *                          background-work tools (BACKGROUND_TOOLS) and hov MCP tools
 *   HOV_ADVISE_CHILD=1     text-only hov-advise child run: deny every tool call
 *                          unconditionally (including read-only and MCP tools)
 *   HOV_AGY_BYPASS=allow   adapter run: let BypassSandbox:true commands run after
 *                          dcg and git-guard judged them (default: deny)
 *   HOV_AGY_DEADLINE_MS    internal deadline, default 10000 (well below the hook's
 *                          30 s timeout in agy's hooks.json)
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const adapter = () => process.env.HOV_AGY_ADAPTER === '1';
const adviseChild = () => process.env.HOV_ADVISE_CHILD === '1';
const fallbackDecision = () => {
  const strict = adapter() || adviseChild();
  return {
    decision: strict ? 'deny' : 'force_ask',
    reason: 'agy-guard could not evaluate this tool call ('
      + (adviseChild() ? 'hov-advise child run' : (adapter() ? 'adapter run' : 'direct session'))
      + ').',
  };
};

let emitted = false;
function emit(obj) {
  if (emitted) return;
  emitted = true;
  try { fs.writeSync(1, JSON.stringify(obj) + '\n'); } catch (_) { /* nothing left to try */ }
  process.exit(0);
}

// Basenames settings-guard treats as the permission surface, honoured only inside
// the config dirs of the tools that read them (an app's own settings.json is not one).
const GUARDED_BASENAMES = new Set(['settings.json', 'settings.local.json', 'managed-settings.json']);
const AGY_AGENT_CONFIG_BASENAMES = new Set(['hooks.json', 'skills.json', 'mcp_config.json', 'plugins.json']);
const CONFIG_DIRS = new Set(['.claude', '.gemini', '.agents', '.antigravity-cli', 'antigravity-cli']);
// The names the rules above protect in a config folder, as lists: every config folder holds the
// settings names, and .agents also holds the agent-config names.
const SETTINGS_NAMES = [...GUARDED_BASENAMES];
const AGENTS_FOLDER_NAMES = [...GUARDED_BASENAMES, ...AGY_AGENT_CONFIG_BASENAMES];
const PATH_KEYS = ['Path', 'TargetFile', 'AbsolutePath', 'FilePath', 'path', 'file_path'];
// Tools that start work outliving the turn or running beside it, which an adapter run cannot
// show its client: schedule (one-shot or cron wakeups of the conversation), run_workflow, and
// the swarm coordinator tool (named `swarm` in agy's own coordinator docs, implemented as
// manage_swarm; both are matched). The adapter refuses them too, but in auto mode only after
// they have started; this hook is the layer that stops them first.
const BACKGROUND_TOOLS = new Set(['schedule', 'run_workflow', 'swarm', 'manage_swarm']);
const READ_ONLY = /^(read|view|list|grep|find|search|codebase)/i;
const WRITE_ISH = /(replace|edit|write|delete|create|move|rename|remove|patch|save|append|insert|mkdir|copy)/i;
// No READ_ONLY name is run_command, a BACKGROUND_TOOLS name or an MCP tool, so this answer never skips a rule.
const isReadOnlyName = (name) => READ_ONLY.test(name) && !WRITE_ISH.test(name);

/** The user's home as an absolute path, or null when neither $HOME nor the passwd entry gives one. */
function homeDir() {
  for (const get of [() => os.homedir(), () => os.userInfo().homedir]) {
    try {
      const h = get();
      if (typeof h === 'string' && path.isAbsolute(h) && h !== path.parse(h).root) return h;
    } catch (_) { /* try the next source */ }
  }
  return null;
}

/**
 * Strip file:// and percent-decode, then expand ~. Returns the paths p may name, or null for
 * anything with a scheme left or a NUL. A leading ~ gives two: the home folder's file, and the
 * file under a folder literally named `~` in the working folder, since a tool may not expand it.
 */
function normalisePath(p, home) {
  if (p.includes('\0')) return null;
  let v = p;
  if (/^file:\/\//i.test(v)) {
    try { v = decodeURIComponent(v.replace(/^file:\/\/[^/]*/i, '')); } catch (_) { return null; }
    if (v.includes('\0')) return null;
  }
  if (v === '~' || v.startsWith('~/')) {
    if (!home) return null;
    // Plain concatenation: path.join would drop a `..` here, before resolveReal can follow it.
    return [home + v.slice(1), '.' + path.sep + v];
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(v)) return null;
  return [v];
}

const MAX_LINK_HOPS = 40;
const NOT_THERE = new Set(['ENOENT', 'ENOTDIR']);
const parts = (p) => String(p).split(path.sep === '\\' ? /[\\/]+/ : '/');
const within = (child, parent) => child === parent || child.startsWith(parent.endsWith(path.sep) ? parent : parent + path.sep);

/** The error the system gives for looking at p, or null when it gives none. */
function lstatError(p) {
  try {
    fs.lstatSync(p);
    return null;
  } catch (e) {
    return (e && e.code) || 'EIO';
  }
}

/**
 * What the system's "name too long" for `name` in `dir` stands for, as the error the walk should
 * act on. The system says it for one name longer than the folder's file system holds, which
 * cannot exist; and for a whole path longer than it takes in one call, which can exist and be
 * reached by a shorter name through a link, and about which it then says nothing else.
 *
 * So the guard asks again in a shorter spelling. The same number of bytes written `./././` names
 * the folder itself, so the system can object only to the length or to the folder. Starts of the
 * name are tried, longest first, until that many bytes fit. Then the folder's own error is the
 * answer (it is a file, or may not be searched); or the start itself is asked about, and a name
 * is too long when its start is: ENOENT, since it cannot exist. When no start settles it (the
 * folder's own path is within a few hundred bytes of the limit), the answer stays ENAMETOOLONG.
 */
function tooLongMeans(dir, name) {
  const under = dir.endsWith(path.sep) ? dir : dir + path.sep;
  for (let head = name; head; head = head.slice(0, head.length >> 1)) {
    const bytes = Buffer.byteLength(head);
    const folder = lstatError(under + './'.repeat(bytes).slice(0, bytes));
    if (folder === 'ENAMETOOLONG') continue;
    if (folder !== null) return folder;
    return lstatError(under + head) === 'ENAMETOOLONG' ? 'ENOENT' : 'ENAMETOOLONG';
  }
  return 'ENAMETOOLONG';
}

/**
 * One walk of an absolute path, for resolveReal(). `wall` is the folder the working folder sits
 * behind: a folder's path, null when there is none, or undefined when that is not known. Returns
 * [path, null]; or [null, folder] when the walk stopped at a folder this user may not search; or
 * [null, null] when it was given up for another reason. `backed`, when given, collects each place
 * the path asks to be a folder without naming anything in it: where a `..` steps up from, and
 * where an empty or `.` part stands (`x/` and `x/.`). The walk's answer does not depend on it.
 */
function walk(typed, wall, backed) {
  let cur = path.parse(typed).root;
  // The parts still to take, the next one last: taking a part, and putting a link's target ahead
  // of the rest, are then both done at the end of the list, whatever its length. Taken from the
  // front, each of those is a pass over the list, and a link target can hold a thousand parts.
  const todo = parts(typed.slice(cur.length)).reverse();
  let hops = 0;
  let gone = null; // the first part found not to be there, while cur is at or under it
  while (todo.length) {
    const part = todo.pop();
    if (part === '' || part === '.') {
      if (backed) backed.push(cur);
      continue;
    }
    if (part === '..') {
      if (backed) backed.push(cur);
      cur = path.dirname(cur);
      if (gone !== null && !within(cur, gone)) gone = null;
      continue;
    }
    const next = path.join(cur, part);
    if (gone !== null) { cur = next; continue; }
    let target = null;
    try {
      if (fs.lstatSync(next).isSymbolicLink()) target = fs.readlinkSync(next);
    } catch (e) {
      let code = e && e.code;
      if (code === 'ENAMETOOLONG') code = tooLongMeans(cur, part);
      if (NOT_THERE.has(code)) gone = next;
      else if (code === 'EACCES') {
        // The system stops here too, unless a tool is already past this folder.
        if (wall === undefined || cur === wall) return [null, cur];
        gone = next;
      } else return [null, null];
    }
    if (target === null) { cur = next; continue; }
    hops += 1;
    if (hops > MAX_LINK_HOPS) return [null, null];
    const root = path.isAbsolute(target) ? path.parse(target).root : '';
    if (root) cur = root;
    const ahead = parts(target.slice(root.length));
    for (let i = ahead.length - 1; i >= 0; i -= 1) todo.push(ahead[i]);
  }
  return [cur, null];
}

/**
 * The path the operating system reaches for p, or null when the guard cannot tell. Components are
 * taken left to right: a link is followed where it stands, and `..` steps up from where the link
 * led. path.resolve() drops `..` first, so for `link/../x` it names a different file than the one
 * a write lands on. A part that does not exist yet is appended as written, and a link whose
 * target is missing is still followed.
 *
 * Nothing under a part that is not there can be a link, so those parts are appended unexamined.
 * Two more things count as not there, because no tool can open them by any name: a name the
 * system calls too long for its folder, and anything in a folder this user may not search.
 *
 * The one way past a folder nobody may search is to be inside it already, and a tool's working
 * folder is the handle it holds. So when the working folder itself sits behind such a folder, a
 * path that leads into that folder is one the guard cannot follow.
 *
 * null means the walk was given up: more than MAX_LINK_HOPS links (a loop, or a chain this guard
 * will not vouch for); a real path past the system's limit, which a tool can still reach by a
 * shorter name through a link; or a folder the working folder sits behind. Callers treat null as
 * protected.
 */
function resolveReal(p, cwd) {
  const start = String(cwd || process.cwd());
  const base = path.isAbsolute(start) ? start : path.resolve(start);
  // The starting folder is walked the same way, so a link or `..` in it is followed too.
  const typed = path.isAbsolute(String(p)) ? String(p) : base + path.sep + String(p);
  const [there, behind] = walk(base, undefined);
  const wall = there !== null ? null : behind === null ? undefined : behind;
  return walk(typed, wall)[0];
}

/**
 * The reading this guard used before resolveReal() walked paths itself: Node's realpath of p, or
 * of its nearest ancestor that resolves plus the rest as written. Node drops a `..` inside a
 * link's target before it follows the link, and cannot resolve a link whose target is missing,
 * so this can name a different file than resolveReal() does: where such a link itself sits, for
 * one. It is kept beside the walk so that nothing refused under it is allowed now.
 */
function resolveNearest(p, cwd) {
  let abs = path.resolve(cwd || process.cwd(), p);
  const rest = [];
  for (;;) {
    try {
      return path.join(fs.realpathSync(abs), ...rest.reverse());
    } catch (_) {
      const parent = path.dirname(abs);
      if (parent === abs) return path.join(abs, ...rest.reverse());
      rest.push(path.basename(abs));
      abs = parent;
    }
  }
}

/**
 * The readings of p, because a tool may flatten a path before it opens it or hand it to the
 * system as typed: flattened; flattened and then resolved as Node resolves it; flattened and then
 * walked; and walked as the system walks it. A null member is a reading the guard could not
 * follow (see resolveReal).
 */
function readings(p, cwd) {
  const lexical = path.resolve(cwd || process.cwd(), p);
  return new Set([lexical, resolveNearest(lexical), resolveReal(lexical, cwd), resolveReal(p, cwd)]);
}

/** The error the system gives for opening p, following links, or null when it gives none. */
function statError(p) {
  try {
    fs.statSync(p);
    return null;
  } catch (e) {
    return (e && e.code) || 'EIO';
  }
}

/**
 * Whether a settings or agent-config name leads to `to` once a write to `to` has landed. walk()
 * appends a part that is not there and steps back out of it with `..` as written, which suits a
 * path about to be written. A name is read, so the system decides: it opens nothing through a
 * part that is not a folder (ENOTDIR), and nothing through a missing folder it must step back
 * out of, unless the write itself makes that folder on its way to `to`. A target that ends in `/`
 * or `/.` asks for a folder in the same way, so it leads to no file a write makes. A name whose
 * target is simply not there yet does lead to it once it is written.
 *
 * `backed` holds the places the name's walk asked to be folders (see walk()).
 */
function leadsOnceWritten(name, to, backed) {
  const code = statError(name);
  if (code === null) return true;
  if (code === 'ENOTDIR') return false;
  for (const dir of backed) {
    let folder = null; // null: not there now
    try { folder = fs.lstatSync(dir).isDirectory(); } catch (_) { /* not there, or not to be seen */ }
    if (folder === false) return false;
    if (folder === null && (dir === to || !within(to, dir))) return false;
  }
  return true;
}

/**
 * Where the settings and agent-config names lead, for the names a tool reads on this call. The
 * name rules in isProtected() go by a file's own name (settings.json in a .claude folder), so
 * they do not know the file such a name leads to when the name, or the config folder holding it,
 * is a link: a settings.json kept as a link into a dotfiles folder is one. A pattern cannot be
 * followed, so this follows the names it stands for here: each one in the config folders of the
 * home folder, of its .gemini folder (the CLI keeps antigravity-cli inside it), and of the
 * working folder and every folder above it. The home folder and the working folder are each
 * taken as named and as the system resolves them. `typed` is the working folder as written, made
 * absolute (see writtenFrom).
 *
 * Returns `led`, a map from the path each name leads to, to that name: a name the guard cannot
 * follow (the walk gives null), or that leads to no file (see leadsOnceWritten), is left out.
 * With it, for leadingName(): `there`, where the system puts a process started in the working
 * folder as written, and `flatLeads`, where it puts one started in that folder's flattened name;
 * each is null when the guard cannot follow it.
 */
function namedPlaces(home, typed) {
  const led = new Map();
  // Without a home folder every path is refused before this is consulted.
  if (!home) return { led, there: null, flatLeads: null };
  const flat = path.resolve(typed);
  // One walk of the working folder as written says where the system puts a process started
  // there, and which folder it sits behind when that walk stops at one nobody may search. These
  // are resolveReal()'s own two steps, so walk(p, wall) below is resolveReal(p, cwd) for an
  // absolute p, without walking the working folder again for each name.
  const [there, behind] = walk(typed, undefined);
  const wall = there !== null ? null : behind === null ? undefined : behind;
  const homeLeads = walk(home, undefined)[0];
  const holders = new Set([home, path.join(home, '.gemini')]);
  if (homeLeads !== null) {
    holders.add(homeLeads);
    holders.add(path.join(homeLeads, '.gemini'));
  }
  // Three chains of folders: the working folder as a tool that flattens paths names it; where
  // that name leads; and where the system puts a process given the folder as written, which
  // follows a link before the `..` after it.
  const flatLeads = flat === typed ? there : walk(flat, undefined)[0];
  for (let dir of [flat, flatLeads, there]) {
    while (dir !== null) {
      holders.add(dir);
      const up = path.dirname(dir);
      dir = up === dir ? null : up;
    }
  }
  // true for a link, false for anything else that is there, null when nothing is there or it
  // cannot be looked at. Most of these folders are not there, so a miss is asked for quietly.
  const isLink = (p) => {
    try {
      const st = fs.lstatSync(p, { throwIfNoEntry: false });
      return st ? st.isSymbolicLink() : null;
    } catch (_) { return null; }
  };
  for (const holder of holders) {
    for (const dir of CONFIG_DIRS) {
      const folder = path.join(holder, dir);
      const folderIsLink = isLink(folder);
      // Nothing to follow where no such folder is found.
      if (folderIsLink === null) continue;
      for (const base of dir === '.agents' ? AGENTS_FOLDER_NAMES : SETTINGS_NAMES) {
        const name = path.join(folder, base);
        // A plain name in a plain config folder leads to a file of that same name in a folder of
        // that same name, which the name rules already cover wherever the folders above it lead.
        if (!folderIsLink && !isLink(name)) continue;
        const backed = [];
        const to = walk(name, wall, backed)[0];
        if (to === null || led.has(to)) continue;
        if (leadsOnceWritten(name, to, backed)) led.set(to, name);
      }
    }
  }
  return { led, there, flatLeads };
}

/**
 * The working folder a call names, made absolute as written. A relative one is taken from the
 * folder the hook was started in, which is where the tool that started it stands. Plain
 * concatenation: path.resolve would drop a `..` here, before a walk can follow the link before it.
 */
function writtenFrom(cwd) {
  return path.isAbsolute(cwd) ? cwd : process.cwd() + path.sep + cwd;
}

/**
 * The settings or agent-config name that leads to the file a write to p lands on, or '' when none
 * does. `cwd` is the working folder as written, made absolute (see writtenFrom).
 *
 * Only walked readings are asked. The places in `named.led` are walked paths, so a write that
 * lands on one has it as a walked reading; and the reading Node resolves can name a file the
 * write does not reach (see resolveNearest), which is kept for the older rules only.
 *
 * A tool may flatten p before it opens it, or hand it to the system as typed. For a relative p it
 * also matters where the tool stands and what it flattens against. It may stand in the working
 * folder as written, or in that folder's flattened name; and it may flatten p against the
 * folder's name, or against the path the system gives for where it stands, which is what a tool
 * gets when it asks where it is. Those are one or two spellings when the working folder's name
 * holds no link and no `..`, and up to five when it does. Each is walked once.
 */
function leadingName(p, cwd, named) {
  if (!named.led.size) return '';
  const walked = new Set();
  const asks = (spelled) => {
    if (walked.has(spelled)) return '';
    walked.add(spelled);
    const to = resolveReal(spelled, cwd);
    const name = to === null ? undefined : named.led.get(to);
    return typeof name === 'string' ? name : '';
  };
  let name = asks(path.resolve(cwd, p)) || asks(path.isAbsolute(p) ? p : cwd + path.sep + p);
  if (name || path.isAbsolute(p)) return name;
  if (named.there !== null) name = asks(path.resolve(named.there, p));
  if (!name) name = asks(path.resolve(cwd) + path.sep + p);
  if (!name && named.flatLeads !== null) name = asks(path.resolve(named.flatLeads, p));
  return name;
}

function isProtected(candidates, home) {
  if (!home || candidates.has(null)) return true;
  const exact = [
    path.join(home, '.gemini', 'config', 'hooks.json'),
    path.join(home, '.gemini', 'config', 'AGENTS.md'),
    path.join(home, '.gemini', 'config', 'skills.json'),
    path.join(home, '.gemini', 'config', 'mcp_config.json'),
    path.join(home, '.gemini', 'config', 'plugins.json'),
    path.join(home, '.gemini', 'antigravity-cli', 'settings.json'),
  ];
  const hooksDir = path.join(home, '.claude', 'hooks');
  // Where the protected places themselves lead, under both ways of following a link. A walk the
  // guard had to give up (null) matches nothing, so that place is compared by its other names.
  const exactReal = exact.flatMap((e) => [resolveNearest(e), resolveReal(e)]);
  const hooksDirReal = [resolveNearest(hooksDir), resolveReal(hooksDir)].filter((d) => d !== null);
  for (const cand of candidates) {
    const base = path.basename(cand);
    const parent = path.basename(path.dirname(cand));
    if (GUARDED_BASENAMES.has(base) && CONFIG_DIRS.has(parent)) return true;
    if (AGY_AGENT_CONFIG_BASENAMES.has(base) && parent === '.agents') return true;
    if (exact.includes(cand) || exactReal.includes(cand)) return true;
    if (within(cand, hooksDir) || hooksDirReal.some((d) => within(cand, d))) return true;
  }
  return false;
}

// Claude Code's Bash guards, run on agy's run_command in this order. Each exports run(rawInput),
// which takes a Claude-shaped PreToolUse payload and returns either that payload unchanged (no
// opinion) or a hookSpecificOutput decision. hov-guard refuses what nothing can bring back, and is
// off until HOV_GUARD_COMMANDS=on; whatsapp-guard also runs the Discord and Resend write guards
// (the message sends); runner-guard stops CI-runner restarts and process-group kills.
const BASH_GUARDS = ['git-guard', 'hov-guard', 'whatsapp-guard', 'runner-guard'];

// Static lazy require map: stays lazy under Node (reads/writes never load Bash guards)
// while remaining statically traceable by ScriptC and manifest closure checks.
function loadBashGuard(name) {
  if (name === 'git-guard') return require('../PreToolUse/git-guard.js');
  if (name === 'hov-guard') return require('../PreToolUse/hov-guard.js');
  if (name === 'whatsapp-guard') return require('../PreToolUse/whatsapp-guard.js');
  if (name === 'runner-guard') return require('../PreToolUse/runner-guard.js');
  return null;
}

/**
 * The first deny or ask any Bash guard gives, translated for agy. An ask becomes force_ask in
 * the operator's own sessions and deny in adapter runs, where nobody is at agy's prompt.
 */
function bashGuardVerdict(command, cwd, sessionId) {
  try {
    const seam = require('../lib/seam-heartbeat');
    if (!seam.isAutoBeatEnabled()) seam.beat(undefined, 'agy-guard');
  } catch (_) {
    /* enforcement never depends on telemetry */
  }
  const { setDenyContext } = require('../lib/pretooluse-decision');
  const input = {
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    tool_input: { command },
    cwd,
    session_id: sessionId,
  };
  const raw = JSON.stringify(input);
  for (const name of BASH_GUARDS) {
    setDenyContext(null);
    const mod = loadBashGuard(name);
    if (!mod || typeof mod.run !== 'function') continue;
    // agy starts each command in a new shell with agy's own PATH, so hov-guard looks for its
    // rm stand-in there.
    const out = name === 'hov-guard' ? mod.run(raw, { input, shell: 'inherit' }) : mod.run(raw);
    if (typeof out !== 'string' || out === raw) continue;
    let parsed;
    try { parsed = JSON.parse(out); } catch (_) { continue; }
    const h = parsed && parsed.hookSpecificOutput;
    if (!h) continue;
    const reason = h.permissionDecisionReason || name;
    if (h.permissionDecision === 'deny') return { decision: 'deny', reason };
    if (h.permissionDecision === 'ask') return { decision: adapter() ? 'deny' : 'force_ask', reason };
  }
  // Ended in time: at its deadline this process answers with the fallback, not with what it decided.
  loadBashGuard('hov-guard').copies(raw, process.env, getDeadlineMs() / 2);
  return null;
}

function evaluate(input) {
  const tc = input && input.toolCall;
  if (adviseChild()) {
    const name = (tc && typeof tc.name === 'string' && tc.name) ? tc.name : 'unknown';
    return {
      decision: 'deny',
      reason: 'Tool call "' + name + '" refused inside text-only hov-advise child run (HOV_ADVISE_CHILD=1).',
    };
  }
  if (!tc || typeof tc.name !== 'string' || !tc.name) return fallbackDecision();
  const args = tc.args && typeof tc.args === 'object' ? tc.args : {};
  const cwd = typeof input.cwd === 'string' && input.cwd ? input.cwd : process.cwd();
  const inAdapter = adapter();

  if (inAdapter && BACKGROUND_TOOLS.has(tc.name.toLowerCase())) {
    return {
      decision: 'deny',
      reason: tc.name + ' is refused in adapter runs: it starts work that keeps running after the turn or beside it, which the client cannot show. Do the work in this turn instead.',
    };
  }

  // agy reaches an MCP tool through call_mcp_tool (lazy) or as mcp_<server>_<tool> (eager).
  const hovTool = /^mcp_hov_/i.test(tc.name)
    || (tc.name === 'call_mcp_tool' && String(args.ServerName || '').toLowerCase() === 'hov');
  if (inAdapter && hovTool) {
    return {
      decision: 'deny',
      reason: 'The hov mailbox tools belong to hand-typed agy sessions (address agy). This run answers a Claude Code session through HoV Router, so reading or sending here would take mail meant for them.',
    };
  }

  if (tc.name === 'run_command') {
    if (typeof args.CommandLine !== 'string') return fallbackDecision();
    const v = bashGuardVerdict(args.CommandLine, cwd, input.conversationId);
    if (v) return v;
    if (args.BypassSandbox === true) {
      if (!inAdapter) {
        // agy retries a command its sandbox blocked with BypassSandbox:true, unprompted in auto
        // mode; the operator sees that retry before it runs outside the sandbox.
        return {
          decision: 'force_ask',
          reason: 'This command asks to run outside agy\'s sandbox (BypassSandbox), usually after the sandbox blocked it.',
        };
      }
      if (process.env.HOV_AGY_BYPASS !== 'allow') {
        return {
          decision: 'deny',
          reason: 'Sandbox bypass refused in adapter runs: the command was blocked by agy\'s sandbox and may not run outside it. Set HOV_AGY_BYPASS=allow to permit bypasses after dcg and the guards.',
        };
      }
    }
    return { decision: 'allow' };
  }

  if (isReadOnlyName(tc.name)) return { decision: 'allow' };
  const home = homeDir();
  const writeIsh = WRITE_ISH.test(tc.name);
  let raw = [];
  for (const k of PATH_KEYS) {
    if (args[k] === undefined) continue;
    if (typeof args[k] !== 'string') return fallbackDecision();
    if (args[k]) raw.push(args[k]);
  }
  if (writeIsh && !raw.length) {
    raw = Object.values(args).filter((v) => typeof v === 'string' && /^(\/|~|file:)/i.test(v));
    if (!raw.length && inAdapter) {
      return { decision: 'deny', reason: 'Write tool with no recognisable path refused in adapter runs: ' + tc.name };
    }
  }
  if (!raw.length) return { decision: 'allow' };

  // The rules that go by a path's own names judge every path first, as they always have, so
  // whatever they refuse is refused in the same words.
  const allowed = [];
  for (const t of raw) {
    const n = normalisePath(t, home);
    if (n === null) {
      if (inAdapter) return { decision: 'deny', reason: 'Unresolvable path (scheme, NUL or ~ without a home) refused in adapter runs: ' + t };
      return { decision: 'force_ask', reason: 'Unresolvable path: ' + t };
    }
    for (const reading of n) {
      const candidates = readings(reading, cwd);
      if (candidates.has(null)) {
        return {
          decision: inAdapter ? 'deny' : 'force_ask',
          reason: 'Path the guard cannot follow to the file it lands on (a link loop, more than ' + MAX_LINK_HOPS
            + ' links, a path too long to examine, or a folder it may not look inside): ' + t,
        };
      }
      if (isProtected(candidates, home)) {
        return {
          decision: inAdapter ? 'deny' : 'force_ask',
          reason: 'Protected file (permission or hook surface): ' + t,
        };
      }
      allowed.push({ typed: t, reading });
    }
  }
  // No path's own names protect it. The settings and agent-config names are followed once for
  // the call, since the same names stand behind every path it carries, and the reason says which
  // name leads to the file.
  const from = writtenFrom(cwd);
  const named = namedPlaces(home, from);
  for (const one of allowed) {
    const leader = leadingName(one.reading, from, named);
    if (leader) {
      return {
        decision: inAdapter ? 'deny' : 'force_ask',
        reason: 'Protected file (permission or hook surface): ' + one.typed + ' (' + leader + ' leads to it)',
      };
    }
  }
  return { decision: 'allow' };
}

function getDeadlineMs() {
  return Number(process.env.HOV_AGY_DEADLINE_MS) > 0 ? Number(process.env.HOV_AGY_DEADLINE_MS) : 10000;
}

function toChunkBuffer(d) {
  return typeof d === 'string' ? Buffer.from(d, 'utf8') : Buffer.from(d);
}

function hasOpenStdin() {
  try {
    fs.fstatSync(0);
    return true;
  } catch (_) {
    return false;
  }
}

function runWorker() {
  // Child: evaluate and print. May block on git; the parent enforces the deadline.
  if (!hasOpenStdin()) {
    emit(fallbackDecision());
    return;
  }
  const chunks = [];
  process.stdin.on('data', (d) => { chunks.push(toChunkBuffer(d)); });
  process.stdin.on('error', () => emit(fallbackDecision()));
  process.stdin.on('end', () => {
    const wbuf = chunks.length === 0 ? '' : Buffer.concat(chunks).toString('utf8');
    try { emit(evaluate(JSON.parse(wbuf))); } catch (_) { emit(fallbackDecision()); }
  });
}

function runParent(workerExe, workerArgs) {
  // Parent: git-guard blocks its event loop on synchronous git calls, so evaluate in a
  // child that is killed at the deadline; this process stays free to print the fallback.
  if (!hasOpenStdin()) {
    emit(fallbackDecision());
    return;
  }
  const deadlineMs = getDeadlineMs();
  setTimeout(() => emit(fallbackDecision()), deadlineMs).unref();
  const chunks = [];
  process.stdin.on('data', (d) => { chunks.push(toChunkBuffer(d)); });
  process.stdin.on('error', () => emit(fallbackDecision()));
  process.stdin.on('end', () => {
    const buf = chunks.length === 0 ? '' : Buffer.concat(chunks).toString('utf8');
    if (adviseChild()) {
      let toolName = 'unknown';
      try {
        const tc = JSON.parse(buf).toolCall;
        if (tc && typeof tc.name === 'string' && tc.name) toolName = tc.name;
      } catch (_) { /* keep 'unknown' */ }
      return emit({
        decision: 'deny',
        reason: 'Tool call "' + toolName + '" refused inside text-only hov-advise child run (HOV_ADVISE_CHILD=1).',
      });
    }
    // A read-only tool name is decided here from the name alone (no file system, no git), the
    // same answer evaluate() gives, without paying for a second process on every read.
    try {
      const tc = JSON.parse(buf).toolCall;
      if (tc && typeof tc.name === 'string' && isReadOnlyName(tc.name)) return emit({ decision: 'allow' });
    } catch (_) { /* the worker decides */ }
    try {
      const child = require('node:child_process').spawn(workerExe, workerArgs, { stdio: ['pipe', 'pipe', 'ignore'] });
      const outChunks = [];
      const kill = setTimeout(() => {
        try { child.kill('SIGKILL'); } catch (_) { /* gone */ }
        emit(fallbackDecision());
      }, Math.max(1, deadlineMs - 200));
      child.stdout.on('data', (d) => { outChunks.push(toChunkBuffer(d)); });
      child.on('error', () => emit(fallbackDecision()));
      child.on('close', (code) => {
        clearTimeout(kill);
        const out = outChunks.length === 0 ? '' : Buffer.concat(outChunks).toString('utf8');
        try {
          const parsed = JSON.parse(out);
          if (code === 0 && parsed && typeof parsed.decision === 'string') return emit(parsed);
        } catch (_) { /* fall through */ }
        emit(fallbackDecision());
      });
      child.stdin.on('error', () => {});
      child.stdin.end(buf);
    } catch (_) {
      emit(fallbackDecision());
    }
  });
}

if (require.main === module) {
  if (process.argv[2] === '--worker') {
    runWorker();
  } else {
    runParent(process.execPath, [__filename, '--worker']);
  }
}

// resolveReal is shared with omp/extension/lib/omp-surface.ts, the same check for omp.
module.exports = { evaluate, runParent, runWorker, resolveReal, resolveNearest };
