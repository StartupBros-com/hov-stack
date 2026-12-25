#!/usr/bin/env node
/**
 * PreToolUse Hook: CI-Agent Runner Safety Guard
 *
 * Blocks:
 *   1. systemctl restart/stop/kill/start aimed at a CI runner/agent unit
 *      (GitHub Actions' actions.runner.*, Buildkite's buildkite-agent*,
 *      GitLab Runner's gitlab-runner*), locally or through ssh, unless
 *      explicitly escaped with ALLOW_RUNNER_CTL=1.
 *   2. kill commands aimed at a negative PID (a process group), unless
 *      explicitly escaped with ALLOW_PROCESS_GROUP_KILL=1.
 *
 * Why (a 2026-07-19/20 CI runner incident): the fleet runs
 * KillMode=control-group, so a restart SIGKILLs every process in the unit's
 * cgroup, including any healthy in-flight job, and blind restarts during an
 * incident destroy the forensic state (process tree, cgroup membership)
 * needed to diagnose the hang that prompted the restart in the first place.
 * The incident response killed a freshly started legitimate job this way.
 *
 * Read-only unit inspection (status, show, list-units, journalctl) and
 * non-fatal tuning (daemon-reload, set-property) pass through untouched.
 *
 * Detection runs on the RAW command, not a quote-scrubbed split: runner
 * control almost always arrives quoted inside `ssh host '...'`, so scrubbing
 * quotes would blind the guard to exactly the case it exists for. Like
 * git-guard, this is an accident-prevention guardrail, not a laundering
 * boundary (HARNESS.md "guardrail, not a jail").
 *
 * Follows the run-with-flags.js pattern: exports run(rawInput) for direct
 * require() without spawning a child process.
 */

'use strict';

const { deny, allow, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');

// CI runner/agent systemd unit names this guard recognizes. Deliberately an
// explicit, curated list rather than a generic `*-runner`/`*-agent` suffix
// rule: a suffix rule would also catch unrelated long-running daemons that
// happen to share the naming convention (datadog-agent, newrelic-infra,
// a project's own `test-runner.service`, ...), turning this into exactly the
// blanket systemctl block the guard's own rationale warns against. Add a new
// CI runner/agent product here only after confirming its unit name against
// the vendor's own install docs (verified 2026-08 issue #392: GitHub Actions
// ships `actions.runner.<org>.<host>.service`; Buildkite ships
// `buildkite-agent.service` / `buildkite-agent@N.service`; GitLab Runner
// ships `gitlab-runner.service`).
// Boundaries matter as much as the list. GitHub templates its unit name
// (`actions.runner.<org>.<host>.service`) so that arm keeps the open `\S*`
// it has always had — unchanged, byte for byte. Buildkite and GitLab ship
// FIXED unit names, so their arms are bounded on both sides instead: without
// that, `buildkite-agent\S*` also swallows `buildkite-agent-metrics.service`
// (Buildkite's own separately-shipped exporter, github.com/buildkite/agent-metrics,
// plausibly running on the same box) and `gitlab-runner-exporter.service`,
// and the missing left boundary matches `notgitlab-runner` too. Blocking a
// metrics exporter is a false positive that teaches the operator to reach for
// ALLOW_RUNNER_CTL=1 by reflex, which is how a guard stops being a guard.
const CI_AGENT_UNIT = String.raw`(?:actions\.runner\S*|(?<![\w.-])(?:buildkite-agent|gitlab-runner)(?:@\d+)?(?:\.service)?(?![\w.-]))`;

// systemctl, optional flags, a disruptive verb, then a CI-agent unit
// somewhere in the same shell statement (no crossing of ; & | or newline).
// Covers: `sudo systemctl restart actions.runner...`,
// `systemctl kill -s SIGKILL actions.runner...`, and ssh-quoted forms.
const CI_UNITS = new RegExp(CI_AGENT_UNIT, 'g');
const SYSTEMCTL_FLAG = /^-[\w-]+(?:=|$)/;
const RUNNER_VERB = /^(?:restart|try-restart|reload-or-restart|try-reload-or-restart|condrestart|stop|kill|start)$/;
const STATEMENT_END = /[;&|\n]/g;

/**
 * [verb, unit] of the first such command, or []. One pass over the words: every
 * `systemctl` still open at a word reaches the same verb, so one boolean stands
 * for all of them, and the unit and statement-end positions only move forward.
 * @param {string} command
 * @returns {string[]}
 */
function runnerCtl(command) {
  if (!command.includes('systemctl')) return [];
  const units = [...command.matchAll(CI_UNITS)];
  if (units.length === 0) return [];
  let open = false;
  let verb = '';
  let next = 0;
  let end = -1;
  for (const word of command.matchAll(/\S+/g)) {
    const token = word[0];
    if (verb) {
      while (next < units.length && units[next].index < word.index) next++;
      if (next === units.length) break;
      if (end < word.index) {
        STATEMENT_END.lastIndex = word.index;
        const stop = STATEMENT_END.exec(command);
        end = stop ? stop.index : command.length;
      }
      if (units[next].index < end) return [verb, units[next][0]];
    }
    verb = open && RUNNER_VERB.test(token) ? token : '';
    open = /\bsystemctl$/.test(token) || (open && SYSTEMCTL_FLAG.test(token));
  }
  return [];
}

// A negative PID means "send to every process in this process group", not
// "kill this PID". On 2026-07-20, `kill -9 -1226368` simultaneously killed
// Docker, containerd, SSH, the runner, and many core daemons. Any run of
// flags may precede the target: single-token forms (-9, -HUP, --signal=X)
// and the two-token forms -s SIG / -n NUM / -q VAL / --signal SIG, plus an
// optional `--` separator. The 2026-07-21 review proved the earlier
// one-flag-only pattern missed `kill -s KILL -PID` and `kill -9 -- -PID`.
// kill parses its FIRST dash token as the signal spec, so a real negative-PID
// operand always follows at least one flag or a `--` separator; requiring that
// prefix is what keeps `kill -9 1226368` (positive PID) out of the match.
// A `kill` and what can lead from it to its target: flags, each with at most one value.
const KILL_RUN = /\bkill((?:\s+-\S*(?:\s+[^\s-]\S*)?)*)/y;
const LETTER_FLAG = /^-(?:[A-Za-z][\w+-]*$|-(?:signal|queue)=.)/;

/**
 * The negative PID of the first `kill` that has one behind a flag or `--`, or ''.
 * Each run of flags is read once, whichever words in it are a `kill` too.
 * @param {string} command
 * @returns {string}
 */
function groupKillTarget(command) {
  let at = command.indexOf('kill');
  while (at !== -1) {
    KILL_RUN.lastIndex = at;
    const run = KILL_RUN.exec(command);
    // A target stands behind another word of the run: `kill -9 1234` has none.
    const target = run && /\S\s+-\d/.test(run[1]) ? runTarget(run[1].match(/\S+/g) || []) : '';
    if (target) return target;
    at = command.indexOf('kill', at + (run ? run[0].length : 4));
  }
  return '';
}

/**
 * The target of the first `kill` that has one: the word before `words`, or one of
 * them. `best` at a word is the target of the preferred parse with a flag starting
 * there. It depends only on the two words after it, so one pass from the end finds it.
 * @param {string[]} words
 * @returns {string}
 */
function runTarget(words) {
  let found = '';
  // best, and the bare target, of the next word (1) and the one after it (2)
  let best1 = '';
  let best2 = '';
  let target1 = '';
  let target2 = '';
  for (let i = words.length - 1; i >= 0; i--) {
    const word = words[i];
    let best = '';
    let target = '';
    if (best1 && word.endsWith('kill') && /\bkill$/.test(word)) found = best1;
    if (word.charAt(0) === '-') {
      const next = word.charAt(1);
      if (next >= '0' && next <= '9') {
        const digits = /^-\d+\b/.exec(word);
        if (digits) target = digits[0];
        if (target.length === word.length) best = best1 || target1;
      } else if (word === '-s' || word === '-n' || word === '-q') {
        // The next word is its value, or it stands alone.
        best = best2 || best1 || target2 || target1;
      } else if (word === '--signal' || word === '--queue') {
        best = best2 || target2;
      } else if (word === '--') {
        best = target1;
      } else if (LETTER_FLAG.test(word)) {
        best = best1 || target1;
      }
    }
    best2 = best1;
    best1 = best;
    target2 = target1;
    target1 = target;
  }
  return best1 || found;
}

/**
 * @param {string} rawInput - JSON string from Claude Code stdin
 * @returns {string} JSON response or pass-through
 */
function run(rawInput) {
  try {
    const input = JSON.parse(rawInput);
    if (input.tool_name !== 'Bash' && input.tool_name !== 'Monitor') return rawInput;
    const command = input.tool_input?.command;
    if (typeof command !== 'string') return rawInput;

    // Attribute any deny below to a papercut record. A PreToolUse denial reaches
    // no post-hook, so a guard that wants to be counted must say so here.
    setDenyContext({
      guard: 'runner-guard',
      cwd: input.cwd,
      sessionId: input.session_id,
      agentId: input.agent_id,
      tool: input.tool_name,
      command,
    });

    // Backslash-newline continuation is one logical statement, not a boundary;
    // unfold it so a wrapped ssh command cannot split verb from target.
    const folded = command.includes('\\') ? command.replace(/\\\r?\n/g, ' ') : command;

    const target = groupKillTarget(folded);
    if (target) {
      const escapedGroupKill =
        process.env.ALLOW_PROCESS_GROUP_KILL === '1' ||
        (command.includes('ALLOW_PROCESS_GROUP_KILL=1') && /\bALLOW_PROCESS_GROUP_KILL=1\b/.test(command));
      if (escapedGroupKill) {
        return allow(
          'ALLOW_PROCESS_GROUP_KILL=1 set, proceeding with process-group target ' +
            target + '.'
        );
      }
      return deny(
        'Blocked: kill target ' + target + ' is a negative PID, which signals ' +
          'every process in that process group rather than one process. In the ' +
          '2026-07-20 CI runner incident this form killed Docker, containerd, SSH, ' +
          'the runner, and many core daemons simultaneously. Inspect the target ' +
          'with `ps -o pid,ppid,pgid,sid,cmd -g ' + target.slice(1) + '` and ' +
          'kill verified positive PIDs or the owning systemd unit instead. If this ' +
          'process-group kill is genuinely intended, re-run prefixed with ' +
          'ALLOW_PROCESS_GROUP_KILL=1.'
      );
    }

    const hit = runnerCtl(folded);
    if (hit.length === 0) return rawInput;
    const [verb, unit] = hit;

    const escaped =
      process.env.ALLOW_RUNNER_CTL === '1' ||
      /\bALLOW_RUNNER_CTL=1\b/.test(command);
    if (escaped) {
      return allow(
        'ALLOW_RUNNER_CTL=1 set, proceeding with systemctl ' +
          verb + ' on ' + unit + '.'
      );
    }

    return deny(
      'Blocked: systemctl ' + verb + ' on runner unit ' + unit + '. ' +
        'The fleet runs KillMode=control-group, so this SIGKILLs every process ' +
        'in the unit cgroup, including any healthy in-flight job, and it destroys ' +
        'the forensic state needed to diagnose whatever prompted the ' + verb + '. ' +
        'First: (1) confirm the runner is idle (gh api orgs/<org>/actions/runners, ' +
        'check busy), (2) capture state on the host: ps -ef --forest and ' +
        'systemd-cgls, (3) prefer bounding the problem live via systemctl ' +
        'set-property (CPUQuota/MemoryMax) over killing it. If the ' + verb +
        ' is genuinely intended, re-run prefixed with ALLOW_RUNNER_CTL=1.'
    );
  } catch {
    // Invalid JSON: pass through
  }
  return rawInput;
}

// Standalone entry point
if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    if (data.length < 1024 * 1024) data += chunk;
  });
  process.stdin.on('end', () => {
    writeHookOutput(run(data), data);
    process.exit(0);
  });
}

module.exports = { run };
