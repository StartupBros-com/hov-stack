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
 *   HOV_AGY_ADAPTER=1      adapter run: deny instead of ask, confine writes
 *   HOV_AGY_BYPASS=allow   adapter run: let BypassSandbox:true commands run after
 *                          dcg and git-guard judged them (default: deny)
 *   HOV_AGY_DEADLINE_MS    internal deadline, default 10000 (below hooks.json's 15 s)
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

// Basenames settings-guard treats as the permission surface.
const GUARDED_BASENAMES = new Set(['settings.json', 'settings.local.json', 'managed-settings.json']);
const PATH_KEYS = ['Path', 'TargetFile', 'AbsolutePath', 'FilePath', 'path', 'file_path'];
const READ_ONLY = /^(read|view|list|grep|find|search|codebase)/i;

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

function isProtected(p, cwd) {
  const home = os.homedir();
  const lexical = path.resolve(cwd || process.cwd(), p);
  const real = resolveReal(p, cwd);
  const exact = [
    path.join(home, '.gemini', 'config', 'hooks.json'),
    path.join(home, '.gemini', 'antigravity-cli', 'settings.json'),
  ];
  const hooksDir = path.join(home, '.claude', 'hooks');
  for (const cand of new Set([lexical, real])) {
    const base = path.basename(cand);
    if (GUARDED_BASENAMES.has(base)) return true;
    if (base === 'hooks.json' && path.basename(path.dirname(cand)) === '.agents') return true;
    for (const e of exact) {
      if (cand === e || cand === resolveReal(e)) return true;
    }
    if (within(cand, hooksDir) || within(cand, resolveReal(hooksDir))) return true;
  }
  return false;
}

function gitGuardVerdict(command, cwd, sessionId) {
  const raw = JSON.stringify({
    hook_event_name: 'PreToolUse',
    tool_name: 'Bash',
    tool_input: { command },
    cwd,
    session_id: sessionId,
  });
  const out = require('../PreToolUse/git-guard.js').run(raw);
  if (typeof out !== 'string' || out === raw) return null;
  let parsed;
  try { parsed = JSON.parse(out); } catch (_) { return null; }
  const h = parsed && parsed.hookSpecificOutput;
  if (!h) return null;
  const reason = h.permissionDecisionReason || 'git-guard';
  if (h.permissionDecision === 'deny') return { decision: 'deny', reason };
  if (h.permissionDecision === 'ask') return { decision: 'force_ask', reason };
  return null;
}

function evaluate(input) {
  const tc = input && input.toolCall;
  if (!tc || typeof tc.name !== 'string' || !tc.name) return fallbackDecision();
  const args = tc.args && typeof tc.args === 'object' ? tc.args : {};
  const cwd = typeof input.cwd === 'string' && input.cwd ? input.cwd : process.cwd();
  const inAdapter = adapter();

  if (tc.name === 'run_command') {
    if (typeof args.CommandLine !== 'string') return fallbackDecision();
    const v = gitGuardVerdict(args.CommandLine, cwd, input.conversationId);
    if (v) return v;
    if (inAdapter && args.BypassSandbox === true && process.env.HOV_AGY_BYPASS !== 'allow') {
      return {
        decision: 'deny',
        reason: 'Sandbox bypass refused in adapter runs: the command was blocked by agy\'s sandbox and may not run outside it. Set HOV_AGY_BYPASS=allow to permit bypasses after dcg and git-guard.',
      };
    }
    return { decision: 'allow' };
  }

  if (READ_ONLY.test(tc.name)) return { decision: 'allow' };
  const targets = PATH_KEYS.map((k) => args[k]).filter((v) => typeof v === 'string' && v);
  if (!targets.length) return { decision: 'allow' };

  const workspaces = (Array.isArray(input.workspacePaths) ? input.workspacePaths : [])
    .filter((w) => typeof w === 'string' && w)
    .map((w) => resolveReal(w, cwd));
  const tmp = resolveReal(os.tmpdir());
  for (const t of targets) {
    if (isProtected(t, cwd)) {
      return {
        decision: inAdapter ? 'deny' : 'force_ask',
        reason: 'Protected file (permission or hook surface): ' + t,
      };
    }
    if (inAdapter) {
      const real = resolveReal(t, cwd);
      if (!workspaces.some((w) => within(real, w)) && !within(real, tmp)) {
        return { decision: 'deny', reason: 'Write outside the workspace and TMPDIR refused in adapter runs: ' + t };
      }
    }
  }
  return { decision: 'allow' };
}

const deadlineMs = Number(process.env.HOV_AGY_DEADLINE_MS) > 0 ? Number(process.env.HOV_AGY_DEADLINE_MS) : 10000;
setTimeout(() => emit(fallbackDecision()), deadlineMs).unref();

let buf = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { buf += d; });
process.stdin.on('error', () => emit(fallbackDecision()));
process.stdin.on('end', () => {
  try {
    emit(evaluate(JSON.parse(buf)));
  } catch (_) {
    emit(fallbackDecision());
  }
});
