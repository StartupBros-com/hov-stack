#!/usr/bin/env node
/**
 * hov-guard command layer (PreToolUse, Bash). Off unless HOV_GUARD_COMMANDS=on.
 *
 * Refuses a command that would destroy work nobody can get back, before it runs:
 * a recursive removal of a kept folder that is written out in the command, a removal
 * spelled so that hov-guard's `rm` stand-in will not see it run (sudo, a full path
 * to rm, find's own delete), writing over a disk, and the calls that delete a
 * server, a volume, a repository or a WSL distribution. It also checks specific
 * truncating redirects and literal SQL passed to a database client.
 *
 * The judgment is not made here. This file decides whether the command could be one
 * of those from its text, and only then asks the `decide` program that
 * scripts/install-hov-guard-rm.sh builds from tools/hov-guard/redirects, which reads
 * the command with a shell parser and applies the same policy the stand-in applies
 * when a removal runs. What it covers and what it leaves out:
 * tools/hov-guard/README.md.
 *
 * The switch is read from this process's environment and, when it is not set there,
 * from the `env` file in the hov-stack overlay: a hook is not a tool shell, so the
 * overlay's exports never reach it on their own.
 */

'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { deny, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');

const SWITCH = 'HOV_GUARD_COMMANDS';
const DECIDE_TIMEOUT_MS = 5000;

// Spellings only this layer covers: the stand-in never sees what they remove. Kept in
// step with `uncovered` in tools/hov-guard/redirects/decide.go.
const UNCOVERED = /\b(sudo|doas|busybox|toybox|find|terraform|tofu|hcloud|mkfs|mke2fs|mkswap|wipefs|blkdiscard|wsl|dd|gh|psql|mysql|mariadb|sqlite3)\b|>|command\s+-\w*p|env\s+-|exec\s+-|\/rm\b|PATH=|HOV_GUARD_RM=/;

/**
 * Each line is a necessary condition for one family of refusals: a command that
 * meets none of them cannot be refused, so the checker is never started for it.
 * Written out one test at a time: the native build cannot compile a table that
 * mixes patterns with "no second pattern".
 */
function shapes(command, cwd) {
  // Ignore only complete descriptor copies and null sinks, never a second
  // redirect or a filename that just starts with the same characters.
  return (command.includes('>')
      && (/<|\b(cat|sort|uniq|wc|head|tail|grep|sed|awk|jq)\b|\.(git|ssh|env|netrc|pgpass)|authorized_keys/.test(command)
        || (typeof cwd === 'string' && /(?:^|\/)\.(git|ssh)(?:\/|$)/.test(cwd)))
      && command.replace(/>(?:&[012]|[ \t]*\/dev\/null)(?:$|[ \t\n;|&])/g, '').includes('>'))
    || /\b(psql|mysql|mariadb|sqlite3)\b/.test(command)
    || (/\brm\b/.test(command) && /-[a-zA-Z]*[rR]/.test(command))
    || (/\bfind\b/.test(command) && /-delete\b/.test(command))
    || (/\bdd\b/.test(command) && /\bof=/.test(command))
    || /\b(mkfs|mke2fs|mkswap|wipefs|blkdiscard)\b/.test(command)
    || (/\bwsl(\.exe)?\b/.test(command) && /--unregister\b/.test(command))
    || (/\b(terraform|tofu)\b/.test(command) && /destroy/.test(command))
    || (/\bhcloud\b/.test(command) && /\b(delete|rebuild|disable-protection)\b/.test(command))
    || (/\bgh\b/.test(command) && repoThenDelete(command));
}

/**
 * The word `repo` and, somewhere after it, the word `delete`. Looked for in two
 * steps: one pattern for both walks the rest of the command again for every `repo`
 * in it, which took seconds on a long command, switched on or not.
 */
function repoThenDelete(command) {
  const repo = /\brepo\b/.exec(command);
  return repo !== null && /\bdelete\b/.test(command.slice(repo.index + repo[0].length));
}

// Adjacent quoted and unquoted pieces make one shell word. This is only a
// reachability check: the parser always receives the original command.
function joined(command) {
  return command.replace(/\\\n|[\\'"]/g, '');
}

function shaped(command, cwd) {
  return shapes(command, cwd) || (/[\\'"]/.test(command) && shapes(joined(command), cwd));
}

function uncovered(command) {
  return UNCOVERED.test(command) || UNCOVERED.test(joined(command));
}

function homeOf(env) {
  return env.HOME || os.homedir();
}

function overlayDir(env) {
  return env.HOV_STACK_OVERLAY || path.join(env.XDG_CONFIG_HOME || path.join(homeOf(env), '.config'), 'hov-stack');
}

/**
 * The value the overlay's env file gives the switch: its last assignment wins. The
 * file is shell that a tool shell sources, so a quoted value and a trailing comment
 * are read the way the shell reads them.
 */
function overlaySwitch(env) {
  let text;
  try {
    text = fs.readFileSync(path.join(overlayDir(env), 'env'), 'utf8');
  } catch {
    return '';
  }
  let value = '';
  const lines = text.split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    const m = /^\s*(?:export\s+)?HOV_GUARD_COMMANDS=(.*)$/.exec(lines[i]);
    if (!m) continue;
    const rest = m[1].trim();
    const quote = rest.charAt(0);
    if (quote === '"' || quote === "'") {
      const end = rest.indexOf(quote, 1);
      value = end > 0 ? rest.slice(1, end) : '';
    } else {
      value = rest.split(/[\s#;]/)[0];
    }
  }
  return value;
}

function switchedOn(env = process.env) {
  const own = env[SWITCH];
  return (typeof own === 'string' && own !== '' ? own : overlaySwitch(env)) === 'on';
}

function decideProgram(env = process.env) {
  return env.HOV_GUARD_DECIDE || path.join(homeOf(env), '.local', 'lib', 'hov-guard', 'decide');
}

/**
 * Ask the checker about one command. Returns its answer, or `{ failed: <why> }` when
 * it could not be asked or did not answer.
 */
function ask(command, cwd, env = process.env) {
  const program = decideProgram(env);
  const res = spawnSync(program, ['--decide'], {
    input: `${JSON.stringify({ command, cwd: typeof cwd === 'string' ? cwd : '', noStandIn: !standInReady(env) })}\n`,
    encoding: 'utf8',
    timeout: DECIDE_TIMEOUT_MS,
    killSignal: 'SIGKILL',
    maxBuffer: 4 * 1024 * 1024,
    stdio: ['pipe', 'pipe', 'ignore'],
  });
  if (res.error) {
    const missing = res.error.code === 'ENOENT';
    return { failed: missing ? `its checker is not installed at ${program}` : `its checker did not answer (${res.error.code || res.error.message})` };
  }
  if (res.status !== 0) return { failed: `its checker stopped with status ${res.status === null ? res.signal : res.status}` };
  try {
    const answer = JSON.parse(res.stdout);
    if (answer && (answer.decision === 'allow' || answer.decision === 'deny')) return answer;
  } catch {
    // fall through
  }
  return { failed: 'its checker gave an answer that could not be read' };
}

// The switches are independent. On checker failure, only rely on a stand-in
// visible first on PATH here; the hook cannot assume a future shell will add it.
function standInReady(env) {
  if (env.HOV_GUARD_RM !== 'on') return false;
  const dir = env.HOV_GUARD_RM_DIR || path.join(homeOf(env), '.local', 'lib', 'hov-guard', 'bin');
  if (!path.isAbsolute(dir) || (env.PATH || '').split(':')[0] !== dir) return false;
  try {
    const file = path.join(dir, 'rm');
    fs.accessSync(file, fs.constants.X_OK);
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function unanswered(command, why) {
  const repair = 'Repair it with `scripts/install-hov-guard-rm.sh` from the hov-stack checkout, or tell the person you work for.';
  if (!uncovered(command) && standInReady(process.env)) {
    process.stderr.write(`[hov-guard] the command was not checked before it ran: ${why}. ${repair}\n`);
    return null;
  }
  return [
    `hov-guard could not check this command before it ran, because ${why}. Nothing was run.`,
    'hov-guard cannot confirm another check will cover this command, so it is refused rather than let through unchecked.',
    repair,
  ].join('\n');
}

function run(rawInput, ctx) {
  try {
    const input = ctx ? ctx.input : JSON.parse(rawInput);
    if (!input || input.tool_name !== 'Bash') return rawInput;
    const command = input.tool_input && input.tool_input.command;
    if (typeof command !== 'string' || !shaped(command, input.cwd) || !switchedOn()) return rawInput;

    setDenyContext({
      guard: 'hov-guard',
      cwd: input.cwd,
      sessionId: input.session_id,
      agentId: input.agent_id,
      tool: input.tool_name,
      // The logger retains a command excerpt. SQL and redirected values can be private.
    });

    const answer = ask(command, input.cwd);
    if (answer.failed) {
      const refusal = unanswered(command, answer.failed);
      return refusal === null ? rawInput : deny(refusal);
    }
    if (answer.decision !== 'deny') return rawInput;
    return deny(typeof answer.message === 'string' && answer.message !== ''
      ? answer.message
      : 'hov-guard refused this command before it ran.');
  } catch (err) {
    process.stderr.write(`[hov-guard] the command was not checked before it ran: ${(err && err.message) || err}\n`);
  }
  return rawInput;
}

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

module.exports = { run, shaped, switchedOn, decideProgram, UNCOVERED };
