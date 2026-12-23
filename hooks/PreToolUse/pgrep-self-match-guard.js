#!/usr/bin/env node
'use strict';

// pgrep-self-match-guard (#995): refuse a local `pgrep -f`, `pkill -f` or `pidwait -f`
// whose pattern matches the command that runs it, unless the tool shell has
// activated the stand-ins and this occurrence is known to reach one.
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
  xargs: { short: 'aEdnILPs', long: ['--arg-file', '--eof', '--delimiter', '--max-args', '--replace', '--max-lines', '--max-procs', '--max-chars'] },
};

const LOOKUP_ENV = /^(?:PATH|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|POSIXLY_CORRECT|BASH_CMDS|CLAUDE_PID|CLAUDE_CODE_SESSION_ID|CLAUDE_CONFIG_DIR|HOME|XDG_RUNTIME_DIR|HOV_PROCPS_\w+|LD_\w+)$/;
const MUTATORS = new Set(['hash', 'alias', 'unalias', 'function', 'enable', 'source', '.', 'eval', 'trap', 'readonly', 'unset', 'declare', 'typeset', 'local', 'set', 'shopt', 'let', 'getopts', 'mapfile', 'readarray']);

function inheritsLookup(word, args) {
  if (word.includes('/') || args.some(isDynamic)) return false;
  const values = args.map((arg) => arg.value);
  switch (word) {
    case 'env':
      return values.every((v) => v === '--' || (/^[A-Za-z_]\w*=/.test(v) && !LOOKUP_ENV.test(v.split('=')[0])));
    case 'timeout':
      if (!/^(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[smhd]?$/.test(values.at(-1))) return false;
      for (let i = 0; i < values.length - 1; i += 1) {
        const option = values[i];
        if (['--', '--foreground', '--preserve-status', '--verbose', '-v'].includes(option)) continue;
        if (/^(?:-[ks].+|--(?:kill-after|signal)=.+)$/.test(option)) continue;
        if (['-k', '-s', '--kill-after', '--signal'].includes(option) && i + 1 < values.length - 1) {
          i += 1;
          continue;
        }
        return false;
      }
      return true;
    case 'nice':
      return /^(?:|-\d+|-n -?\d+|--adjustment=-?\d+)$/.test(values.join(' '));
    case 'command':
    case 'nohup':
    case 'setsid':
    case 'time':
      return values.every((v) => v === '--');
    case 'xargs':
      // The fixed argv reaches execvp, but input can append options or words.
      // Leave literal patterns under the legacy guard. An operand supplied
      // entirely at runtime is already outside the static match check.
      return false;
    default:
      return false;
  }
}

// Only the shared runtime allowlist is eligible for an activated waiver. The
// original parser below still recognizes the guard's existing escape surfaces.
function supportedArgv(tool, argv, table) {
  const names = { ...table.common, ...table.selectors, ...table[tool] };
  const shorts = new Map(Object.entries(names).filter(([, s]) => s).map(([n, s]) => [s, n]));
  const takesValue = new Set([...Object.keys(table.selectors), 'delimiter', 'signal']);
  const flags = new Set();
  const signal = (v) => /^(?:[0-9]|[1-5][0-9]|6[0-4])$/.test(v) ||
    (SIGNALS.has(v.replace(/^SIG/i, '').toUpperCase()) && !/^(?:SIG)?RT/i.test(v));
  const operands = [];
  const literal = (word) => !isDynamic(word) && (word.meta?.quoted || !/[?*\[\]{}]/.test(word.value));
  for (let i = 1; i < argv.length; i += 1) {
    const word = argv[i];
    const v = word.value;
    if (v === '--') {
      operands.push(...argv.slice(i + 1));
      break;
    }
    if (!literal(word)) return false;
    if (tool === 'pkill' && i === 1 && /^-(?:[0-9]+|[A-Za-z][A-Za-z0-9]+)$/.test(v) && signal(v.slice(1))) continue;
    if (!v.startsWith('-') || v === '-') {
      operands.push(word);
      continue;
    }
    const items = [];
    if (v.startsWith('--')) {
      const eq = v.indexOf('=');
      const name = v.slice(2, eq < 0 ? undefined : eq);
      if (!Object.hasOwn(names, name) && !(tool === 'pkill' && name === 'signal')) return false;
      if (eq >= 0 && !takesValue.has(name)) return false;
      items.push([name, eq < 0 ? null : v.slice(eq + 1)]);
    } else {
      for (let j = 1; j < v.length; j += 1) {
        const name = shorts.get(v[j]);
        if (!name) return false;
        items.push([name, takesValue.has(name) && j + 1 < v.length ? v.slice(j + 1) : null]);
        if (takesValue.has(name)) break;
      }
    }
    for (const [name, attached] of items) {
      flags.add(name);
      if (!takesValue.has(name)) continue;
      if (attached === null && (!argv[++i] || !literal(argv[i]))) return false;
      if (name === 'signal' && !signal(attached ?? argv[i].value)) return false;
    }
  }
  return flags.has('full') && !(flags.has('oldest') && flags.has('newest')) &&
    operands.length === 1 && operands.every(literal);
}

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
/** @type {Map<string, { long?: string, value?: boolean, safe?: boolean, full?: boolean, icase?: boolean, exact?: boolean, pass0?: boolean, inert?: boolean }>} */
const LONG_OPTIONS = new Map();
for (const spec of Object.values(OPTIONS)) LONG_OPTIONS.set(spec.long, spec);
for (const [flag, spec] of Object.entries(LONG_ONLY)) LONG_OPTIONS.set(flag, spec);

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
    if (v === '-' && spec.assignments) {
      i += 1; // env's legacy spelling of --ignore-environment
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

function scanSegment(words, depth, scan, inherits) {
  let i = 0;
  let eligible = inherits;
  while (i < words.length) {
    const word = words[i];
    if (!word.meta?.quoted && PREFIX_WORDS.has(word.value)) {
      i += 1;
      continue;
    }
    const lookupAssignment = /^([A-Za-z_]\w*)(?:\[[^\]]*\])?\+?=/.exec(word.value);
    const changesLookup = lookupAssignment && LOOKUP_ENV.test(lookupAssignment[1]);
    if (word.meta?.assignment || changesLookup) {
      if (changesLookup) scan.ambiguous = true;
      i += 1;
      continue;
    }
    const spec = WRAPPERS[basename(word.value)];
    if (spec && !isDynamic(word)) {
      const end = skipWrapper(words, i + 1, spec);
      eligible &&= inheritsLookup(word.value, words.slice(i + 1, end));
      i = end;
      continue;
    }
    break;
  }
  if (i >= words.length) return;
  if (isDynamic(words[i])) {
    scan.ambiguous = true;
    return;
  }
  const argv = words.slice(i);
  const name = basename(argv[0].value);
  const values = argv.map((w) => w.value);
  // read can assign to a lookup variable named by an expansion.
  if (MUTATORS.has(name) ||
      (['for', 'select'].includes(name) && LOOKUP_ENV.test(values[1])) ||
      (name === 'read' && argv.slice(1).some(isDynamic)) ||
      (['export', 'read', 'printf'].includes(name) &&
        values.slice(1).some((v) => LOOKUP_ENV.test(v.split(/[=+]/)[0]) || v === '-f'))) scan.ambiguous = true;
  if (TOOLS.has(name)) {
    const hit = parseInvocation(name, argv);
    if (hit) scan.hits.push({ ...hit, argv, eligible: eligible && argv[0].value === name });
    return;
  }
  if (depth >= MAX_DEPTH) return;
  if (SHELLS.has(name)) {
    const k = shellCommandIndex(values, 1);
    if (k > 0) {
      const ordinary = /^(?:(?:\/usr)?\/bin\/)?(?:ba|da)?sh$/.test(values[0]) &&
        values.slice(1, k).every((v) => ['-c', '--', '--noprofile', '--norc'].includes(v));
      scanCommand(values[k], depth + 1, scan, eligible && ordinary && !isDynamic(argv[k]));
    }
    return;
  }
  if (name === 'eval') {
    if (!argv.slice(1).some(isDynamic)) scanCommand(values.slice(1).join(' '), depth + 1, scan, false);
    return;
  }
  if (name === 'watch') {
    const k = skipWatchOptions(argv, 1);
    if (k < argv.length) scanCommand(values.slice(k).join(' '), depth + 1, scan, false);
  }
  // ssh, docker exec and every other program: their argv is not run by this host's shell.
}

// One lexed text: split into simple commands, following each $(...) and `...` payload.
function scanText(text, depth, scan, eligible) {
  const tokens = shellTokens(text, { preserveWords: true });
  let words = [];
  const flush = () => {
    if (words.length) scanSegment(words, depth, scan, eligible);
    words = [];
  };
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    if (isSubstitution(token)) {
      // Already scanned for bodies with the text around it: lex it, do not rescan it.
      if (depth < MAX_DEPTH) scanText(token.payload, depth + 1, scan, eligible);
      continue;
    }
    if (tokens.ops[i]) {
      if (token === '(' && words.length === 1 && tokens[i + 1] === ')') scan.ambiguous = true;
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
function scanCommand(text, depth, scan, eligible) {
  let pieces;
  try {
    pieces = executedPieces(text);
  } catch {
    pieces = [{ text }];
  }
  for (const piece of pieces) scanText(piece.text, depth, scan, eligible && !piece.depth);
}

function findInvocations(command, table = null) {
  const scan = { hits: [], ambiguous: false };
  scanCommand(command, 0, scan, true);
  const seen = new Set();
  const out = [];
  for (const hit of scan.hits) {
    // Remove each proven occurrence before deduplicating refusal text.
    if (table && !scan.ambiguous && hit.eligible && supportedArgv(hit.tool, hit.argv, table)) continue;
    const key = `${hit.tool}\0${hit.pattern}\0${hit.icase}\0${hit.exact}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ tool: hit.tool, pattern: hit.pattern, icase: hit.icase, exact: hit.exact });
  }
  return out;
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
function selfMatches(command, { platform = process.platform, until = Date.now() + TOTAL_BUDGET_MS, table = null } = {}) {
  if (platform === 'darwin') return [];
  const text = selfText(command);
  // Back-references and intervals are what make grep slow: test the other patterns first.
  const slow = (hit) => (/\\[1-9]|\{/.test(hit.pattern) ? 1 : 0);
  const hits = findInvocations(command, table).sort((a, b) => slow(a) - slow(b));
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

function procStat(pid) {
  const raw = fs.readFileSync(`/proc/${pid}/stat`, 'utf8');
  const fields = raw.slice(raw.lastIndexOf(') ') + 2).trim().split(/\s+/);
  return { parent: Number(fields[1]), start: fields[19], state: fields[0] };
}

function activation(session) {
  if (process.platform !== 'linux' || typeof session !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/.test(session)) return null;
  try {
    const config = process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
    if (!path.isAbsolute(config)) return null;
    const uid = process.getuid();
    let runtime = process.env.XDG_RUNTIME_DIR || `/run/user/${uid}`;
    try {
      const s = fs.statSync(runtime);
      if (!path.isAbsolute(runtime) || !s.isDirectory() || s.uid !== uid) runtime = config;
    } catch {
      runtime = config;
    }
    const dir = path.join(runtime, 'hov-procps');
    const receipt = path.join(dir, session);
    const d = fs.lstatSync(dir);
    const f = fs.lstatSync(receipt);
    if (!d.isDirectory() || d.uid !== uid || (d.mode & 0o777) !== 0o700 ||
        !f.isFile() || f.uid !== uid || (f.mode & 0o777) !== 0o600 || f.size > 256) return null;
    const fields = /^v1 ([A-Za-z0-9_-]+) ([1-9][0-9]*) ([0-9]+) ([0-9a-f-]+)\n$/.exec(fs.readFileSync(receipt, 'utf8'));
    if (!fields || fields[0].length !== f.size || fields[1] !== session ||
        (process.env.CLAUDE_PID && process.env.CLAUDE_PID !== fields[2])) return null;
    const boot = fs.readFileSync('/proc/sys/kernel/random/boot_id', 'ascii').trim();
    if (fields[4] !== boot) return null;
    // The hook need not inherit CLAUDE_PID. The receipt's live CLI must be
    // an ancestor of this hook, so a resumed session's old receipt cannot
    // attest a different process that is still running.
    const seen = new Set();
    let matched = false;
    for (let pid = process.ppid; pid > 0 && !seen.has(pid);) {
      seen.add(pid);
      const stat = procStat(pid);
      if (String(pid) === fields[2]) {
        matched = stat.state !== 'Z' && stat.start === fields[3];
        break;
      }
      pid = stat.parent;
    }
    if (!matched) return null;
    const bin = path.join(config, 'bin/procps');
    fs.accessSync('/usr/bin/python3', fs.constants.X_OK);
    fs.accessSync(path.join(bin, 'launcher'), fs.constants.X_OK);
    const launcher = fs.realpathSync(path.join(bin, 'launcher'));
    for (const tool of TOOLS) {
      const file = path.join(bin, tool);
      fs.accessSync(file, fs.constants.X_OK);
      fs.accessSync(`/usr/bin/${tool}`, fs.constants.X_OK);
      if (fs.realpathSync(file) !== launcher) return null;
    }
    for (const helper of ['bootstrap.sh', 'standin.py']) fs.accessSync(path.join(bin, helper), fs.constants.R_OK);
    const table = JSON.parse(fs.readFileSync(path.join(bin, 'options.json'), 'utf8'));
    if (!table.common || !table.selectors || [...TOOLS].some((tool) => !table[tool])) return null;
    return table;
  } catch {
    return null;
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
  lines.push('- Run a harmless Bash command such as `:` to activate the installed stand-ins. If this session cached an older prelude, restart Claude Code when convenient. Absolute paths and other bypasses still need a narrower query.');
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
    const hits = selfMatches(command, { until, table: activation(input.session_id) });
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
