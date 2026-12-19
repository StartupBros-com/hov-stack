#!/usr/bin/env node
/**
 * Unified multi-call native hook dispatcher (Phases 1-4, #1218 / #1228 / #1251 / #1264).
 *
 * Runs identically under Node.js (canonical runtime oracle) and when compiled
 * to a single standalone executable via `scripts/build-native.mjs`
 * (pinned `scriptc`, `--node-islands=off`).
 *
 * Usage:
 *   hov-hooks <subcommand> [args...]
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
const { executedPieces } = require('../lib/heredoc-scan');

// Always-loaded hot-path guards for `bash-all`.
const gitGuard = require('../PreToolUse/git-guard.js');
const hovGuard = require('../PreToolUse/hov-guard.js');
const grepCostGuard = require('../PreToolUse/grep-cost-guard.js');
const heavyJobAdmission = require('../PreToolUse/heavy-job-admission.js');
const whatsappGuard = require('../PreToolUse/whatsapp-guard.js');
const shapeRewrite = require('../PreToolUse/shape-rewrite.js');

/**
 * Memoized lazy loader factory. Static `require('...')` literals inside each
 * loader keep ScriptC's static module graph 100% intact while letting Node.js
 * fallback skip parsing modules that the invoked subcommand cannot trigger.
 */
function lazy(loader) {
  let cached = null;
  return () => {
    if (!cached) cached = loader();
    return cached;
  };
}

const getDiscordWriteGuard = lazy(() => require('../PreToolUse/discord-write-guard.js'));
const getResendWriteGuard = lazy(() => require('../PreToolUse/resend-write-guard.js'));
const getRunnerGuard = lazy(() => require('../PreToolUse/runner-guard.js'));
const getPgrepSelfMatchGuard = lazy(() => require('../PreToolUse/pgrep-self-match-guard.js'));
const getReadCeilingChunk = lazy(() => require('../PreToolUse/read-ceiling-chunk.js'));
const getStructuredOutputUnwrap = lazy(() => require('../PreToolUse/structured-output-unwrap.js'));
const getCanonicalWorktreeRouteGuard = lazy(() => require('../PreToolUse/canonical-worktree-route-guard.js'));
const getSettingsGuard = lazy(() => require('../PreToolUse/settings-guard.js'));
const getPeerLoopGuard = lazy(() => require('../PreToolUse/peer-loop-guard.js'));
const getLoopGuard = lazy(() => require('../PreToolUse/loop-guard.js'));
const getAutoFormat = lazy(() => require('../PostToolUse/auto-format.js'));
const getOutsideReadDeliver = lazy(() => require('../PostToolUse/outside-read-deliver.js'));
const getPapercutLog = lazy(() => require('../PostToolUseFailure/papercut-log.js'));
const getSkillMentionResolver = lazy(() => require('../UserPromptSubmit/skill-mention-resolver.js'));
const getGatewayModelsRefresh = lazy(() => require('../SessionStart/gateway-models-refresh.js'));
const getCompactPreserve = lazy(() => require('../PreCompact/compact-preserve.js'));
const getHeavyJobHeadroom = lazy(() => require('../lib/heavy-job-headroom.js'));
const getAgyGuard = lazy(() => require('../agy/agy-guard.js'));
const getAgyPapercutLog = lazy(() => require('../agy/agy-papercut-log.js'));
const getAgyAutoFormat = lazy(() => require('../agy/agy-auto-format.js'));

// Sound necessary conditions (identical to hooks/bin/node-hook's proven gates):
// every letter of kill/systemctl and pgrep/pkill/pidwait lies in U+0060..U+007F.
const RUNNER_RAW_HINT = /kill|systemctl|\\u00[67]/;
const PGREP_RAW_HINT = /pgrep|pkill|pidwait|\\u00[67]/;

/**
 * Canonical list of hooks/PreToolUse/*.js guards multiplexed by `bash-all`
 * (read by scripts/check-readme-counts.py and tests/hook-registrations.test.py).
 */
const BASH_ALL_SCRIPTS = [
  'PreToolUse/git-guard.js',
  'PreToolUse/hov-guard.js',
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
 * Run all 8 Bash-only PreToolUse guards in deterministic order and return
 * the highest-precedence verdict (short-circuiting on deny / hardStop).
 *
 * Clears `pretooluse-decision`'s process-level `denyContext` between guards so
 * cross-guard denial attribution cannot leak.
 */
function runBashAll(raw) {
  let parsedInput;
  try {
    parsedInput = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (!parsedInput || typeof parsedInput !== 'object') return raw;
  const command = parsedInput.tool_input && typeof parsedInput.tool_input.command === 'string'
    ? parsedInput.tool_input.command
    : null;

  let piecesReady = false;
  let piecesValue = null;
  let piecesErr = null;
  const getExecutedPieces = () => {
    if (!piecesReady) {
      piecesReady = true;
      try {
        piecesValue = executedPieces(command);
      } catch (err) {
        piecesErr = err;
      }
    }
    if (piecesErr !== null) throw piecesErr;
    return piecesValue;
  };
  const ctx = { input: parsedInput, command, getExecutedPieces };

  let best = { rank: 0, output: raw };
  const record = (out) => {
    const c = classifyOutput(out, raw);
    if (c.rank > best.rank) best = c;
  };
  const considerCtx = (fn) => {
    setDenyContext(null);
    let out = raw;
    try {
      out = fn(raw, ctx);
    } catch {
      out = raw;
    }
    record(out);
  };
  const consider = (fn) => {
    setDenyContext(null);
    let out = raw;
    try {
      out = fn(raw);
    } catch {
      out = raw;
    }
    record(out);
  };

  if (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' })) {
    considerCtx(gitGuard.run);
    if (best.rank >= 4) return best.output;
  }
  // Off unless HOV_GUARD_COMMANDS=on; it reads the switch only for a command that
  // could be one it refuses.
  considerCtx(hovGuard.run);
  if (best.rank >= 4) return best.output;

  considerCtx(grepCostGuard.run);
  if (best.rank >= 4) return best.output;

  considerCtx(heavyJobAdmission.run);
  if (best.rank >= 4) return best.output;

  considerCtx(whatsappGuard.run);
  if (best.rank >= 4) return best.output;

  if (RUNNER_RAW_HINT.test(raw)) {
    consider(getRunnerGuard().run);
    if (best.rank >= 4) return best.output;
  }

  if (PGREP_RAW_HINT.test(raw)) {
    consider(getPgrepSelfMatchGuard().run);
    if (best.rank >= 4) return best.output;
  }

  considerCtx(shapeRewrite.run);
  return best.output;
}

/**
 * Single declarative subcommand table. Order matches `lib/native/targets.json`
 * (`hooks/tests/native-engine.test.js` enforces exact bijection).
 *
 * Route shapes:
 *   - `{ run(raw), beat? }` — standard stdin -> `writeHookOutput` hook route.
 *   - `{ exec() }`          — custom CLI/protocol route (no writeHookOutput).
 */
const ROUTES = {
  'grep-cost-guard': {
    run: (raw) => grepCostGuard.run(raw),
    beat: 'grep-cost-guard',
  },
  'git-guard': {
    run: (raw) => (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' }) ? gitGuard.run(raw) : raw),
    beat: () => (isHookEnabled('pre:git-guard', { profiles: 'standard,strict' }) ? 'run-with-flags' : null),
  },
  'git-guard-raw': {
    run: (raw) => gitGuard.run(raw),
    beat: 'git-guard',
  },
  'heavy-job-admission': {
    run: (raw) => heavyJobAdmission.run(raw),
    beat: 'heavy-job-admission',
  },
  'whatsapp-guard': {
    run: (raw) => whatsappGuard.run(raw),
    beat: 'whatsapp-guard',
  },
  'discord-write-guard': {
    run: (raw) => getDiscordWriteGuard().run(raw),
    beat: 'discord-write-guard',
  },
  'resend-write-guard': {
    run: (raw) => getResendWriteGuard().run(raw),
    beat: 'resend-write-guard',
  },
  'shape-rewrite': {
    run: (raw) => shapeRewrite.run(raw),
    beat: 'shape-rewrite',
  },
  'runner-guard': {
    run: (raw) => getRunnerGuard().run(raw),
    beat: 'runner-guard',
  },
  'pgrep-self-match-guard': {
    run: (raw) => getPgrepSelfMatchGuard().run(raw),
    beat: 'pgrep-self-match-guard',
  },
  'read-ceiling-chunk': {
    run: (raw) => getReadCeilingChunk().run(raw),
  },
  'structured-output-unwrap': {
    run: (raw) => getStructuredOutputUnwrap().run(raw),
  },
  'canonical-worktree-route-guard': {
    run: (raw) => getCanonicalWorktreeRouteGuard().run(raw),
    beat: 'canonical-worktree-route-guard',
  },
  'settings-guard': {
    run: (raw) => getSettingsGuard().run(raw),
    beat: 'settings-guard',
  },
  'peer-loop-guard': {
    run: (raw) => getPeerLoopGuard().run(raw),
    beat: 'peer-loop-guard',
  },
  'loop-guard': {
    run: (raw) => getLoopGuard().run(raw),
    beat: 'loop-guard',
  },
  'auto-format': {
    run: (raw) => (isHookEnabled('post:edit:format', { profiles: 'standard,strict' }) ? getAutoFormat().run(raw) : raw),
  },
  'auto-format-raw': {
    run: (raw) => getAutoFormat().run(raw),
  },
  'outside-read-deliver': {
    run: (raw) => getOutsideReadDeliver().run(raw),
  },
  'papercut-log': {
    run: (raw) => getPapercutLog().run(raw),
  },
  'skill-mention-resolver': {
    run: (raw) => {
      try {
        return getSkillMentionResolver().run(raw);
      } catch {
        return '';
      }
    },
  },
  'gateway-models-refresh': {
    exec: () => {
      if (process.argv.slice(3).includes('--fetch')) {
        getGatewayModelsRefresh().runFetch();
      } else {
        const fetchArgs = process.argv[0] === 'scriptc'
          ? ['gateway-models-refresh-fetch']
          : [__filename, 'gateway-models-refresh-fetch'];
        getGatewayModelsRefresh().run('', { execPath: process.execPath, fetchArgs });
      }
    },
  },
  'gateway-models-refresh-fetch': {
    exec: () => getGatewayModelsRefresh().runFetch(),
  },
  'compact-preserve': {
    exec: () => {
      const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
      try {
        getCompactPreserve().main(raw);
      } catch {
        // PreCompact must never fail or block compaction.
      }
    },
  },
  'heavy-job-headroom': {
    exec: () => getHeavyJobHeadroom().main(process.argv.slice(3)),
  },
  'agy-guard': {
    exec: () => {
      const workerArgs = process.argv[0] === 'scriptc'
        ? ['agy-guard-worker']
        : [__filename, 'agy-guard-worker'];
      getAgyGuard().runParent(process.execPath, workerArgs);
    },
  },
  'agy-guard-worker': {
    exec: () => getAgyGuard().runWorker(),
  },
  'agy-papercut-log': {
    exec: () => {
      const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
      process.stdout.write(`${getAgyPapercutLog().run(raw)}\n`);
    },
  },
  'agy-auto-format': {
    exec: () => {
      const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
      process.stdout.write(`${getAgyAutoFormat().run(raw)}\n`);
    },
  },
  'bash-all': {
    run: (raw) => runBashAll(raw),
    beat: 'bash-all',
  },
};

const SUBCOMMANDS = Object.keys(ROUTES);

function getRoute(subcmd) {
  return Object.prototype.hasOwnProperty.call(ROUTES, subcmd) ? ROUTES[subcmd] : null;
}

function dispatch(subcmd, raw) {
  const route = getRoute(subcmd);
  if (!route || typeof route.run !== 'function') return null;
  return route.run(raw);
}

function emitBeatForRoute(route) {
  if (!route || !route.beat) return;
  const label = typeof route.beat === 'function' ? route.beat() : route.beat;
  if (label) beat(undefined, label);
}

if (require.main === module) {
  const subcmd = process.argv[2] || '';
  if (subcmd === '--version') {
    const runtime = process.argv[0] === 'scriptc' ? 'scriptc' : 'node';
    process.stdout.write(`hov-hooks 1 (${runtime})\n`);
  } else if (subcmd === '--list') {
    process.stdout.write(`${SUBCOMMANDS.join('\n')}\n`);
  } else {
    const route = getRoute(subcmd);
    if (!route) {
      process.stderr.write(`hov-hooks: unknown subcommand '${subcmd}'\n`);
      process.exitCode = 2;
    } else if (typeof route.exec === 'function') {
      route.exec();
    } else {
      const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
      emitBeatForRoute(route);
      writeHookOutput(route.run(raw), raw);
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
