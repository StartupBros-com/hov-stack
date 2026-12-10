#!/usr/bin/env node
/**
 * Unified multi-call native hook dispatcher (Phase 1, #1218).
 *
 * Runs identically under Node.js (canonical runtime oracle) and when compiled
 * to a single standalone executable via `scripts/build-native-hooks.mjs`
 * (pinned `scriptc`, `--node-islands=off`).
 *
 * Usage:
 *   hov-hooks <subcommand>
 *
 * Subcommands:
 *   grep-cost-guard      PreToolUse/grep-cost-guard.js
 *   git-guard            PreToolUse/git-guard.js with run-with-flags (pre:git-guard, standard,strict)
 *   git-guard-raw        PreToolUse/git-guard.js without hook-flags gating (for direct unit tests)
 *   heavy-job-admission  PreToolUse/heavy-job-admission.js
 *   whatsapp-guard       PreToolUse/whatsapp-guard.js (includes discord + resend delegation)
 *   discord-write-guard  PreToolUse/discord-write-guard.js
 *   resend-write-guard   PreToolUse/resend-write-guard.js
 *   shape-rewrite        PreToolUse/shape-rewrite.js
 *   runner-guard         PreToolUse/runner-guard.js
 *   pgrep-self-match-guard PreToolUse/pgrep-self-match-guard.js
 *   agy-guard            agy/agy-guard.js (Antigravity CLI PreToolUse guard supervisor)
 *   agy-guard-worker     agy/agy-guard.js --worker (deadline-isolated evaluator)
 *   bash-all             Unified 7-in-1 Bash guard multiplexer (hardStop > deny > ask > rewrite > allow > pass)
 *
 * Introspection (no stdin read, no seam beat):
 *   hov-hooks --version
 *   hov-hooks --list
 *
 * Permanent principle: preserve explicit behavior and authority boundaries;
 * change execution technology only when measured benefits and dual-run parity
 * justify it. Compiler choice stays replaceable behind this entry point.
 */

'use strict';

const { beat, setAutoBeatEnabled } = require('../lib/seam-heartbeat');
if (require.main === module) setAutoBeatEnabled(false);

const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');
const { isHookEnabled } = require('../lib/hook-flags');
const { setDenyContext } = require('../lib/pretooluse-decision');

const gitGuard = require('../PreToolUse/git-guard.js');
const grepCostGuard = require('../PreToolUse/grep-cost-guard.js');
const heavyJobAdmission = require('../PreToolUse/heavy-job-admission.js');
const whatsappGuard = require('../PreToolUse/whatsapp-guard.js');
const shapeRewrite = require('../PreToolUse/shape-rewrite.js');

// Lazy static requires keep ScriptC's static module graph 100% intact while
// letting Node.js fallback skip parsing guards that the current subcommand or
// payload cannot trigger.
let _discordWriteGuard = null;
let _resendWriteGuard = null;
let _runnerGuard = null;
let _pgrepSelfMatchGuard = null;
let _agyGuard = null;
function getDiscordWriteGuard() {
  if (!_discordWriteGuard) _discordWriteGuard = require('../PreToolUse/discord-write-guard.js');
  return _discordWriteGuard;
}
function getResendWriteGuard() {
  if (!_resendWriteGuard) _resendWriteGuard = require('../PreToolUse/resend-write-guard.js');
  return _resendWriteGuard;
}
function getRunnerGuard() {
  if (!_runnerGuard) _runnerGuard = require('../PreToolUse/runner-guard.js');
  return _runnerGuard;
}
function getPgrepSelfMatchGuard() {
  if (!_pgrepSelfMatchGuard) _pgrepSelfMatchGuard = require('../PreToolUse/pgrep-self-match-guard.js');
  return _pgrepSelfMatchGuard;
}
function getAgyGuard() {
  if (!_agyGuard) _agyGuard = require('../agy/agy-guard.js');
  return _agyGuard;
}
// Sound necessary conditions (identical to hooks/bin/node-hook's proven gates):
// every letter of kill/systemctl and pgrep/pkill/pidwait lies in U+0060..U+007F.
const RUNNER_RAW_HINT = /kill|systemctl|\\u00[67]/;
const PGREP_RAW_HINT = /pgrep|pkill|pidwait|\\u00[67]/;

const SUBCOMMANDS = [
  'grep-cost-guard',
  'git-guard',
  'git-guard-raw',
  'heavy-job-admission',
  'whatsapp-guard',
  'discord-write-guard',
  'resend-write-guard',
  'shape-rewrite',
  'runner-guard',
  'pgrep-self-match-guard',
  'agy-guard',
  'agy-guard-worker',
  'bash-all',
];

/**
 * Canonical list of hooks/PreToolUse/*.js guards multiplexed by `bash-all`
 * (read by scripts/check-readme-counts.py and tests/hook-registrations.test.py).
 */
const BASH_ALL_SCRIPTS = [
  'PreToolUse/git-guard.js',
  'PreToolUse/grep-cost-guard.js',
  'PreToolUse/heavy-job-admission.js',
  'PreToolUse/whatsapp-guard.js',
  'PreToolUse/runner-guard.js',
  'PreToolUse/pgrep-self-match-guard.js',
  'PreToolUse/shape-rewrite.js',
];

/**
 * Rank a hook's string output along Claude Code's PreToolUse decision lattice:
 *   5 = hardStop (`continue: false`)
 *   4 = deny
 *   3 = ask
 *   2 = rewrite (`updatedInput`)
 *   1 = allow / other emission
 *   0 = pass-through / quiet
 */
function classifyOutput(output, raw) {
  if (typeof output !== 'string' || output.length === 0 || output === raw) {
    return { rank: 0, output: '' };
  }
  try {
    const obj = JSON.parse(output);
    if (obj && obj.continue === false) return { rank: 5, output };
    const hso = obj && obj.hookSpecificOutput;
    if (hso) {
      if (hso.permissionDecision === 'deny') return { rank: 4, output };
      if (hso.permissionDecision === 'ask') return { rank: 3, output };
      if (hso.updatedInput) return { rank: 2, output };
      if (hso.permissionDecision === 'allow') return { rank: 1, output };
    }
    return { rank: 1, output };
  } catch {
    return { rank: 1, output };
  }
}

/**
 * Run all 7 Bash-only PreToolUse guards in deterministic order and return
 * the highest-precedence verdict (short-circuiting on deny / hardStop).
 *
 * Clears `pretooluse-decision`'s process-level `denyContext` between guards so
 * cross-guard denial attribution cannot leak.
 */
function runBashAll(raw) {
  let best = { rank: 0, output: raw };
  const consider = (fn) => {
    setDenyContext(null);
    let out = raw;
    try {
      out = fn(raw);
    } catch {
      out = raw;
    }
    const c = classifyOutput(out, raw);
    if (c.rank > best.rank) best = c;
  };

  if (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })) {
    consider(gitGuard.run);
    if (best.rank >= 4) return best.output;
  }
  consider(grepCostGuard.run);
  if (best.rank >= 4) return best.output;

  consider(heavyJobAdmission.run);
  if (best.rank >= 4) return best.output;

  consider(whatsappGuard.run);
  if (best.rank >= 4) return best.output;

  if (RUNNER_RAW_HINT.test(raw)) {
    consider(getRunnerGuard().run);
    if (best.rank >= 4) return best.output;
  }

  if (PGREP_RAW_HINT.test(raw)) {
    consider(getPgrepSelfMatchGuard().run);
    if (best.rank >= 4) return best.output;
  }

  consider(shapeRewrite.run);
  return best.output;
}

function dispatch(subcmd, raw) {
  if (subcmd === 'bash-all') return runBashAll(raw);
  if (subcmd === 'grep-cost-guard') return grepCostGuard.run(raw);
  if (subcmd === 'git-guard') {
    return isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })
      ? gitGuard.run(raw)
      : raw;
  }
  if (subcmd === 'git-guard-raw') return gitGuard.run(raw);
  if (subcmd === 'heavy-job-admission') return heavyJobAdmission.run(raw);
  if (subcmd === 'whatsapp-guard') return whatsappGuard.run(raw);
  if (subcmd === 'discord-write-guard') return getDiscordWriteGuard().run(raw);
  if (subcmd === 'resend-write-guard') return getResendWriteGuard().run(raw);
  if (subcmd === 'shape-rewrite') return shapeRewrite.run(raw);
  if (subcmd === 'runner-guard') return getRunnerGuard().run(raw);
  if (subcmd === 'pgrep-self-match-guard') return getPgrepSelfMatchGuard().run(raw);
  return null;
}

function emitBeatForSubcommand(subcmd) {
  if (subcmd === 'git-guard') {
    if (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })) {
      beat(undefined, 'run-with-flags');
    }
    return;
  }
  if (subcmd === 'git-guard-raw') {
    beat(undefined, 'git-guard');
    return;
  }
  if (
    subcmd === 'grep-cost-guard' ||
    subcmd === 'heavy-job-admission' ||
    subcmd === 'whatsapp-guard' ||
    subcmd === 'discord-write-guard' ||
    subcmd === 'resend-write-guard' ||
    subcmd === 'shape-rewrite' ||
    subcmd === 'runner-guard' ||
    subcmd === 'pgrep-self-match-guard' ||
    subcmd === 'bash-all'
  ) {
    beat(undefined, subcmd);
  }
}

if (require.main === module) {
  const subcmd = process.argv[2] || '';
  if (subcmd === '--version') {
    const runtime = process.argv[0] === 'scriptc' ? 'scriptc' : 'node';
    process.stdout.write(`hov-hooks 1 (${runtime})\n`);
  } else if (subcmd === '--list') {
    process.stdout.write(`${SUBCOMMANDS.join('\n')}\n`);
  } else if (subcmd === 'agy-guard') {
    const workerArgs = process.argv[0] === 'scriptc'
      ? ['agy-guard-worker']
      : [__filename, 'agy-guard-worker'];
    getAgyGuard().runParent(process.execPath, workerArgs);
  } else if (subcmd === 'agy-guard-worker') {
    getAgyGuard().runWorker();
  } else {
    const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
    emitBeatForSubcommand(subcmd);
    const result = dispatch(subcmd, raw);
    if (result === null) {
      process.stderr.write(`hov-hooks: unknown subcommand '${subcmd}'\n`);
      process.exitCode = 2;
    } else {
      writeHookOutput(result, raw);
    }
  }
}

module.exports = {
  SUBCOMMANDS,
  BASH_ALL_SCRIPTS,
  classifyOutput,
  runBashAll,
  dispatch,
};
