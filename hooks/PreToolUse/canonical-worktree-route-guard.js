'use strict';
/**
 * Enforce enrolled repository authority before EnterWorktree can create a second
 * independent worktree fleet. Policy/state resolution is delegated to the
 * stdlib-only resolver so shell entry points and this hook share classifications.
 *
 * And refuse to enter a worktree under helpers that are still running, because
 * Claude Code then refuses every command they run (see cutOff).
 */
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { allow, deny, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');

const REPO_ROOT = process.env.HOV_HOOKS_DIR
  ? path.resolve(process.env.HOV_HOOKS_DIR, '..')
  : path.resolve(__dirname, '..', '..');
const RESOLVER = process.env.REPO_ROUTE_RESOLVER
  || path.join(REPO_ROOT, 'scripts', 'repo-route.py');

function resolve(cwd) {
  const out = execFileSync('python3', [RESOLVER, 'resolve', '--repo', cwd, '--format', 'json'], {
    encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 5000,
    env: process.env,
  });
  return JSON.parse(out);
}

const HELPER_QUIET_MS = 15 * 60 * 1000;
const COMMAND_QUIET_MS = 35 * 60 * 1000; // a command may run for 30 minutes without a word
const TAIL_BYTES = 1024 * 1024;

const real = (p) => { try { return fs.realpathSync(p); } catch { return path.resolve(p); } };

function lastRecord(file) {
  const fd = fs.openSync(file, 'r');
  try {
    const size = fs.fstatSync(fd).size; // the native build takes no destructuring here
    const tail = Buffer.alloc(Math.min(size, TAIL_BYTES));
    fs.readSync(fd, tail, 0, tail.length, size - tail.length);
    for (const line of tail.toString('utf8').split('\n').reverse()) {
      // Notes of the harness follow a helper's last answer: only turns say whether it is over.
      try { const record = JSON.parse(line); if (record.type === 'user' || record.type === 'assistant') return record; } catch { /* cut or empty line */ }
    }
  } finally { fs.closeSync(fd); }
  return null;
}

function isOver(record) {
  if (record.toolEndsTurn) return true; // a workflow agent's StructuredOutput
  if (record.type === 'assistant') return !['tool_use', 'pause_turn', null, undefined].includes(record.message?.stop_reason);
  const said = record.message?.content;
  return (Array.isArray(said) ? said : [{ text: said }]).some((part) => typeof part?.text === 'string' && part.text.startsWith('[Request interrupted by user'));
}

/**
 * The running helpers whose shell this EnterWorktree would cut off for good
 * (anthropics/claude-code#98307, seen on 2.1.358; delete this check when it is fixed).
 * Replayed on the entries of 2026-12-18 to 12-25: helpers in the worktree being entered,
 * or in one of their own, all kept their shell (111 of 111); of the others that ran a
 * command afterwards, 99 of 105 were refused, and most never ran one again.
 */
function cutOff(input, now = Date.now()) {
  // A helper that enters a worktree moves only itself.
  if (input.agent_id || typeof input.transcript_path !== 'string') return [];
  const dir = path.join(input.transcript_path.replace(/\.jsonl$/, ''), 'subagents');
  let files;
  try { files = fs.readdirSync(dir, { recursive: true }); } catch { return []; }
  const ti = input.tool_input || {};
  const target = ti.path ? real(path.resolve(input.cwd || process.cwd(), ti.path)) : null;
  const found = [];
  for (const name of files) {
    if (!/(^|[\\/])agent-[^\\/]*\.jsonl$/.test(name)) continue;
    const file = path.join(dir, name);
    try {
      const quiet = now - fs.statSync(file).mtimeMs;
      if (quiet > COMMAND_QUIET_MS) continue;
      let meta = {};
      try { meta = JSON.parse(fs.readFileSync(file.replace(/\.jsonl$/, '.meta.json'), 'utf8')); } catch { /* none yet */ }
      if (meta.finished || meta.worktreePath || meta.agentType === 'lean-reader') continue; // lean-reader has no shell
      const last = lastRecord(file);
      // No turn in the tail means one too long for it, so the helper was at work just now.
      if (last && (isOver(last) || (target && last.cwd && real(last.cwd) === target))) continue;
      if (quiet > HELPER_QUIET_MS && last?.type !== 'assistant') continue;
      found.push(String(meta.description || meta.agentType || path.basename(name, '.jsonl')).replace(/\s+/g, ' ').slice(0, 60));
    } catch { /* gone or unreadable: not a reason to refuse */ }
  }
  return found;
}

function run(rawInput) {
  const routed = route(rawInput);
  let input;
  try {
    if (JSON.parse(routed).hookSpecificOutput?.permissionDecision === 'deny') return routed;
    input = JSON.parse(rawInput);
  } catch { return routed; }
  const helpers = cutOff(input);
  if (!helpers.length) return routed;
  const names = helpers.slice(0, 4).map((name) => `"${name}"`).join(', ') + (helpers.length > 4 ? ` and ${helpers.length - 4} more` : '');
  return deny(`[canonical-worktree-route-guard] Not yet: ${helpers.length === 1 ? 'a helper' : `${helpers.length} helpers`} of this chat still running (${names}) would lose the shell for good, because Claude Code refuses their every command once you enter a worktree they did not start in (anthropics/claude-code#98307). Wait for their results, then enter. Stop the ones you no longer need with TaskStop. Next time, enter first and start helpers after.`);
}

function route(rawInput) {
  let input;
  try { input = JSON.parse(rawInput); } catch {
    return deny('[canonical-worktree-route-guard] Hook input is malformed; refusing EnterWorktree because its target cannot be verified.');
  }
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    return deny('[canonical-worktree-route-guard] Hook input is not an object; refusing EnterWorktree because its target cannot be verified.');
  }
  setDenyContext({
    guard: 'canonical-worktree-route-guard', cwd: input.cwd || process.cwd(),
    sessionId: input.session_id, agentId: input.agent_id, tool: input.tool_name || 'EnterWorktree', command: '',
  });
  try {
    const ti = input.tool_input || {};
    const existingEntry = Boolean(ti.path && !ti.name);
    // Existing-worktree entry can originate from a parent/multi-repo workspace.
    // Authorize the target repository, not the caller's cwd; otherwise a benign
    // parent path can launder entry into a noncanonical clone's worktree.
    const cwd = input.cwd || process.cwd();
    const subject = existingEntry ? path.resolve(cwd, ti.path) : cwd;
    const result = resolve(subject);
    const state = result.classification;
    const knownStates = new Set([
      'canonical', 'canonical-sibling', 'noncanonical-independent-clone',
      'unregistered', 'unhosted', 'unverified', 'ambiguous', 'misconfigured', 'error',
    ]);
    if (typeof state !== 'string' || !knownStates.has(state)) {
      return deny(`[canonical-worktree-route-guard] Unknown repository route classification (${state || 'missing'}); refusing EnterWorktree before effect.`);
    }
    if (state === 'unhosted') return rawInput;
    if (['unverified', 'ambiguous', 'misconfigured', 'error'].includes(state)) {
      return deny(`[canonical-worktree-route-guard] Cannot verify repository route (${result.error || state}); refusing EnterWorktree before it creates or enters worktree state.`);
    }
    const mode = result.mode || 'observe';
    if (state === 'unregistered') {
      if (!result.route || mode === 'observe') return rawInput;
      if (mode === 'warn') {
        return allow(`[canonical-worktree-route-guard] ${result.route} has no authority registered on this host; warn rollout allows this EnterWorktree call. Bootstrap the canonical launchpad before promotion to enforce.`);
      }
      return deny(`[canonical-worktree-route-guard] ${result.route} is enrolled in enforce mode but has no canonical authority registered on this host. Bootstrap the launchpad before entering or creating worktrees.`);
    }
    if (result.canonical_missing) {
      if (existingEntry && state === 'canonical-sibling') return rawInput;
      return deny(`[canonical-worktree-route-guard] ${result.route}'s canonical launchpad is missing. Only an existing linked sibling may be resumed; independent clones and new work are suppressed until authority is restored.`);
    }
    if (mode === 'observe') return rawInput;
    if (mode === 'warn') {
      return allow(`[canonical-worktree-route-guard] ${result.route} is ${state}; warn rollout allows this EnterWorktree call. Planned work should use wt-new.sh --issue from the canonical authority.`);
    }
    if (state === 'noncanonical-independent-clone') {
      return deny(`[canonical-worktree-route-guard] ${result.route} is an independent noncanonical clone. Enter or create worktrees from ${result.canonical_path}; use wt-new.sh --issue for planned work.`);
    }
    if (existingEntry && state === 'canonical-sibling') return rawInput;
    if (existingEntry && state === 'canonical') return rawInput;
    return deny(`[canonical-worktree-route-guard] ${result.route} is enrolled in enforce mode. EnterWorktree with a name is refused here; EnterWorktree with path set to an existing worktree is allowed. Step 1: from ${result.canonical_path} run ~/.claude/scripts/wt-new.sh <repo> <slug>, with --issue N for an existing issue, or --new-issue "Title" --body-file F whose body has Acceptance Criteria, Planted negative and No-Claim Boundary sections. An issue is optional for trivial work if you open its PR this session. Step 2: call EnterWorktree with path set to the worktree: line it prints.`);
  } catch (error) {
    return deny(`[canonical-worktree-route-guard] Route resolver failed (${error.message || error}); refusing EnterWorktree before effect.`);
  }
}

module.exports = { run, resolve, cutOff };
if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { if (data.length < 1024 * 1024) data += chunk; });
  process.stdin.on('end', () => writeHookOutput(run(data), data));
}
