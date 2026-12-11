#!/usr/bin/env node
/**
 * Unified multi-call native hook dispatcher (Phases 1-3, #1218 / #1228 / #1251).
 *
 * Runs identically under Node.js (canonical runtime oracle) and when compiled
 * to a single standalone executable via `scripts/build-native.mjs`
 * (pinned `scriptc`, `--node-islands=off`).
 *
 * Usage:
 *   hov-hooks <subcommand>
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

// Always-loaded hot-path guards for `bash-all`.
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
let _readCeilingChunk = null;
let _structuredOutputUnwrap = null;
let _canonicalWorktreeRouteGuard = null;
let _settingsGuard = null;
let _peerLoopGuard = null;
let _loopGuard = null;
let _autoFormat = null;
let _papercutLog = null;
let _skillMentionResolver = null;
let _agyGuard = null;
let _agyPapercutLog = null;
let _agyAutoFormat = null;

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
function getReadCeilingChunk() {
  if (!_readCeilingChunk) _readCeilingChunk = require('../PreToolUse/read-ceiling-chunk.js');
  return _readCeilingChunk;
}
function getStructuredOutputUnwrap() {
  if (!_structuredOutputUnwrap) _structuredOutputUnwrap = require('../PreToolUse/structured-output-unwrap.js');
  return _structuredOutputUnwrap;
}
function getCanonicalWorktreeRouteGuard() {
  if (!_canonicalWorktreeRouteGuard) {
    _canonicalWorktreeRouteGuard = require('../PreToolUse/canonical-worktree-route-guard.js');
  }
  return _canonicalWorktreeRouteGuard;
}
function getSettingsGuard() {
  if (!_settingsGuard) _settingsGuard = require('../PreToolUse/settings-guard.js');
  return _settingsGuard;
}
function getPeerLoopGuard() {
  if (!_peerLoopGuard) _peerLoopGuard = require('../PreToolUse/peer-loop-guard.js');
  return _peerLoopGuard;
}
function getLoopGuard() {
  if (!_loopGuard) _loopGuard = require('../PreToolUse/loop-guard.js');
  return _loopGuard;
}
function getAutoFormat() {
  if (!_autoFormat) _autoFormat = require('../PostToolUse/auto-format.js');
  return _autoFormat;
}
function getPapercutLog() {
  if (!_papercutLog) _papercutLog = require('../PostToolUseFailure/papercut-log.js');
  return _papercutLog;
}
function getSkillMentionResolver() {
  if (!_skillMentionResolver) {
    _skillMentionResolver = require('../UserPromptSubmit/skill-mention-resolver.js');
  }
  return _skillMentionResolver;
}
function getAgyGuard() {
  if (!_agyGuard) _agyGuard = require('../agy/agy-guard.js');
  return _agyGuard;
}
function getAgyPapercutLog() {
  if (!_agyPapercutLog) _agyPapercutLog = require('../agy/agy-papercut-log.js');
  return _agyPapercutLog;
}
function getAgyAutoFormat() {
  if (!_agyAutoFormat) _agyAutoFormat = require('../agy/agy-auto-format.js');
  return _agyAutoFormat;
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
  'read-ceiling-chunk',
  'structured-output-unwrap',
  'canonical-worktree-route-guard',
  'settings-guard',
  'peer-loop-guard',
  'loop-guard',
  'auto-format',
  'auto-format-raw',
  'papercut-log',
  'skill-mention-resolver',
  'agy-guard',
  'agy-guard-worker',
  'agy-papercut-log',
  'agy-auto-format',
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
  switch (subcmd) {
    case 'bash-all':
      return runBashAll(raw);
    case 'grep-cost-guard':
      return grepCostGuard.run(raw);
    case 'git-guard':
      return isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })
        ? gitGuard.run(raw)
        : raw;
    case 'git-guard-raw':
      return gitGuard.run(raw);
    case 'heavy-job-admission':
      return heavyJobAdmission.run(raw);
    case 'whatsapp-guard':
      return whatsappGuard.run(raw);
    case 'discord-write-guard':
      return getDiscordWriteGuard().run(raw);
    case 'resend-write-guard':
      return getResendWriteGuard().run(raw);
    case 'shape-rewrite':
      return shapeRewrite.run(raw);
    case 'runner-guard':
      return getRunnerGuard().run(raw);
    case 'pgrep-self-match-guard':
      return getPgrepSelfMatchGuard().run(raw);
    case 'read-ceiling-chunk':
      return getReadCeilingChunk().run(raw);
    case 'structured-output-unwrap':
      return getStructuredOutputUnwrap().run(raw);
    case 'canonical-worktree-route-guard':
      return getCanonicalWorktreeRouteGuard().run(raw);
    case 'settings-guard':
      return getSettingsGuard().run(raw);
    case 'peer-loop-guard':
      return getPeerLoopGuard().run(raw);
    case 'loop-guard':
      return getLoopGuard().run(raw);
    case 'auto-format':
      return isHookEnabled('post:edit:format', { profiles: 'standard,strict' })
        ? getAutoFormat().run(raw)
        : raw;
    case 'auto-format-raw':
      return getAutoFormat().run(raw);
    case 'papercut-log':
      return getPapercutLog().run(raw);
    case 'skill-mention-resolver': {
      try {
        return getSkillMentionResolver().run(raw);
      } catch {
        return '';
      }
    }
    default:
      return null;
  }
}

function emitBeatForSubcommand(subcmd) {
  switch (subcmd) {
    case 'git-guard':
      if (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })) {
        beat(undefined, 'run-with-flags');
      }
      return;
    case 'git-guard-raw':
      beat(undefined, 'git-guard');
      return;
    case 'grep-cost-guard':
    case 'heavy-job-admission':
    case 'whatsapp-guard':
    case 'discord-write-guard':
    case 'resend-write-guard':
    case 'shape-rewrite':
    case 'runner-guard':
    case 'pgrep-self-match-guard':
    case 'canonical-worktree-route-guard':
    case 'settings-guard':
    case 'peer-loop-guard':
    case 'loop-guard':
    case 'bash-all':
      beat(undefined, subcmd);
      return;
    default:
      return;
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
  } else if (subcmd === 'agy-papercut-log') {
    const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
    process.stdout.write(`${getAgyPapercutLog().run(raw)}\n`);
  } else if (subcmd === 'agy-auto-format') {
    const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
    process.stdout.write(`${getAgyAutoFormat().run(raw)}\n`);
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
