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
 *   HOV_AGY_BYPASS=allow   adapter run: let BypassSandbox:true commands run after
 *                          dcg and git-guard judged them (default: deny)
 *   HOV_AGY_DEADLINE_MS    internal deadline, default 10000 (well below the hook's
 *                          30 s timeout in agy's hooks.json)
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const adapter = () => process.env.HOV_AGY_ADAPTER === '1';
const fallbackDecision = () => ({
  decision: adapter() ? 'deny' : 'force_ask',
  reason: 'agy-guard could not evaluate this tool call (' + (adapter() ? 'adapter run' : 'direct session') + ').',
});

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
// Shorter than any system's limit on a whole path (1,024 bytes on macOS, 4,096 on Linux). When
// the system calls a path this short too long, it means one name in it, not the whole path.
const SHORT_PATH_BYTES = 1024;
const parts = (p) => String(p).split(path.sep === '\\' ? /[\\/]+/ : '/');
const within = (child, parent) => child === parent || child.startsWith(parent.endsWith(path.sep) ? parent : parent + path.sep);

/**
 * The path the operating system reaches for p, or null when the guard cannot tell. Components are
 * taken left to right: a link is followed where it stands, and `..` steps up from where the link
 * led. path.resolve() drops `..` first, so for `link/../x` it names a different file than the one
 * a write lands on. A part that does not exist yet is appended as written, and a link whose
 * target is missing is still followed.
 *
 * Nothing under a part that is not there can be a link, so those parts are appended unexamined.
 * A name the system calls too long for its folder is not there either: no tool can open it.
 *
 * null means the walk was given up: more than MAX_LINK_HOPS links (a loop, or a chain this guard
 * will not vouch for), or a part under folders that exist that could not be examined (an
 * unreadable folder, or a real path past the system's limit, which a tool can still reach by a
 * shorter name through a link). Callers treat null as protected.
 */
function resolveReal(p, cwd) {
  let typed = String(p);
  if (!path.isAbsolute(typed)) {
    // The starting folder is walked the same way, so a link or `..` in it is followed too.
    const base = String(cwd || process.cwd());
    typed = (path.isAbsolute(base) ? base : path.resolve(base)) + path.sep + typed;
  }
  let cur = path.parse(typed).root;
  const todo = parts(typed.slice(cur.length));
  let hops = 0;
  let gone = null; // the first part found not to be there, while cur is at or under it
  while (todo.length) {
    const part = todo.shift();
    if (part === '' || part === '.') continue;
    if (part === '..') {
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
      const code = e && e.code;
      if (NOT_THERE.has(code) || (code === 'ENAMETOOLONG' && Buffer.byteLength(next) < SHORT_PATH_BYTES)) gone = next;
      else return null;
    }
    if (target === null) { cur = next; continue; }
    hops += 1;
    if (hops > MAX_LINK_HOPS) return null;
    const root = path.isAbsolute(target) ? path.parse(target).root : '';
    if (root) cur = root;
    todo.unshift(...parts(target.slice(root.length)));
  }
  return cur;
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
  return new Set([lexical, resolveNearest(lexical), resolveReal(lexical), resolveReal(p, cwd)]);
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
// opinion) or a hookSpecificOutput decision. whatsapp-guard also runs the Discord and Resend
// write guards (the message sends); runner-guard stops CI-runner restarts and process-group kills.
const BASH_GUARDS = ['git-guard', 'whatsapp-guard', 'runner-guard'];

// Static lazy require map: stays lazy under Node (reads/writes never load Bash guards)
// while remaining statically traceable by ScriptC and manifest closure checks.
function loadBashGuard(name) {
  if (name === 'git-guard') return require('../PreToolUse/git-guard.js');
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
  const raw = JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    tool_input: { command },
    cwd,
    session_id: sessionId,
  });
  for (const name of BASH_GUARDS) {
    setDenyContext(null);
    const mod = loadBashGuard(name);
    if (!mod || typeof mod.run !== 'function') continue;
    const out = mod.run(raw);
    if (typeof out !== 'string' || out === raw) continue;
    let parsed;
    try { parsed = JSON.parse(out); } catch (_) { continue; }
    const h = parsed && parsed.hookSpecificOutput;
    if (!h) continue;
    const reason = h.permissionDecisionReason || name;
    if (h.permissionDecision === 'deny') return { decision: 'deny', reason };
    if (h.permissionDecision === 'ask') return { decision: adapter() ? 'deny' : 'force_ask', reason };
  }
  return null;
}

function evaluate(input) {
  const tc = input && input.toolCall;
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
            + ' links, or a folder it cannot read): ' + t,
        };
      }
      if (isProtected(candidates, home)) {
        return {
          decision: inAdapter ? 'deny' : 'force_ask',
          reason: 'Protected file (permission or hook surface): ' + t,
        };
      }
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
