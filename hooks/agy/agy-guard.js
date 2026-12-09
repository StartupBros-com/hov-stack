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
 *   HOV_AGY_ADAPTER=1      adapter run: deny instead of ask, confine writes, refuse the
 *                          background-work tools (BACKGROUND_TOOLS)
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

/** Strip file://, percent-decode and expand ~; null for anything with a scheme left or a NUL. */
function normalisePath(p, home) {
  if (p.includes('\0')) return null;
  let v = p;
  if (/^file:\/\//i.test(v)) {
    try { v = decodeURIComponent(v.replace(/^file:\/\/[^/]*/i, '')); } catch (_) { return null; }
    if (v.includes('\0')) return null;
  }
  if (v === '~' || v.startsWith('~/')) {
    if (!home) return null;
    v = path.join(home, v.slice(1));
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(v)) return null;
  return v;
}

/** realpath of p; for a path that does not exist yet, realpath of its nearest existing ancestor plus the rest. */
function resolveReal(p, cwd) {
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

const within = (child, parent) => child === parent || child.startsWith(parent.endsWith(path.sep) ? parent : parent + path.sep);

/** The scratch root writes may use: $TMPDIR only when it sits under a conventional temp area or strictly inside home, else /tmp. */
function tmpRoot(home) {
  const fixed = resolveReal('/tmp');
  let t;
  try { t = resolveReal(os.tmpdir()); } catch (_) { return fixed; }
  const areas = ['/tmp', '/var/tmp', '/private/tmp', '/var/folders', '/private/var/folders'].map((a) => resolveReal(a));
  const inArea = areas.some((a) => t !== a && within(t, a)) || t === fixed;
  const h = home ? resolveReal(home) : null;
  const inHome = h && t !== h && within(t, h);
  return inArea || inHome ? t : fixed;
}

function isProtected(p, cwd, home) {
  if (!home) return true;
  const lexical = path.resolve(cwd || process.cwd(), p);
  const real = resolveReal(p, cwd);
  const exact = [
    path.join(home, '.gemini', 'config', 'hooks.json'),
    path.join(home, '.gemini', 'config', 'AGENTS.md'),
    path.join(home, '.gemini', 'config', 'skills.json'),
    path.join(home, '.gemini', 'config', 'mcp_config.json'),
    path.join(home, '.gemini', 'config', 'plugins.json'),
    path.join(home, '.gemini', 'antigravity-cli', 'settings.json'),
  ];
  const hooksDir = path.join(home, '.claude', 'hooks');
  for (const cand of new Set([lexical, real])) {
    const base = path.basename(cand);
    const parent = path.basename(path.dirname(cand));
    if (GUARDED_BASENAMES.has(base) && CONFIG_DIRS.has(parent)) return true;
    if (AGY_AGENT_CONFIG_BASENAMES.has(base) && parent === '.agents') return true;
    for (const e of exact) {
      if (cand === e || cand === resolveReal(e)) return true;
    }
    if (within(cand, hooksDir) || within(cand, resolveReal(hooksDir))) return true;
  }
  return false;
}

// Claude Code's Bash guards, run on agy's run_command in this order. Each exports run(rawInput),
// which takes a Claude-shaped PreToolUse payload and returns either that payload unchanged (no
// opinion) or a hookSpecificOutput decision. whatsapp-guard also runs the Discord and Resend
// write guards (the message sends); runner-guard stops CI-runner restarts and process-group kills.
const BASH_GUARDS = ['git-guard', 'whatsapp-guard', 'runner-guard'];

/**
 * The first deny or ask any Bash guard gives, translated for agy. An ask becomes force_ask in
 * the operator's own sessions and deny in adapter runs, where nobody is at agy's prompt.
 */
function bashGuardVerdict(command, cwd, sessionId) {
  const raw = JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    tool_input: { command },
    cwd,
    session_id: sessionId,
  });
  for (const name of BASH_GUARDS) {
    const out = require('../PreToolUse/' + name + '.js').run(raw);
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

  const workspaces = (Array.isArray(input.workspacePaths) ? input.workspacePaths : [])
    .filter((w) => typeof w === 'string' && w)
    .map((w) => resolveReal(w, cwd));
  if (typeof input.artifactDirectoryPath === 'string' && path.isAbsolute(input.artifactDirectoryPath)) {
    workspaces.push(resolveReal(input.artifactDirectoryPath));
  }
  const tmp = tmpRoot(home);
  for (const t of raw) {
    const n = normalisePath(t, home);
    if (n === null) {
      if (inAdapter) return { decision: 'deny', reason: 'Unresolvable path (scheme, NUL or ~ without a home) refused in adapter runs: ' + t };
      return { decision: 'force_ask', reason: 'Unresolvable path: ' + t };
    }
    if (isProtected(n, cwd, home)) {
      return {
        decision: inAdapter ? 'deny' : 'force_ask',
        reason: 'Protected file (permission or hook surface): ' + t,
      };
    }
    if (inAdapter) {
      const real = resolveReal(n, cwd);
      if (!workspaces.some((w) => within(real, w)) && !within(real, tmp)) {
        return { decision: 'deny', reason: 'Write outside the workspace and TMPDIR refused in adapter runs: ' + t };
      }
    }
  }
  return { decision: 'allow' };
}

const deadlineMs = Number(process.env.HOV_AGY_DEADLINE_MS) > 0 ? Number(process.env.HOV_AGY_DEADLINE_MS) : 10000;

if (process.argv[2] === '--worker') {
  // Child: evaluate and print. May block on git; the parent enforces the deadline.
  let wbuf = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => { wbuf += d; });
  process.stdin.on('end', () => {
    try { emit(evaluate(JSON.parse(wbuf))); } catch (_) { emit(fallbackDecision()); }
  });
} else {
  // Parent: git-guard blocks its event loop on synchronous git calls, so evaluate in a
  // child that is killed at the deadline; this process stays free to print the fallback.
  setTimeout(() => emit(fallbackDecision()), deadlineMs).unref();
  let buf = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => { buf += d; });
  process.stdin.on('error', () => emit(fallbackDecision()));
  process.stdin.on('end', () => {
    // A read-only tool name is decided here from the name alone (no file system, no git), the
    // same answer evaluate() gives, without paying for a second node process on every read.
    try {
      const tc = JSON.parse(buf).toolCall;
      if (tc && typeof tc.name === 'string' && isReadOnlyName(tc.name)) return emit({ decision: 'allow' });
    } catch (_) { /* the worker decides */ }
    try {
      const child = require('node:child_process').spawn(process.execPath, [__filename, '--worker'], { stdio: ['pipe', 'pipe', 'ignore'] });
      let out = '';
      const kill = setTimeout(() => {
        try { child.kill('SIGKILL'); } catch (_) { /* gone */ }
        emit(fallbackDecision());
      }, Math.max(1, deadlineMs - 200));
      child.stdout.setEncoding('utf8');
      child.stdout.on('data', (d) => { out += d; });
      child.on('error', () => emit(fallbackDecision()));
      child.on('close', (code) => {
        clearTimeout(kill);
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
