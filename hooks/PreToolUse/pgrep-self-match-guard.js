#!/usr/bin/env node
'use strict';

// pgrep-self-match-guard (#995): refuse a local `pgrep -f`, `pkill -f` or `pidwait -f`
// whose pattern matches the command that runs it.
//
// Claude Code runs every Bash call as `/bin/bash -c '... eval '<the whole command>' ...'`,
// and that shell stays alive as the parent of each program the command starts. On Linux,
// procps' pgrep excludes only its own process from the match, so a `-f` pattern that
// matches the command's own text always finds that shell:
//   - `pgrep -f X` reports X as running when it is not;
//   - `until ! pgrep -f X; do sleep 5; done` never ends (one wm census found 13 such loops
//     live at once, aged up to 21 h; they end only when their session's process exits);
//   - `pidwait -f X` waits on its own shell;
//   - `pkill -f X` kills its own shell (the call exits 144 and the rest never runs).
// The test is the real one: the pattern is matched with GNU grep -E, the regex dialect
// pgrep uses, against a model of that shell's command line. Linux procps turns a newline
// in an argument into a space and other control characters into '?', and the model does
// the same.
//
// Scope, on purpose narrower than every self-match:
//   - local only. A pattern sent over ssh runs on the remote host, whose pgrep may exclude
//     ancestors (macOS) or not (Linux); this guard cannot tell, so ssh payloads pass.
//   - macOS passes: its pgrep never matches its own ancestors.
//   - a pattern the shell builds at run time ($VAR, $(...), ~) passes: its value is unknown.
//   - -A (--ignore-ancestors) and -v pass, as do filters that can exclude the shell
//     (-P, -t, -F, -r, -H, and -g or -s other than 0).
//   - only a command word in command position counts: after a wrapper (sudo, env, nice,
//     nohup, timeout, setsid, stdbuf, ionice, time, command, exec), inside `bash -c`,
//     `eval`, `watch` and $(...). Text written to a file through a heredoc does not run here.
// Override: ALLOW_PGREP_SELF_MATCH=1 as a leading assignment, or in the hook's environment.
// Fails open: any parse error, a missing grep, or a grep past its time limit passes.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { deny, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');
const { executedPieces } = require('../lib/heredoc-scan');
const { shellTokens, isSubstitution, shellCommandIndex } = require('../lib/shell-words');

// The launcher gate (hooks/bin/node-hook) skips node unless stdin holds one of these
// literals; hooks/tests/node-hook.test.js ties the two together.
const MENTION = /pgrep|pkill|pidwait/;

const TOOLS = new Set(['pgrep', 'pkill', 'pidwait']);
const SHELLS = new Set(['bash', 'sh', 'dash', 'zsh', 'ksh']);
const MAX_DEPTH = 8;
// One grep may take this long; all of them together, this long. The hook's own limit in
// settings.json is 5 s, and a pattern still unknown when the budget runs out passes.
const GREP_TIMEOUT_MS = 1500;
const TOTAL_BUDGET_MS = 3000;

// Shell words that lead a simple command without being its program.
const PREFIX_WORDS = new Set(['!', '{', '}', 'if', 'then', 'else', 'elif', 'while', 'until', 'do']);

// Programs that run their trailing arguments as a command: option letters that take a value,
// and long options that take one.
const WRAPPERS = {
  sudo: { short: 'CDghpRrTtUu', long: ['--chdir', '--chroot', '--close-from', '--command-timeout', '--group', '--host', '--other-user', '--prompt', '--role', '--type', '--user'] },
  doas: { short: 'Cu', long: [] },
  env: { short: 'CSu', long: ['--chdir', '--split-string', '--unset'], assignments: true },
  nice: { short: 'n', long: ['--adjustment'], numeric: true },
  nohup: { short: '', long: [] },
  timeout: { short: 'ks', long: ['--kill-after', '--signal'], positional: 1 },
  setsid: { short: '', long: [] },
  stdbuf: { short: 'eio', long: ['--error', '--input', '--output'] },
  ionice: { short: 'cnpPu', long: ['--class', '--classdata', '--pid', '--pgid', '--uid'] },
  time: { short: 'fo', long: ['--format', '--output'] },
  command: { short: '', long: [] },
  builtin: { short: '', long: [] },
  exec: { short: 'a', long: [] },
};

// procps-ng 4 options shared by pgrep, pkill and pidwait. `value`: takes an argument.
// `safe`: can exclude the calling shell, so the call passes. `pass0`: safe unless its value is 0
// (process group or session 0 means "mine").
const OPTIONS = {
  a: { long: '--list-full' },
  A: { long: '--ignore-ancestors', safe: true },
  c: { long: '--count' },
  d: { long: '--delimiter', value: true },
  e: { long: '--echo' },
  f: { long: '--full', full: true },
  F: { long: '--pidfile', value: true, safe: true },
  g: { long: '--pgroup', value: true, pass0: true },
  G: { long: '--group', value: true },
  h: { long: '--help', inert: true },
  H: { long: '--require-handler', safe: true },
  i: { long: '--ignore-case', icase: true },
  l: { long: '--list-name' },
  L: { long: '--logpidfile' },
  n: { long: '--newest' },
  o: { long: '--oldest' },
  O: { long: '--older', value: true },
  P: { long: '--parent', value: true, safe: true },
  q: { long: '--queue', value: true },
  r: { long: '--runstates', value: true, safe: true },
  s: { long: '--session', value: true, pass0: true },
  t: { long: '--terminal', value: true, safe: true },
  u: { long: '--euid', value: true },
  U: { long: '--uid', value: true },
  v: { long: '--inverse', safe: true },
  V: { long: '--version', inert: true },
  w: { long: '--lightweight' },
  x: { long: '--exact', exact: true },
};
const LONG_ONLY = {
  '--signal': { value: true },
  '--cgroup': { value: true },
  '--ns': { value: true },
  '--nslist': { value: true },
};
const LONG_OPTIONS = new Map([
  ...Object.values(OPTIONS).map((spec) => [spec.long, spec]),
  ...Object.entries(LONG_ONLY),
]);

const SIGNALS = new Set(['HUP', 'INT', 'QUIT', 'ILL', 'TRAP', 'ABRT', 'IOT', 'BUS', 'FPE', 'KILL', 'USR1',
  'SEGV', 'USR2', 'PIPE', 'ALRM', 'TERM', 'STKFLT', 'CHLD', 'CLD', 'CONT', 'STOP', 'TSTP', 'TTIN', 'TTOU',
  'URG', 'XCPU', 'XFSZ', 'VTALRM', 'PROF', 'WINCH', 'IO', 'POLL', 'PWR', 'SYS', 'RTMIN', 'RTMAX']);

function basename(word) {
  return path.posix.basename(word);
}

// getopt_long accepts any unambiguous prefix of a long option.
function longOption(name) {
  if (LONG_OPTIONS.has(name)) return LONG_OPTIONS.get(name);
  const hits = [...LONG_OPTIONS.keys()].filter((key) => key.startsWith(name));
  return hits.length === 1 ? LONG_OPTIONS.get(hits[0]) : null;
}

function isSignalWord(word) {
  const m = /^-(?:([0-9]+)|(?:SIG)?([A-Za-z][A-Za-z0-9+-]*))$/.exec(word);
  if (!m) return false;
  if (m[1]) return true;
  return SIGNALS.has(m[2].toUpperCase().replace(/[+-][0-9]*$/, ''));
}

// A word whose value the shell computes at run time.
function isDynamic(word) {
  if ((word.meta?.fragments?.length || 0) > 1) return true;
  if (/\$[A-Za-z_{0-9@*#?!$-]|\$\(|`/.test(word.value)) return true;
  return !word.meta?.quoted && word.value.startsWith('~');
}

/**
 * Parse one pgrep/pkill/pidwait argv. Returns { tool, pattern, icase, exact } when the call
 * matches by full command line with a static pattern and nothing that can exclude the
 * calling shell; null otherwise (including any argv the tool itself would reject).
 */
function parseInvocation(tool, argv) {
  let full = false;
  let icase = false;
  let exact = false;
  const operands = [];
  const apply = (spec, value) => {
    if (spec.inert || spec.safe) return false;
    if (spec.pass0 && value !== undefined && value.split(',').every((v) => v.trim() !== '0')) return false;
    if (spec.full) full = true;
    if (spec.icase) icase = true;
    if (spec.exact) exact = true;
    return true;
  };
  let signalSeen = false;
  for (let i = 1; i < argv.length; i += 1) {
    const word = argv[i];
    const v = word.value;
    if (v === '--') {
      operands.push(...argv.slice(i + 1));
      break;
    }
    if (!v.startsWith('-') || v === '-') {
      operands.push(word);
      continue;
    }
    if (tool === 'pkill' && !signalSeen && isSignalWord(v) && !/^-[A-Za-z]$/.test(v)) {
      signalSeen = true;
      continue;
    }
    if (v.startsWith('--')) {
      const eq = v.indexOf('=');
      const spec = longOption(eq >= 0 ? v.slice(0, eq) : v);
      if (!spec) return null;
      let value;
      if (spec.value) {
        if (eq >= 0) value = v.slice(eq + 1);
        else {
          i += 1;
          if (i >= argv.length) return null;
          value = argv[i].value;
        }
      }
      if (!apply(spec, value)) return null;
      continue;
    }
    for (let j = 1; j < v.length; j += 1) {
      const spec = OPTIONS[v[j]];
      if (!spec) return null;
      let value;
      if (spec.value) {
        if (j < v.length - 1) value = v.slice(j + 1);
        else {
          i += 1;
          if (i >= argv.length) return null;
          value = argv[i].value;
        }
        if (!apply(spec, value)) return null;
        break;
      }
      if (!apply(spec, value)) return null;
    }
  }
  if (!full || operands.length !== 1) return null;
  const [pattern] = operands;
  if (isDynamic(pattern) || pattern.value === '') return null;
  return { tool, pattern: pattern.value, icase, exact };
}

function skipWrapper(words, start, spec) {
  let i = start;
  while (i < words.length) {
    const v = words[i].value;
    if (v === '--') {
      i += 1;
      break;
    }
    if (spec.assignments && /^[A-Za-z_][A-Za-z0-9_]*=/.test(v)) {
      i += 1;
      continue;
    }
    if (!v.startsWith('-') || v === '-') break;
    i += 1;
    if (spec.numeric && /^-[0-9]+$/.test(v)) continue;
    if (v.startsWith('--')) {
      if (!v.includes('=') && spec.long.includes(v)) i += 1;
      continue;
    }
    for (let j = 1; j < v.length; j += 1) {
      if (!spec.short.includes(v[j])) continue;
      if (j === v.length - 1) i += 1;
      break;
    }
  }
  return Math.min(words.length, i + (spec.positional || 0));
}

// watch [options] command...: its own argv carries the command text, and it runs it with sh -c.
function skipWatchOptions(words, start) {
  let i = start;
  while (i < words.length) {
    const v = words[i].value;
    if (v === '--') return i + 1;
    if (!v.startsWith('-') || v === '-') return i;
    i += 1;
    if (/^-[a-zA-Z]*[nq]$/.test(v) || v === '--interval' || v === '--equexit') i += 1;
  }
  return i;
}

function scanSegment(words, depth, out) {
  let i = 0;
  while (i < words.length) {
    const word = words[i];
    if (!word.meta?.quoted && PREFIX_WORDS.has(word.value)) {
      i += 1;
      continue;
    }
    if (word.meta?.assignment) {
      i += 1;
      continue;
    }
    const spec = WRAPPERS[basename(word.value)];
    if (spec && !isDynamic(word)) {
      i = skipWrapper(words, i + 1, spec);
      continue;
    }
    break;
  }
  if (i >= words.length || isDynamic(words[i])) return;
  const argv = words.slice(i);
  const name = basename(argv[0].value);
  if (TOOLS.has(name)) {
    const hit = parseInvocation(name, argv);
    if (hit) out.push(hit);
    return;
  }
  if (depth >= MAX_DEPTH) return;
  const values = argv.map((w) => w.value);
  if (SHELLS.has(name)) {
    const k = shellCommandIndex(values, 1);
    if (k > 0) scanCommand(values[k], depth + 1, out);
    return;
  }
  if (name === 'eval') {
    if (!argv.slice(1).some(isDynamic)) scanCommand(values.slice(1).join(' '), depth + 1, out);
    return;
  }
  if (name === 'watch') {
    const k = skipWatchOptions(argv, 1);
    if (k < argv.length) scanCommand(values.slice(k).join(' '), depth + 1, out);
  }
  // ssh, docker exec and every other program: their argv is not run by this host's shell.
}

// One lexed text: split into simple commands, following each $(...) and `...` payload.
function scanText(text, depth, out) {
  const tokens = shellTokens(text, { preserveWords: true });
  let words = [];
  const flush = () => {
    if (words.length) scanSegment(words, depth, out);
    words = [];
  };
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    if (isSubstitution(token)) {
      // Already scanned for bodies with the text around it: lex it, do not rescan it.
      if (depth < MAX_DEPTH) scanText(token.payload, depth + 1, out);
      continue;
    }
    if (tokens.ops[i]) {
      if (/^[<>]|^&>/.test(token)) {
        // A redirection: drop its fd number (2>...) and its target word.
        const last = words[words.length - 1];
        if (last && /^[0-9]+$/.test(last.value) && !last.meta?.quoted) words.pop();
        if (i + 1 < tokens.length && !tokens.ops[i + 1] && !isSubstitution(tokens[i + 1])) i += 1;
        continue;
      }
      flush();
      continue;
    }
    words.push({ value: token, meta: tokens.meta[i] });
  }
  flush();
}

// A fresh shell text (the whole command, a `bash -c` string, an eval): take here-document
// bodies and comments out first, as every other Bash guard does.
function scanCommand(text, depth, out) {
  let pieces;
  try {
    pieces = executedPieces(text);
  } catch {
    pieces = [{ text }];
  }
  for (const piece of pieces) scanText(piece.text, depth, out);
}

function findInvocations(command) {
  const out = [];
  scanCommand(command, 0, out);
  const seen = new Set();
  return out.filter((hit) => {
    const key = `${hit.tool}\0${hit.pattern}\0${hit.icase}\0${hit.exact}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

/** The command line pgrep -f sees for the shell Claude Code starts for `command`. */
function selfText(command) {
  const snapshot = `${os.homedir()}/.claude/shell-snapshots/snapshot-bash-0-x.sh`;
  const quoted = command.replace(/'/g, `'"'"'`);
  const argv = `/bin/bash -c source ${snapshot} 2>/dev/null || true && eval '${quoted}' && pwd -P >| /tmp/claude-0000-cwd`;
  // eslint-disable-next-line no-control-regex
  return argv.replace(/\n/g, ' ').replace(/[\x00-\x1f\x7f]/g, '?');
}

let grepPath;
function grepBinary() {
  if (grepPath === undefined) {
    grepPath = ['/usr/bin/grep', '/bin/grep'].find((p) => {
      try {
        fs.accessSync(p, fs.constants.X_OK);
        return true;
      } catch {
        return false;
      }
    }) || null;
  }
  return grepPath;
}

/** true: matches; false: no match; null: unknown (no grep, bad regex, time limit). */
function patternMatches(pattern, text, { icase = false, exact = false, until = Infinity } = {}) {
  const grep = grepBinary();
  const timeout = Math.min(GREP_TIMEOUT_MS, until - Date.now());
  if (!grep || timeout < 50) return null;
  const args = ['-qzE'];
  if (icase) args.push('-i');
  if (exact) args.push('-x');
  args.push('-e', pattern);
  const res = spawnSync(grep, args, {
    input: text,
    timeout,
    killSignal: 'SIGKILL',
    stdio: ['pipe', 'ignore', 'ignore'],
  });
  if (res.status === 0) return true;
  if (res.status === 1) return false;
  return null;
}

/** The invocations in `command` whose pattern matches the shell that runs them. */
function selfMatches(command, { platform = process.platform, until = Date.now() + TOTAL_BUDGET_MS } = {}) {
  if (platform === 'darwin') return [];
  const text = selfText(command);
  // Back-references and intervals are what make grep slow: test the other patterns first.
  const slow = (hit) => (/\\[1-9]|\{/.test(hit.pattern) ? 1 : 0);
  const hits = findInvocations(command).sort((a, b) => slow(a) - slow(b));
  return hits.filter((hit) => patternMatches(hit.pattern, text, { ...hit, until }) === true);
}

// Bracket the first character of every top-level alternative: `[l]ts.py lean|[s]core`.
function bracketed(pattern) {
  const alts = [];
  let depth = 0;
  let inClass = false;
  let cur = '';
  for (let i = 0; i < pattern.length; i += 1) {
    const ch = pattern[i];
    if (ch === '\\') {
      cur += ch + (pattern[i + 1] || '');
      i += 1;
      continue;
    }
    if (inClass) {
      if (ch === ']') inClass = false;
      cur += ch;
      continue;
    }
    if (ch === '[') inClass = true;
    else if (ch === '(') depth += 1;
    else if (ch === ')') depth -= 1;
    else if (ch === '|' && depth === 0) {
      alts.push(cur);
      cur = '';
      continue;
    }
    cur += ch;
  }
  alts.push(cur);
  const out = [];
  for (const alt of alts) {
    const m = /^(\^?)([A-Za-z0-9_/])/.exec(alt);
    if (!m) return null;
    out.push(`${m[1]}[${m[2]}]${alt.slice(m[0].length)}`);
  }
  return out.join('|');
}

// A bracketed form is offered only when the pattern's text appears once in the command
// and the rewritten command no longer matches its own shell.
function verifiedBracket(command, hit, until) {
  const fixed = bracketed(hit.pattern);
  if (!fixed || command.split(hit.pattern).length !== 2) return null;
  const rewritten = command.replace(hit.pattern, () => fixed);
  return patternMatches(fixed, selfText(rewritten), { ...hit, until }) === false ? fixed : null;
}

function supportsIgnoreAncestors(tool) {
  try {
    const res = spawnSync(tool, ['--help'], { encoding: 'utf8', timeout: GREP_TIMEOUT_MS, stdio: ['ignore', 'pipe', 'pipe'] });
    return `${res.stdout || ''}${res.stderr || ''}`.includes('--ignore-ancestors');
  } catch {
    return false;
  }
}

function shellQuote(value) {
  return `'${value.replace(/'/g, `'"'"'`)}'`;
}

function refusal(command, hits, until) {
  const lead = hits[0];
  const calls = hits.slice(0, 3).map((h) => `\`${h.tool} -f ${shellQuote(h.pattern)}\``).join(', ');
  const lines = [
    `Blocked: ${calls} ${hits.length > 1 ? 'match' : 'matches'} the command that runs ${hits.length > 1 ? 'them' : 'it'}, so the answer is always wrong.`,
    "Claude Code runs each Bash call as `/bin/bash -c '<your whole command>'`, and that shell stays alive while the command runs. "
      + 'With -f, the pattern is matched against every process\'s full command line, that shell\'s included: pgrep always finds a match '
      + '(an `until ! pgrep -f` loop never ends), pidwait waits on its own shell, and pkill kills its own shell (exit 144).',
    'Fixes, most reliable first:',
  ];
  if (supportsIgnoreAncestors(lead.tool)) lines.push(`- add -A (--ignore-ancestors): \`${lead.tool} -A -f ${shellQuote(lead.pattern)}\` skips the shell running the check.`);
  lines.push('- wait on the PID you started: `while kill -0 <pid> 2>/dev/null; do sleep 5; done`, or on the background task\'s own completion notice.');
  lines.push('- match the program name exactly instead of the command line: `pgrep -x <name>` (at most 15 characters).');
  const fixed = verifiedBracket(command, lead, until);
  if (fixed) lines.push(`- write the pattern so its own text cannot match: ${shellQuote(fixed)} (every branch of an alternation needs its bracket).`);
  lines.push('To run it as written anyway, start the command with ALLOW_PGREP_SELF_MATCH=1.');
  return lines.join('\n');
}

function run(rawInput) {
  try {
    const input = JSON.parse(rawInput);
    if (input.tool_name !== 'Bash') return rawInput;
    const command = input.tool_input?.command;
    if (typeof command !== 'string') return rawInput;

    setDenyContext({
      guard: 'pgrep-self-match-guard',
      cwd: input.cwd,
      sessionId: input.session_id,
      agentId: input.agent_id,
      tool: input.tool_name,
      command,
    });

    if (!MENTION.test(command)) return rawInput;
    if (process.env.ALLOW_PGREP_SELF_MATCH === '1' || /\bALLOW_PGREP_SELF_MATCH=1\b/.test(command)) return rawInput;

    const until = Date.now() + TOTAL_BUDGET_MS;
    const hits = selfMatches(command, { until });
    if (!hits.length) return rawInput;
    return deny(refusal(command, hits, until));
  } catch {
    // fail open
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

module.exports = { run, selfMatches, findInvocations, selfText, patternMatches, bracketed, MENTION };
