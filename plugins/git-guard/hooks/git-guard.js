#!/usr/bin/env node
/**
 * PreToolUse Hook: Git Safety Guard
 *
 * Blocks:
 *   1. Indiscriminate staging (git add . / -A / --all).
 *   2. commit/push directly on main/master (escape: ALLOW_MAIN_COMMIT=1).
 *   3. Destructive git commands that lose work or history — reset --hard,
 *      checkout -- <path>, checkout <commit> -- <path> and the other path
 *      forms of checkout, checkout -f, switch -f / --discard-changes,
 *      restore <path>, push --force, push --delete/-d/:ref (remote branch
 *      deletion), push +refspec (bare force), clean -f, branch -D, stash
 *      drop/clear, `show <commit>:<path>` redirected onto that path,
 *      reset --merge, update-ref -d, rm -f, reflog expire --expire=now,
 *      gc --prune=now, prune, read-tree --reset -u — each answered with a
 *      safer alternative (escape:
 *      ALLOW_DESTRUCTIVE_GIT=1). While a rebase is in progress the documented
 *      recovery commands (the path forms of checkout, restore) are allowed
 *      automatically so the agent isn't trapped mid-rebase; the rest of the
 *      same command line is still checked.
 *   4. `git config` writes that install code execution / persistence —
 *      core.hooksPath, core.fsmonitor, and `!`-shell aliases, plus their
 *      inline `git -c ...` equivalents (escape: ALLOW_GIT_CONFIG_EXEC=1).
 *      These are an arbitrary-exec vector, not a normal config write; reads
 *      (--get/--list/bare key) are left alone.
 *   5. AI attribution trailers written into a commit or merge message, or into
 *      a `gh pr|issue create|comment|edit` body (Co-Authored-By naming an
 *      assistant product or an assistant vendor address, in `:` or
 *      `--trailer key=value` form, or the Claude Code byline). The attribution
 *      settings only control what Claude Code appends itself; text copied from
 *      a prompt or template lands verbatim (escape: ALLOW_AI_TRAILER=1). Human
 *      co-authors pass. Out of reach by design: text that never appears
 *      literally in the Bash command — `-F <file>` / `--body-file` written
 *      earlier, `-m "$(cat file)"`, commit.template.
 *
 *   Every ALLOW_* escape is recognised as a real environment variable, as an
 *   env assignment leading a segment, or as an earlier `export` — never as a
 *   substring inside quoted text, a heredoc body or a comment (escapeLeads).
 *   Not a rule, by measurement: identity overrides (`-c user.*` on commit).
 *   60 days of transcripts hold 114 such commands, every one a deliberately
 *   scoped identity; a deny would fight the operator's own workflow (#840).
 *
 * Follows the run-with-flags.js pattern: exports run(rawInput) for
 * direct require() without spawning a child process.
 */

'use strict';

const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { deny, allow, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');

// (indiscriminate-`add` matcher is defined below, after parseGit, so it reuses
// its optional `-C <dir>` handling)

// Protected branch names
const PROTECTED_BRANCHES = new Set(['main', 'master']);

// `git` followed by any run of GLOBAL options before the subcommand: `-C <dir>`,
// `-c key=val`, `--git-dir`/`--work-tree`/`--namespace`/`--exec-path` (either
// `=` or space form), `--no-pager`, `-p`/`--paginate`, `--no-optional-locks`,
// `--literal-pathspecs`, `--bare`, `--no-replace-objects`. Tolerating only `-C`
// let `git -c commit.gpgsign=false commit` and `git --no-pager commit` walk past
// every subcommand rule, the commit-on-main rule included (2026-09-01 inward
// vet of #832). Only `-C` carries a cwd for the branch checks (extractCwd).
const GIT_LONG_VALUED = String.raw`--(?:git-dir|work-tree|namespace|exec-path|config-env|super-prefix)`;
// One option and the space after it, in two shapes: with a quoted value, which the walk
// below tries first, and every other shape. At one place each matches at most one way.
const QUOTED_OPT_RE = new RegExp(String.raw`(?:-[Cc]|` + GIT_LONG_VALUED + String.raw`)\s+(?:"[^"]+"|'[^']+')\s+`, 'y');
const BARE_OPT_RE = new RegExp(
  String.raw`(?:-[Cc]\s+\S+|-c\S+|` + GIT_LONG_VALUED + String.raw`(?:=\S+|\s+\S+)|--(?:no-pager|paginate|no-optional-locks|literal-pathspecs|glob-pathspecs|noglob-pathspecs|icase-pathspecs|no-replace-objects|no-lazy-fetch|no-advice|bare)|-[pP])\s+`,
  'y'
);
const GIT_HEAD_RE = /^git\s+/;
// A git command read once: the places its option run can stop, where a subcommand or a
// `-C` may stand. A quoted value also reads as a bare word, so there are two ways on;
// each place is walked once, which keeps the walk linear. `stops` holds them in the
// order a subcommand is looked for (the longest run of options first), `early` in the
// order `-C` is (the shortest first).
function parseGit(text) {
  const head = GIT_HEAD_RE.exec(text);
  const first = head ? head[0].length : 0;
  if (first && text[first] !== '-') return { text, stops: [first], early: [first] };
  const stops = [];
  const early = [];
  const seen = new Set();
  // A negative entry: every way on from that place has been walked.
  const todo = first ? [first] : [];
  while (todo.length) {
    const at = todo.pop();
    if (at < 0) {
      stops.push(-at);
      continue;
    }
    if (seen.has(at)) continue;
    seen.add(at);
    early.push(at);
    todo.push(-at);
    for (const option of [BARE_OPT_RE, QUOTED_OPT_RE]) {
      option.lastIndex = at;
      if (option.test(text)) todo.push(option.lastIndex);
    }
  }
  return { text, stops, early };
}
const RE_GIT_CACHE = new Map();
const firstAt = (body, text, places) => {
  let re = RE_GIT_CACHE.get(body);
  if (!re) {
    re = new RegExp(body, 'y');
    RE_GIT_CACHE.set(body, re);
  }
  for (let i = 0; i < places.length; i++) {
    re.lastIndex = places[i];
    const m = re.exec(text);
    if (m) return m;
  }
  return null;
};
// `body` as the subcommand of a parsed git command: the match, or null.
const gitSub = (git, body) => firstAt(body, git.text, git.stops);
const isSub = (git, body) => firstAt(body, git.text, git.stops) !== null;
const dashC = (git) => firstAt(String.raw`-C\s+("[^"]*"|'[^']*'|\S+)`, git.text, git.early);
const INLINE_CONFIG_EXEC_RE = /(?:^|\s)-c\s+(core\.hooksPath|core\.fsmonitor)\s*=/i;

// Stages everything indiscriminately. Confirms it is a `git [-C dir] add` (gitSub),
// then flags the stage-all forms: a whole-cwd pathspec (`.` or `./`, bare or after
// the `--` pathspec separator), or `-A`/`--all` with no pathspec that limits it.
// Evaluated against the env-stripped, quote-scrubbed command in run() so a
// `FOO=bar git add -A` prefix cannot slip past, and `-C`-aware so
// `git -C repo add -- .` is caught too. A specific `./path` (not the bare cwd) is
// intentionally allowed.
//
// With pathspecs, `git add -A a b` stages exactly what `git add a b` stages, so it
// passes when every pathspec is plain: a relative path of ordinary characters that
// does not normalize to the cwd (`./.`) or climb out of it (`..`). Pathspec magic
// (`:/`, `:(top)`), absolute and `~` paths, globs, quoted names and shell
// expansions keep the deny, as does `--pathspec-from-file`, which can't be read
// here. Redirections (`2>&1`, `> log`) and a trailing `&` are not pathspecs.
const PLAIN_PATHSPEC = /^[A-Za-z0-9_@%+=,./-]+$/;
const isPlainPathspec = (p) => {
  if (!PLAIN_PATHSPEC.test(p) || p.startsWith('/') || p.startsWith('-')) return false;
  const n = path.posix.normalize(p);
  return n !== '.' && n !== './' && n !== '..' && !n.startsWith('../');
};
// The words after a git subcommand, with redirections (`2>&1`, `> log`) and a
// trailing `&` dropped, up to a shell comment (`git checkout main # not -f`).
// A quoted span arrives as one placeholder word, so a `#` that starts a word
// here is never quoted text.
const argWords = (rest) => {
  const tokens = rest.split(/\s+/).filter(Boolean);
  const words = [];
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.startsWith('#')) break;
    if (t === '&') continue;
    const at = t.search(/[<>]/);
    if (at === -1) {
      words.push(t);
      continue;
    }
    if (/[<>]$/.test(t)) i++; // `>` or `2>` alone: its target is the next token
    // What stands before a redirection is a word of its own (`a.txt>log`), unless
    // it is the redirection's own descriptor number or `&` (`2>&1`, `&>log`).
    const before = t.slice(0, at);
    if (before && !/^(?:\d+|&)$/.test(before)) words.push(before);
  }
  return words;
};
// The pathspecs of a `git add` segment, or null when they can't be known.
const addPathspecs = (git) => {
  const m = gitSub(git, String.raw`add(?:\s|$)`);
  const specs = [];
  let opts = true;
  for (const t of argWords(git.text.slice(m.index + m[0].length))) {
    if (opts && t === '--') { opts = false; continue; }
    if (opts && t.startsWith('-')) {
      if (t.startsWith('--pathspec-from-file')) return null;
      continue;
    }
    specs.push(t);
  }
  return specs;
};
const isDangerousAdd = (git) => {
  const c = git.text;
  if (!isSub(git, String.raw`add(?:\s|$)`)) return false;
  if (/(?:^|\s)(?:--\s+)?\.\/?(?:\s|$)/.test(c)) return true;
  if (!/(?:^|\s)(?:-A|--all)(?:\s|$)/.test(c)) return false;
  const specs = addPathspecs(git);
  return !specs || specs.length === 0 || !specs.every(isPlainPathspec);
};

// Split a `git push` command's argument list into refspec-shaped tokens:
// quote-aware, flags (leading `-`) dropped. `tokens[0]` is the remote when
// present; everything after is a refspec. Shared by the protected-branch
// refspec check (3a, below) and the destructive push rules in DESTRUCTIVE_GIT
// so all three read the same argument list instead of three independent
// parses drifting apart. Returns null if `command` isn't a `git push`.
function pushArgTokens(git) {
  const m = gitSub(git, String.raw`push\b`);
  if (!m) return null;
  return (git.text.slice(m.index + m[0].length).match(/(?:"[^"]*"|'[^']*'|\S)+/g) || [])
    .map((t) => t.replace(/^["']|["']$/g, ''))
    .filter((t) => !t.startsWith('-'));
}

// The branches a push writes, when the command names every one of them: HEAD stands for
// the current branch, and none at all for a dry run or `--tags` alone. null when git picks
// (no refspec), a pattern does, or an option or variable makes the argument list unsure.
const REDIRECT_RE = /\s(?:\d*>{1,2}(?:&\d|\s*[^\s&]+)|&>{1,2}\s*\S+)/g;
const PUSH_FLAG_RE =
  /^(?:-[quvnfd]+|--(?:quiet|verbose|progress|no-progress|porcelain|dry-run|set-upstream|force|force-with-lease|force-if-includes|delete|no-verify|atomic|follow-tags|tags)(?:=\S+)?)$/;
const PLAIN_REF = /^[A-Za-z0-9][\w./-]*$/;
const pushDest = (spec) =>
  spec
    .slice(spec.lastIndexOf(':') + 1)
    .replace(/^\+/, '')
    .replace(/^(?:refs\/)?heads\//, '');
function namedPushDests(command, sure) {
  const plain = command.replace(REDIRECT_RE, ' ');
  const options = (plain.split(/\spush(?:\s|$)/).slice(1).join(' ').match(/(?:^|\s)-\S*/g) || []).map((o) => o.trim());
  if (!options.every((o) => PUSH_FLAG_RE.test(o))) return null;
  const words = (pushArgTokens(parseGit(plain)) || []).map((t) => sure(t));
  // `git push $OPTS origin` names no branch: the first word may be an option, or nothing.
  if (words.length && !/^[^\s$-][^\s$]*$/.test(words[0])) return null;
  if (options.some((o) => /^(?:--dry-run|-[quvfd]*n[quvnfd]*)$/.test(o))) return [];
  if (words.length < 2 && options.includes('--tags')) return [];
  const dests = words.slice(1).map((w) => pushDest(w).replace(/^@$/, 'HEAD'));
  return dests.length && dests.every((d) => PLAIN_REF.test(d)) ? dests : null;
}

// A short-option word that carries `f` (force): `-f`, `-qf`. A letter that takes
// the rest of the word as its value ends the scan, so `-bfix` (a new branch
// named `fix`) is not a force.
const forcesInCluster = (word, valueLetters) => {
  if (!/^-[A-Za-z0-9]+$/.test(word)) return false;
  for (let i = 1; i < word.length; i++) {
    if (word[i] === 'f') return true;
    if (valueLetters.includes(word[i])) return false;
  }
  return false;
};
// `word` is `full` or a prefix of it at least `min` long: git accepts an
// unambiguous abbreviation of a long option.
const abbreviates = (word, full, min) => word.length >= min && full.startsWith(word);

// How a `git checkout` / `git switch` segment loses uncommitted work, or ''.
//   'force': -f / --force (switch: also --discard-changes) throws local changes
//            away to complete the switch.
//   'paths': checkout in path mode overwrites the named files from the index or
//            a commit: a pathspec after `--` (`checkout HEAD~1 -- a.js`,
//            `checkout --theirs -- a.js`) or a `.` / `./x` pathspec without it
//            (`checkout HEAD .`). `git checkout <branch> --`, with nothing after
//            the separator, only switches.
// Not covered: path mode written without the separator, other than the `.` forms
// above. `git checkout src/a.js` is a path only when no branch has that name,
// which the command text cannot show. `git checkout HEAD src/a.js`,
// `git checkout --ours a.js` and `--pathspec-from-file` would need the words
// that are option values or command substitutions told apart from pathspecs,
// which takes a shell parse this guard does not do.
const checkoutLoss = (git) => {
  const m = gitSub(git, String.raw`(checkout|switch)(?:\s|$)`);
  if (!m) return '';
  const isSwitch = m[1] === 'switch';
  // A segment that closes a subshell ends in `)`: `(cd repo && git checkout -f)`.
  const words = argWords(git.text.slice(m.index + m[0].length)).map((w) => dropTail(w, ')')).filter(Boolean);
  const sep = words.indexOf('--');
  const head = sep === -1 ? words : words.slice(0, sep);
  for (const w of head) {
    if (forcesInCluster(w, isSwitch ? 'cC' : 'bBU')) return 'force';
    if (isSwitch ? w === '--force' || abbreviates(w, '--discard-changes', 4) : abbreviates(w, '--force', 3)) {
      return 'force';
    }
  }
  if (isSwitch) return '';
  if (sep !== -1 && sep < words.length - 1) return 'paths';
  return head.some((w) => w === '.' || w.startsWith('./')) ? 'paths' : '';
};

// `text` without the run of `chars` at its end. A pattern for this rescans a run that
// does not reach the end from each of its places.
const dropTail = (text, chars) => {
  let end = text.length;
  while (end > 0 && chars.includes(text[end - 1])) end--;
  return text.slice(0, end);
};
// The argument words of a `git <sub> ...` segment (redirections dropped), or
// null when the segment runs another subcommand. A `)` that closes a subshell
// or a command substitution is not part of the last word.
const SUB_END_RE = /^[\s)<>]?$/;
const subWords = (git, sub) => {
  for (const at of git.stops) {
    const end = at + sub.length;
    if (!git.text.startsWith(sub, at) || !SUB_END_RE.test(git.text.charAt(end))) continue;
    return argWords(git.text.slice(end))
      .map((w) => dropTail(w, ')'))
      .filter(Boolean);
  }
  return null;
};
// The words before a `--` separator: where the options are.
const optionWords = (words) => {
  const sep = words.indexOf('--');
  return sep === -1 ? words : words.slice(0, sep);
};
// A short-option word that carries the letter: `-n`, `-rn`.
const hasShortFlag = (word, letter) => /^-[A-Za-z]+$/.test(word) && word.includes(letter);
const dryRun = (opts) => opts.some((w) => hasShortFlag(w, 'n') || abbreviates(w, '--dry-run', 4));
// The options of a `git clean` that deletes, or null. `-e` takes a value, the rest
// of its word or the next word, which is never read as an option.
const forcedClean = (git, expand) => {
  const words = subWords(git, 'clean') || [];
  const opts = [];
  for (let i = 0; i < words.length; i++) {
    const w = expand(words[i]).replace(/["'\\]/g, '');
    if (w === '--') break;
    if (w === '--exclude') {
      i++;
      continue;
    }
    const e = /^-[A-Za-z]/.test(w) ? w.indexOf('e') : -1;
    if (e === -1) {
      opts.push(w);
      continue;
    }
    if (e === w.length - 1) i++;
    opts.push(w.slice(0, e));
  }
  return opts.some((w) => hasShortFlag(w, 'f') || abbreviates(w, '--force', 3)) && !dryRun(opts) ? opts : null;
};
// An expiry age that spares nothing. git reads `0` as this moment, so it acts
// as `now` does.
const expiresEverything = (age) => /^(?:now|all|0)$/.test(age.replace(/["']/g, ''));
// Whether a `-c <name>=<age>` option gives one of the named settings (written
// in lower case) an age that spares nothing, for this one run.
const oneRunAgeSparesNothing = (c, expand, names) => {
  const words = expand(c).replace(/["']/g, '').split(/\s+/);
  for (let i = 0; i < words.length - 1; i++) {
    if (words[i] !== '-c') continue;
    const eq = words[i + 1].indexOf('=');
    if (eq === -1) continue;
    if (names.includes(words[i + 1].slice(0, eq).toLowerCase()) && expiresEverything(words[i + 1].slice(eq + 1))) {
      return true;
    }
  }
  return false;
};

// `git show <commit>:<path> > <path>` (also `git cat-file -p`): the shell
// empties the working copy of that file before git writes the older version
// into it, so uncommitted changes to it are gone. `>>` appends and loses
// nothing. The target is matched against the source path as written, and
// under `-C <dir>` also against `<dir>/<path>`: with `-C` git reads another
// checkout, but the redirect still empties the file of that name in the
// folder the command runs in. Both sides are resolved from the segment's
// folder; where that folder is not known, or a path holds a variable the
// command does not set, they are compared as tidied text. Quoted text and
// same-command variables are restored first. `--output <file>` counts as a
// redirect to that file. Not covered: a pipe into another program that writes
// the file (`| tee <path>`). Read wrongly: a source named from a subfolder of
// its repository without `./`. git reads that from the repository root, and
// the guard, which does not ask git where the root is, reads it from the
// subfolder: it passes a redirect onto the root's file and refuses one onto
// the subfolder's file of the same name.
const showOverwritesSource = (git, expand = (s) => s, folder = () => '') => {
  const m = gitSub(git, String.raw`(?:show|cat-file)(?:\s|$)`);
  if (!m) return false;
  // A word as the shell hands it over: without a `)` or `&` that ends the
  // command right after it, quotes off, quoted text and variables restored.
  const plain = (w) => expand(dropTail(w, ')&').replace(/["']/g, ''));
  const sources = [];
  const targets = [];
  const tokens = git.text.slice(m.index + m[0].length).split(/\s+/).filter(Boolean);
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.startsWith('#')) break;
    // `--output <file>` makes git open the file for writing, which empties it
    // as a redirect does.
    if (t === '--output' || t.startsWith('--output=')) {
      let named = t.slice(9);
      if (t === '--output') {
        i++;
        named = tokens[i] || '';
      }
      if (plain(named)) targets.push(plain(named));
      continue;
    }
    let word = t;
    const r = /^(.*?)(>>?)(.*)$/.exec(t);
    if (r) {
      // What stands before the `>` is the redirection's own descriptor (`2>`,
      // `&>`) or a word of its own (`HEAD:a.js>a.js`).
      word = /^(?:\d+|&)$/.test(r[1]) ? '' : r[1];
      const viaAmpersand = r[3].startsWith('&');
      let target = viaAmpersand ? r[3].slice(1) : r[3];
      if (!target) {
        i++;
        target = tokens[i] || '';
      }
      target = plain(target);
      // `>&2` and `>&-` copy or close a descriptor; `>&file` writes the file.
      // Any descriptor opened with `>` empties its file, `2>` included.
      const descriptor = viaAmpersand && /^(?:\d+|-)$/.test(target);
      if (r[2] === '>' && target && !descriptor) targets.push(target);
    }
    if (!word || word.startsWith('-')) continue;
    // `<commit>:<path>`, and `:<stage>:<path>` for an index stage.
    const object = plain(word);
    const first = object.indexOf(':');
    const last = object.lastIndexOf(':');
    if (first !== -1 && first < object.length - 1) sources.push(object.slice(first + 1));
    if (last > first && last < object.length - 1) sources.push(object.slice(last + 1));
  }
  if (!sources.length || !targets.length) return false;
  // One spelling per file: from the segment's folder when that is known and
  // the path holds no unexpanded variable, else the tidied text.
  const cwd = folder();
  const key = (p) => (cwd && !p.includes('$') ? path.resolve(cwd, p) : path.normalize(p));
  const moved = dashC(git);
  const gitDir = moved ? expand(unquote(moved[1])) : '';
  const written = new Set();
  for (const source of sources) {
    written.add(key(source));
    if (gitDir) written.add(key(path.join(gitDir, source)));
  }
  for (const target of targets) {
    if (written.has(key(target))) return true;
  }
  return false;
};

// Destructive commands that discard work/history, each mapped to a safer form.
// `recoverable: true` marks the documented mid-rebase recovery path
// (the path forms of checkout, restore), which is allowed while a rebase is in
// progress.
// `permanent` marks the commands that erase what git would recover other losses from,
// everyone's branches on the remote, or ignored files the caller never named.
// ALLOW_DESTRUCTIVE_GIT=1 does not clear those.
const DESTRUCTIVE_GIT = [
  {
    label: 'git reset --hard',
    danger: (git) => isSub(git, String.raw`reset\b`) && /\s--hard\b/.test(git.text),
    why: 'discards all uncommitted changes permanently',
    safe: 'git stash (recoverable)',
  },
  {
    label: 'git checkout -- <path>',
    danger: (git) => isSub(git, String.raw`checkout\s+(?:--(?:\s|$)|\.(?:\s|$))`),
    why: 'discards uncommitted changes to those files',
    safe: 'git stash push [path] (preserves changes)',
    recoverable: true,
  },
  {
    label: 'git checkout -f',
    danger: (git) => isSub(git, String.raw`checkout(?:\s|$)`) && checkoutLoss(git) === 'force',
    why: 'throws away uncommitted changes to tracked files to complete the checkout',
    safe: 'commit the work or `git stash push -m <tag>` first, then check out without -f; for a clean copy of another branch, `git worktree add <dir> <branch>`',
  },
  {
    label: 'git switch -f / --discard-changes',
    danger: (git) => isSub(git, String.raw`switch(?:\s|$)`) && checkoutLoss(git) === 'force',
    why: 'throws away uncommitted changes to tracked files to complete the switch',
    safe: 'commit the work or `git stash push -m <tag>` first, then switch without the flag; for a clean copy of another branch, `git worktree add <dir> <branch>`',
  },
  {
    label: 'git checkout [<commit>] -- <path>',
    danger: (git) => checkoutLoss(git) === 'paths',
    why: 'overwrites those files from the index or that commit, discarding uncommitted changes to them',
    safe: 'git stash push <path> first (preserves changes); to read an older version without touching the file, `git show <commit>:<path>`',
    recoverable: true,
  },
  {
    label: 'git restore <path>',
    danger: (git) =>
      isSub(git, String.raw`restore\b`) &&
      !(/--staged\b/.test(git.text) && !/--worktree\b/.test(git.text)),
    why: 'discards uncommitted worktree changes',
    safe: 'git stash push [path]',
    recoverable: true,
  },
  {
    label: 'git push --force',
    danger: (git) =>
      isSub(git, String.raw`push\b`) &&
      (/(?:^|\s)--force(?![-\w])/.test(git.text) || /(?:^|\s)-[a-eg-z]*f[a-z]*\b/.test(git.text)),
    why: 'can overwrite commits pushed by others',
    safe: 'on a branch with an open PR, `gh pr update-branch` or merge `origin/<default>` and push normally; otherwise `git push --force-with-lease` (fails if the remote moved)',
  },
  {
    label: 'git push --delete/-d/:ref (remote branch deletion)',
    danger: (git) => {
      if (isSub(git, String.raw`push\b`) && /(?:^|\s)(?:--delete|-d)\b/.test(git.text)) return true;
      // Bare `:branch` refspec (empty source = "delete this ref on the remote"),
      // e.g. `git push origin :feature-x`. tokens[0] is the remote; everything
      // after is a refspec (same convention as 3a below).
      const tokens = pushArgTokens(git);
      return !!tokens && tokens.slice(1).some((t) => t.startsWith(':'));
    },
    why: 'deletes a branch on the remote for everyone who has not fetched yet',
    safe: 'gh pr merge --delete-branch (API-side, safe post-merge)',
  },
  {
    label: 'git push +refspec (bare force-push prefix)',
    danger: (git) => {
      const tokens = pushArgTokens(git);
      return !!tokens && tokens.slice(1).some((t) => t.startsWith('+'));
    },
    why: 'the leading `+` force-pushes that refspec regardless of --force, and can overwrite commits pushed by others',
    safe: 'on a branch with an open PR, `gh pr update-branch` or merge `origin/<default>` and push normally; otherwise `git push --force-with-lease` (fails if the remote moved), or drop the `+` prefix',
  },
  {
    label: 'git push --mirror',
    danger: (git) => {
      const opts = optionWords(subWords(git, 'push') || []);
      // No other option of `git push` starts with an m.
      return !dryRun(opts) && opts.some((w) => abbreviates(w, '--mirror', 3));
    },
    permanent: true,
    why: "makes the remote a copy of this clone: every branch and tag without a local one is deleted there, other agents' and other machines' included, and the rest are overwritten",
    safe: '`git push <remote> <branch>` for the branch you mean; to fill a new, empty repository, `git push --all <remote>` and then `git push --tags <remote>`; with --dry-run, a mirror only lists what it would do',
  },
  {
    label: 'git push --prune',
    danger: (git, expand) => {
      const opts = optionWords(subWords(git, 'push') || []);
      if (dryRun(opts) || !opts.some((w) => abbreviates(w, '--prune', 5))) return false;
      // A branch named in full is only pushed; a pattern, or no refspec, takes in the others.
      const refspecs = (pushArgTokens(git) || []).slice(1);
      return !refspecs.length || refspecs.some((t) => expand(t).includes('*'));
    },
    why: "deletes the branches or tags on the remote that have no local one of the same name, other agents' and other machines' included",
    safe: '`git push <remote> <branch>` for the branch you mean; the same command with --dry-run lists what would go',
  },
  {
    label: 'git clean -x / -X',
    danger: (git, expand) => {
      const opts = forcedClean(git, expand);
      return !!opts && opts.some((w) => hasShortFlag(w, 'x') || hasShortFlag(w, 'X'));
    },
    permanent: true,
    why: 'deletes ignored files too, which no commit holds: local databases, .env files, saved results',
    safe: '`git clean -ndx` lists what would go; then remove the build folders you mean by name, such as `rm -r node_modules`',
  },
  {
    label: 'git clean -f',
    danger: (git, expand) => !!forcedClean(git, expand),
    why: 'permanently deletes untracked files',
    safe: 'git clean -fdn (preview first)',
  },
  {
    label: 'git branch -D',
    // -d with -f, together or apart, is -D by another spelling.
    danger: (git) => isSub(git, String.raw`branch\b`)
      && (/(?:^|\s)-D\b/.test(git.text)
        || (/(?:^|\s)(?:-[a-ce-z]*d[a-z]*|--delete)(?=\s|$)/.test(git.text) && /(?:^|\s)(?:-[a-eg-z]*f[a-z]*|--force)(?=\s|$)/.test(git.text))),
    why: 'force-deletes a branch even if it is unmerged',
    safe: 'gh pr merge --delete-branch, or `git branch -d`, which refuses an unmerged branch (where dcg runs, it blocks -d too)',
  },
  {
    label: 'git stash drop/clear',
    danger: (git) => isSub(git, String.raw`stash\s+(?:drop|clear)\b`),
    why: 'permanently drops stashed changes',
    safe: 'git stash list (verify first)',
  },
  {
    label: 'git show <commit>:<path> > <path>',
    danger: (git, expand, folder) => showOverwritesSource(git, expand, folder),
    why: 'the redirect empties the working copy of that file before git writes the older version into it, so uncommitted changes to it are lost',
    safe: 'git stash push <path> first (preserves changes), or write the older version somewhere else: `git show <commit>:<path> > /tmp/<name>`',
  },
  {
    label: 'git reset --merge',
    danger: (git) => {
      const words = subWords(git, 'reset');
      // git takes any prefix that is not also one of `--mixed`: `--me`, `--mer`.
      return !!words && optionWords(words).some((w) => abbreviates(w, '--merge', 4));
    },
    why: 'discards staged changes: a file changed in the index is reset in the working tree as well',
    safe: 'git stash (recoverable); to back out of a merge, `git merge --abort`',
  },
  {
    label: 'git update-ref -d',
    danger: (git) => {
      const words = subWords(git, 'update-ref');
      if (!words) return false;
      const opts = optionWords(words);
      for (let i = 0; i < opts.length; i++) {
        const w = opts[i];
        if (!/^-[A-Za-z]/.test(w)) continue;
        // A cluster of short flags. `-m` takes the rest of its word, or else
        // the next word, as the reflog message: `-dm note` deletes, `-md` does
        // not, and in `-m -d` the `-d` is the message.
        const d = w.indexOf('d');
        const m = w.indexOf('m');
        if (d !== -1 && (m === -1 || d < m)) return true;
        if (m !== -1 && m === w.length - 1) i++;
      }
      return false;
    },
    why: 'deletes the ref with no merged check: on a branch that is `git branch -D`, and on `refs/stash` it drops every stash',
    safe: 'for a merged branch, gh pr merge --delete-branch; to retire a branch, rename it (`git branch -m <name> <name>-old`); for any other ref, point a second ref at the same commit first (`git update-ref refs/backup/<name> <ref>`) so it stays reachable',
  },
  {
    label: 'git rm -f',
    danger: (git) => {
      const words = subWords(git, 'rm');
      if (!words) return false;
      const opts = optionWords(words);
      if (!opts.some((w) => forcesInCluster(w, '') || abbreviates(w, '--force', 3))) return false;
      // --cached leaves the files in place; -n / --dry-run removes nothing.
      return !opts.some(
        (w) => abbreviates(w, '--cached', 3) || hasShortFlag(w, 'n') || abbreviates(w, '--dry-run', 3)
      );
    },
    why: 'deletes the files even when they hold uncommitted changes',
    safe: '`git rm <path>` (refuses when the file has uncommitted changes), or `git rm --cached <path>` to untrack it and keep the file',
  },
  {
    label: 'git reflog expire --expire=now',
    danger: (git, expand) => {
      // `git gc` expires the reflog too.
      const isGc = !!subWords(git, 'gc');
      const words = subWords(git, 'reflog');
      if (!isGc && (!words || words[0] !== 'expire')) return false;
      // --dry-run only lists what would go.
      if (words && words.some((w) => abbreviates(w, '--dry-run', 3))) return false;
      // Both commands take the age as configuration for this one run.
      if (oneRunAgeSparesNothing(git.text, expand, ['gc.reflogexpire', 'gc.reflogexpireunreachable'])) return true;
      if (!words) return false;
      for (let i = 1; i < words.length; i++) {
        const eq = words[i].indexOf('=');
        // git takes `--expire` and any longer prefix of `--expire-unreachable`.
        if (!abbreviates(eq === -1 ? words[i] : words[i].slice(0, eq), '--expire-unreachable', 8)) continue;
        if (expiresEverything(expand(eq === -1 ? words[i + 1] || '' : words[i].slice(eq + 1)))) return true;
      }
      return false;
    },
    permanent: true,
    why: 'erases the reflog entries that make dropped commits, hard resets and stashes recoverable',
    safe: 'leave the reflog alone: git expires old entries on its own schedule',
  },
  {
    label: 'git gc --prune=now',
    danger: (git, expand) => {
      const words = subWords(git, 'gc');
      if (!words) return false;
      // The same age given as configuration for this one run.
      if (oneRunAgeSparesNothing(git.text, expand, ['gc.pruneexpire'])) return true;
      return words.some((w) => {
        const eq = w.indexOf('=');
        return eq !== -1 && abbreviates(w.slice(0, eq), '--prune', 3) && expiresEverything(expand(w.slice(eq + 1)));
      });
    },
    permanent: true,
    why: 'deletes unreachable objects at once: the last copy of anything dropped, reset away, or staged and never committed',
    safe: '`git gc` (keeps the two-week grace period)',
  },
  {
    label: 'git prune',
    danger: (git, expand) => {
      const words = subWords(git, 'prune');
      if (!words) return false;
      const opts = optionWords(words);
      if (opts.some((w) => hasShortFlag(w, 'n') || abbreviates(w, '--dry-run', 3))) return false;
      for (let i = 0; i < opts.length; i++) {
        const eq = opts[i].indexOf('=');
        if (!abbreviates(eq === -1 ? opts[i] : opts[i].slice(0, eq), '--expire', 3)) continue;
        // An age keeps what is newer than it; `now` keeps nothing.
        return expiresEverything(expand(eq === -1 ? opts[i + 1] || '' : opts[i].slice(eq + 1)));
      }
      return true; // no --expire: every unreachable object goes
    },
    permanent: true,
    why: 'deletes every unreachable object at once: the last copy of anything dropped, reset away, or staged and never committed',
    safe: '`git prune -n` lists what would go; `git gc` keeps the two-week grace period',
  },
  {
    label: 'git read-tree --reset -u',
    danger: (git) => {
      const words = subWords(git, 'read-tree');
      if (!words || !words.some((w) => abbreviates(w, '--reset', 5))) return false;
      if (words.some((w) => abbreviates(w, '--dry-run', 3) || hasShortFlag(w, 'n'))) return false;
      return words.some((w) => hasShortFlag(w, 'u'));
    },
    why: 'overwrites the index and the working tree from that commit, discarding uncommitted changes the way `git reset --hard` does',
    safe: 'git stash (recoverable)',
  },
];

// AI attribution trailers a model may write INTO a commit message (dotfiles#823).
// The attribution setting only governs the trailer Claude Code appends itself;
// when a prompt or an instruction template hands the model the trailer, it lands
// verbatim (smaug, 2026-08-20: 34 commit calls carried it despite
// includeCoAuthoredBy=false). Matched on the RAW command so heredoc bodies count,
// but anchored to trailer position (line start or the opening quote of a -m /
// --trailer argument) so prose that merely discusses the convention passes.
// Three shapes hit: a trailer naming an assistant product (`:` or git's
// `--trailer key=value` `=`), a trailer whose address is at an assistant
// vendor domain (catches `Anthropic <hi@anthropic.com>`, `Devin <…@cognition.ai>`,
// `Happy <…@happy.engineering>` without listing ambiguous human first names),
// and the Claude Code byline. Human co-authors pass, and the deny text quotes
// only the name part, never an address.
// The space before the trailer is crossed from a quote or the start, and within one line
// from a newline, so no run of blank lines is read twice. The address shape stops at its
// `<`; what closes it is looked up once for all the trailers that share it.
const AI_TRAILER_RE = new RegExp(
  String.raw`(?:["']\s*|^\s*|\n[^\S\n]*)(?:` +
    String.raw`Co-Authored-By\s*[:=]\s*(?:Claude|Anthropic|Codex|Cursor|(?:GitHub\s+)?Copilot|Gemini|ChatGPT|GPT-?\d|OpenAI|Droid|Factory|aider)\b[^\n"'<]{0,60}` +
    String.raw`|Co-Authored-By\s*[:=]\s*[^\n"'<]{0,60}<` +
    String.raw`|(?:🤖\s*)?Generated with \[?Claude Code)`,
  'gi'
);
const AI_ADDRESS_RE = /(?:@(?:anthropic\.com|openai\.com|cursor\.(?:com|sh)|factory\.ai|cognition\.ai|aider\.chat|happy\.engineering)|kiro@amazon\.com)$/i;
const ADDRESS_END_RE = /[>\n]/g;
function aiAttributionTrailer(cmd) {
  // The first `>` or newline at or after the latest `<`.
  let end = -1;
  AI_TRAILER_RE.lastIndex = 0;
  for (let m = AI_TRAILER_RE.exec(cmd); m; m = AI_TRAILER_RE.exec(cmd)) {
    if (m[0].endsWith('<')) {
      const open = m.index + m[0].length;
      if (end < open) {
        ADDRESS_END_RE.lastIndex = open;
        const close = ADDRESS_END_RE.exec(cmd);
        end = close ? close.index : cmd.length;
      }
      // No address listed above is as long as 24.
      if (cmd.charAt(end) !== '>' || !AI_ADDRESS_RE.test(cmd.slice(Math.max(open, end - 24), end))) {
        AI_TRAILER_RE.lastIndex = m.index + 1;
        continue;
      }
    }
    return m[0].split('<')[0].trim().slice(0, 80);
  }
  return null;
}

// Text an agent controls but a guard must not read as command shape: heredoc bodies,
// comments and quoted strings. One pass from left to right, as the shell reads: an
// apostrophe in a comment or in "it's" opens no quote, and a `#` in a quote no comment.
// `quote` says what stands for a quoted span. What follows `<<EOF` on its own line is
// still command text.
const HEREDOC_OPEN_RE = /<<-?\s*\\?(['"]?)([A-Za-z_]\w*)\1/g;
// The heredoc pattern below with the name taken whole: run while it matches, each time further on.
const HEREDOC_WHOLE_RE = /<<-?\s*\\?(['"]?)(?=([A-Za-z_]\w*))\2\1([^\n]*)(?:\n[\s\S]*?)?\n[ \t]*\2\b/y;
const FIRST_WORD_RE = /\n[ \t]*([A-Za-z_]\w*)/g;
// Replaces what `<<-?\s*\\?(['"]?)([A-Za-z_]\w*)\1([^\n]*)(?:\n[\s\S]*?)?\n[ \t]*\2\b`
// matches by ' ' and its third group. That pattern can read to the end of the command from
// every opener. So it is tried for a few heredocs only, and after those, or after an opener
// that nothing closes, the first word of every line is listed once.
// Unquoted, the name may be any start of the word after `<<` that closes, the longest first.
function dropHeredocs(command) {
  if (!command.includes('<<')) return command;
  // For each first word, where its lines start and how many of them are behind.
  const lines = new Map();
  const behind = new Map();
  const lengths = new Set();
  let longest = [];
  let listed = false;
  let direct = 4;
  let out = '';
  let from = 0;
  let newline = -1;
  HEREDOC_OPEN_RE.lastIndex = 0;
  for (let m = HEREDOC_OPEN_RE.exec(command); m; m = HEREDOC_OPEN_RE.exec(command)) {
    if (!listed) {
      HEREDOC_WHOLE_RE.lastIndex = m.index;
      const whole = direct > 0 ? HEREDOC_WHOLE_RE.exec(command) : null;
      if (whole) {
        direct--;
        out += command.slice(from, m.index) + ' ' + whole[3];
        from = m.index + whole[0].length;
        HEREDOC_OPEN_RE.lastIndex = from;
        continue;
      }
      listed = true;
      for (const line of command.matchAll(FIRST_WORD_RE)) {
        const list = lines.get(line[1]);
        if (list) list.push(line.index);
        else {
          lines.set(line[1], [line.index]);
          behind.set(line[1], 0);
          lengths.add(line[1].length);
        }
      }
      longest = Array.from(lengths).sort((a, b) => b - a);
    }
    const after = m.index + m[0].length;
    if (newline < after) newline = command.indexOf('\n', after);
    if (newline === -1) break;
    const word = m[2];
    for (const length of longest) {
      if (length > word.length || (m[1] && length !== word.length)) continue;
      const name = word.slice(0, length);
      const list = lines.get(name);
      if (!list) continue;
      let i = behind.get(name) || 0;
      while (i < list.length && list[i] < newline) i++;
      behind.set(name, i);
      if (i === list.length) continue;
      // The pattern takes a later line before the one right under the opener.
      const close = list[i] === newline && i + 1 < list.length ? list[i + 1] : list[i];
      out += command.slice(from, m.index) + ' ' + command.slice(after - word.length + length, newline);
      from = command.indexOf(name, close) + length;
      HEREDOC_OPEN_RE.lastIndex = from;
      break;
    }
  }
  return out + command.slice(from);
}
const SPAN_RE = /\\[\s\S]|'[^']*'|"|(?:^|[\s;])#[^\n]*/g;
// The index after the double quote that ends the span opened at `start`, or 0 when
// nothing ends it. With `nested`, a `$( )` in the span is held whole, the quotes in it
// included. A loop and not a pattern: a pattern for this backtracks without end.
function spanEnd(text, start, nested) {
  const within = [];
  for (let i = start + 1; i < text.length; i++) {
    const c = text[i];
    const inCommand = within[within.length - 1] === '(';
    if (c === '\\') i++;
    else if (c === '"') {
      if (inCommand) within.push(c);
      else if (!within.length) return i + 1;
      else within.pop();
    } else if (inCommand && c === "'") {
      i = text.indexOf(c, i + 1);
      if (i === -1) return 0;
    } else if (inCommand ? c === '(' : nested && c === '$' && text[i + 1] === '(') {
      within.push('(');
      if (c === '$') i++;
    } else if (inCommand && c === ')') within.pop();
  }
  return 0;
}
function scanSpans(command, quote) {
  const text = dropHeredocs(command);
  let out = '';
  let from = 0;
  // Once a `$( )` in quotes does not end, the rest is read quote by quote.
  let nested = true;
  SPAN_RE.lastIndex = 0;
  for (let m = SPAN_RE.exec(text); m; m = SPAN_RE.exec(text)) {
    let span = m[0];
    const first = span[0];
    if (first === '"') {
      let end = nested ? spanEnd(text, m.index, true) : 0;
      if (!end) {
        nested = false;
        end = spanEnd(text, m.index, false);
      }
      if (!end) continue;
      span = text.slice(m.index, end);
      SPAN_RE.lastIndex = end;
    }
    out += text.slice(from, m.index);
    from = m.index + span.length;
    if (first === '\\') out += span === '\\\n' ? ' ' : span;
    else if (first === "'" || first === '"') out += quote(span);
    else if (first !== '#') out += first;
  }
  return out + text.slice(from);
}
// The lighter form of gitCommands()'s scrub, for yes/no checks only.
function scrubTextSpans(command) {
  return scanSpans(command, (span) => span[0] + span[0]);
}

// `git switch -c new && git add a && git commit` commits on `new`. These say which branch
// the rest of an `&&` chain is on, and which commands leave it there. `git checkout x` can
// restore a file named x, so of those only a protected name counts.
const NEW_BRANCH_RE =
  /^git\s+(?:switch|checkout)\s+(?:-q\s+)?(?:-[cCbB]|--create|--force-create)\s+([^\s-]\S*)(?:\s+[^\s-]\S*)?$/;
const GO_BRANCH_RE = /^git\s+(switch|checkout)\s+(?:-q\s+)?([^\s-]\S*)$/;
const SAME_BRANCH_RE = /^git\s+(?:add|commit|push|status|diff|log|show|fetch|merge|pull|cherry-pick|rm|mv|restore|tag)(?:\s|$)/;
function branchAfter(command, before, sure) {
  if (SAME_BRANCH_RE.test(command)) return before;
  const plain = command.replace(REDIRECT_RE, '');
  const made = NEW_BRANCH_RE.exec(plain);
  const go = made || GO_BRANCH_RE.exec(plain);
  if (!go) return '';
  const name = sure(unquote(made ? go[1] : go[2]));
  if (!PLAIN_REF.test(name)) return '';
  return made || go[1] === 'switch' || PROTECTED_BRANCHES.has(name) ? name : '';
}

// What can stand in front of a command inside its segment: an opening `(` or `{`,
// a shell keyword, an env assignment, or a program that runs the rest of the line
// (`env`, `timeout 60`, `nice -n 10`). An option's value is skipped with it.
const RUNNER = String.raw`(?:env|sudo|time|command|exec|builtin|nohup|setsid|nice|ionice|stdbuf|timeout)\s`;
const LEAD =
  String.raw`(?:[({!]\s*|(?:if|then|elif|else|while|until|do)(?:\s+|$)|[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|[^\s"'])*\s+|` +
  RUNNER + String.raw`\s*(?:-\S+\s+(?:(?!-|\S*git\s|[A-Za-z_]\w*=|` + RUNNER + String.raw`)\S+\s+)?)*(?:[0-9][0-9.]*[smhd]?\s+)?)`;
const LEADS_RE = new RegExp('^' + LEAD + '+');
// A `case` pattern (`in a|b)`, `;; *)`) or the head of a function (`f() {`): the places a
// command starts that are not the start of a segment.
const BODY_START =
  String.raw`(?:(?:\bcase\s+\S+\s+in\b|;;&?|;&)\s*(?:\(\s*)?[^\s()|;]+(?:\s*\|\s*[^\s()|;]+)*\s*\)\s*|` +
  String.raw`(?:^|[;&|\n({]|\b(?:then|do|else)\s)[ \t]*(?:function\s+[\w.:-]+(?:\s*\(\s*\))?|[\w.:-]+\s*\(\s*\))\s*(?=[({]))`;
const BODY_START_RE = new RegExp(BODY_START, 'g');

// LEAD* step by step. As one pattern it reads the same words again from every place a
// command can start.
const LEAD_OPEN_RE = /[({!]\s*/y;
const LEAD_WORD_RE = /(?:if|then|elif|else|while|until|do)(?:\s+|$)/y;
const LEAD_NAME_RE = /[A-Za-z_]\w*=/y;
// A part of an assigned value. A separator ends one, because a later start may follow it.
const LEAD_VALUE_RE = /"[^"]*"|'[^']*'|[^\s"';&|]*[;&|]|[^\s"';&|]+/y;
const LEAD_SPACE_RE = /\s+/y;
const LEAD_RUNNER_RE = new RegExp(RUNNER + String.raw`\s*`, 'y');
const LEAD_OPTION_RE = /-\S+\s+/y;
const LEAD_OPTION_VALUE_RE = new RegExp(String.raw`(?!-|\S*git\s|[A-Za-z_]\w*=|` + RUNNER + String.raw`)\S+\s+`, 'y');
const LEAD_COUNT_RE = /[0-9][0-9.]*[smhd]?\s+/y;
// Where the sticky pattern `re` ends when it matches at `at`, or -1.
const endAt = (re, text, at) => {
  re.lastIndex = at;
  return re.test(text) ? re.lastIndex : -1;
};
// A search for the place where LEAD* from a start stops and `accept` takes what follows:
// the one the pattern would find first, or -1. A place that led nowhere is not walked
// again, so all the starts given to one search read the text once between them.
function leadSearch(text, accept) {
  const walked = new Set();
  // From each place in a value: where the text goes on after it and its spaces, or -1.
  const pastValues = new Map();
  // The last part a value started in: from every place in it the part ends alike.
  let partFrom = 0;
  let partTo = 0;
  const pastValue = (from) => {
    if (from < partFrom || from >= partTo) {
      partFrom = from;
      partTo = /["']/.test(text.charAt(from)) ? from : endAt(LEAD_VALUE_RE, text, from);
    }
    const passed = [];
    let at = from;
    if (from < partTo) {
      passed.push(from);
      at = partTo;
    }
    while (at !== -1 && !pastValues.has(at)) {
      passed.push(at);
      at = endAt(LEAD_VALUE_RE, text, at);
    }
    const past = at === -1 ? endAt(LEAD_SPACE_RE, text, passed[passed.length - 1]) : pastValues.get(at) || -1;
    for (const place of passed) pastValues.set(place, past);
    return past;
  };
  return (start) => {
    // A step is its place times three, plus what may stand there: 0 a LEAD, 1 an option
    // of a runner too, 2 the end of the run. The last one pushed is tried first.
    const todo = [start * 3];
    const next = (at, what) => {
      if (at !== -1) todo.push(at * 3 + what);
    };
    while (todo.length) {
      const step = todo.pop() || 0;
      const what = step % 3;
      const at = (step - what) / 3;
      if (what === 2) {
        if (accept(at)) return at;
        continue;
      }
      if (walked.has(step)) continue;
      walked.add(step);
      if (what === 1) {
        next(at, 0);
        next(endAt(LEAD_COUNT_RE, text, at), 0);
        const option = endAt(LEAD_OPTION_RE, text, at);
        if (option === -1) continue;
        next(option, 1);
        next(endAt(LEAD_OPTION_VALUE_RE, text, option), 1);
        continue;
      }
      next(at, 2);
      next(endAt(LEAD_OPEN_RE, text, at), 0);
      next(endAt(LEAD_WORD_RE, text, at), 0);
      next(endAt(LEAD_RUNNER_RE, text, at), 1);
      const value = endAt(LEAD_NAME_RE, text, at);
      if (value !== -1) next(pastValue(value), 0);
    }
    return -1;
  };
}
// For each place in a word (a match of `words`, a /g pattern) that ends in `git` and a space: where that
// `git` starts. With `pastFolder`, only from `git` itself or past a folder (`/usr/bin/git`).
function gitWords(text, words, pastFolder) {
  const gits = new Map();
  words.lastIndex = 0;
  for (let word = words.exec(text); word; word = words.exec(text)) {
    const git = word.index + word[0].length - 3;
    if (!word[0].endsWith('git') || !/\s/.test(text.charAt(git + 3))) continue;
    gits.set(git, git);
    if (pastFolder && text.charAt(git - 1) !== '/') continue;
    for (let at = word.index; at < git; at++) gits.set(at, git);
  }
  return gits;
}
// The git command that comes first in each `case` arm and function body.
const GIT_TEXT_RE = /git\s(?:[^;&|\n]|[<>]&|&>)*/y;
function bodyCommands(text) {
  const found = [];
  BODY_START_RE.lastIndex = 0;
  let body = BODY_START_RE.exec(text);
  if (!body) return found;
  const gits = gitWords(text, /[^\s;&|()]+/g, true);
  const search = leadSearch(text, (at) => gits.has(at));
  for (; body; body = BODY_START_RE.exec(text)) {
    const stop = search(body.index + body[0].length);
    if (stop === -1) {
      BODY_START_RE.lastIndex = body.index + 1;
      continue;
    }
    const git = gits.get(stop) || 0;
    const end = endAt(GIT_TEXT_RE, text, git);
    found.push(text.slice(git, end));
    BODY_START_RE.lastIndex = end;
  }
  return found;
}

// An ALLOW_* escape counts only as a real environment variable or as an env
// assignment leading a segment (the shape stripEnv() removes) — or `export`ed
// as its own statement earlier in the command, which persists into every
// later segment — matched on the scrubbed text. A raw substring test let the
// token inside a commit body, a heredoc or a trailing `# comment` disarm
// rules 2b, 3 and the history-loss rules (reproduced 2026-09-02, dotfiles#840).
// Rule 5 shipped this shape first; every legitimate spelling found in 60 days
// of transcripts (leading, after `;` / `&&`, on its own line, `export`ed) still
// matches.
// Segments start as gitCommands() splits them: at the start of the string, after a shell
// operator or after a bare newline (multi-line Bash-tool scripts are the common shape).
const SEG_START_RE = /(?:[;&|\n]|^)\s*/g;
const EXPORT_RE = /export\s+/y;
function assignsFirst(text, name) {
  if (!text.includes(name + '=1')) return false;
  const named = new RegExp(name + String.raw`=1(?:\s+|$)`, 'y');
  const inSegment = leadSearch(text, (at) => endAt(named, text, at) !== -1);
  for (const m of text.matchAll(SEG_START_RE)) {
    const start = m.index + m[0].length;
    if (inSegment(start) !== -1) return true;
    const exported = endAt(EXPORT_RE, text, start);
    if (exported !== -1 && inSegment(exported) !== -1) return true;
  }
  // In a `case` arm or a function body it counts where a git command follows it.
  const gits = gitWords(text, /\S+/g, false);
  const beforeGit = leadSearch(text, (at) => gits.has(at));
  const inBody = leadSearch(text, (at) => {
    const after = endAt(named, text, at);
    return after !== -1 && beforeGit(after) !== -1;
  });
  BODY_START_RE.lastIndex = 0;
  for (let m = BODY_START_RE.exec(text); m; m = BODY_START_RE.exec(text)) {
    if (inBody(m.index + m[0].length) !== -1) return true;
    BODY_START_RE.lastIndex = m.index + 1;
  }
  return false;
}

// gh segments that carry PR or issue text: rule 5's attribution check covers
// these too, because `attribution.pr: ""` only governs what Claude Code appends
// itself and two skill templates plus a plugin command put the byline in a
// `--body` (dotfiles#840). `gh api` with a `body=` field is the generic form of
// the same write. `--body-file` / `-F` contents are out of reach by design.
const GH_WRITE = String.raw`gh\s+(?:pr\s+(?:create|comment|edit|merge|review)|issue\s+(?:create|comment|edit)|api\b)`;
const GH_WRITE_RE = new RegExp(GH_WRITE, 'y');
const NAMES_GH_WRITE_RE = new RegExp(GH_WRITE);
const GH_FIELD_RE = /(?:-f|-F|--field|--raw-field)\s+["']?body=/g;
// One pass over the words and newlines. `open` says a command may start at the next
// word: at a segment start, or after env assignments that lead one.
function writesGhText(text) {
  if (!NAMES_GH_WRITE_RE.test(text)) return false;
  const fields = [];
  for (const m of text.matchAll(GH_FIELD_RE)) fields.push(m.index);
  let field = 0;
  let line = -1;
  let open = true;
  for (const m of text.matchAll(/\n|\S+/g)) {
    const word = m[0];
    if (word === '\n') {
      open = true;
      continue;
    }
    if ((open && word === 'gh') || /[;&|]gh$/.test(word)) {
      GH_WRITE_RE.lastIndex = m.index + word.length - 2;
      const write = GH_WRITE_RE.exec(text);
      if (write) {
        if (!write[0].endsWith('api')) return true;
        // `gh api` writes where a body field starts later on the same line.
        const from = GH_WRITE_RE.lastIndex;
        if (line < from) {
          line = text.indexOf('\n', from);
          if (line === -1) line = text.length;
        }
        while (field < fields.length && fields[field] < from) field++;
        if (field < fields.length && fields[field] < line) return true;
      }
    }
    open = /[;&|]$/.test(word) || (open && /^[A-Za-z_]\w*=/.test(word)) || /[;&|][A-Za-z_]\w*=/.test(word);
  }
  return false;
}

// `git config` writes (and inline `git -c ...`) that install code execution or
// persistence. core.hooksPath / core.fsmonitor point git at a program that runs
// on the next ordinary git op; a `!`-prefixed alias runs a shell command. These
// are an arbitrary-exec vector, not a normal config write. Returns {key,why} or
// null. Reads (--get/--list/--get-regexp, or a bare key with no value) pass.
const CONFIG_EXEC_KEYS = [
  {
    key: 'core.hooksPath',
    re: /(?:^|\s)core\.hooksPath(?:=|\s+(?!-)\S)/i,
    why: 'points git at a hooks dir whose scripts run on the next git operation',
  },
  {
    key: 'core.fsmonitor',
    re: /(?:^|\s)core\.fsmonitor(?:=|\s+(?!-)\S)/i,
    why: 'runs an arbitrary program on git status/index reads',
  },
];
function gitConfigExec(cmd) {
  // Inline one-shot form: `git -c core.hooksPath=... <subcmd>` (any subcommand).
  const inline = INLINE_CONFIG_EXEC_RE.exec(cmd);
  if (inline) {
    const k = inline[1].toLowerCase() === 'core.hookspath' ? 'core.hooksPath' : 'core.fsmonitor';
    return { key: k, why: 'inline `-c ' + k + '=` runs arbitrary code for this git invocation' };
  }
  // Persistent form: `git [-C dir] config [scope flags] KEY VALUE`.
  if (!isSub(parseGit(cmd), String.raw`config\b`)) return null;
  if (/(?:^|\s)(?:--get(?:-all|-regexp|-urlmatch)?|--list|-l|--name-only)\b/.test(cmd)) return null; // read
  for (const { key, re, why } of CONFIG_EXEC_KEYS) {
    // key followed by a value (=val, or a token that isn't another flag)
    if (re.test(cmd)) return { key, why };
  }
  // Shell alias: `git config alias.x '!cmd'` — only the `!`-exec form is dangerous.
  if (/(?:^|\s)alias\.[\w.-]+(?:=|\s)/i.test(cmd) && /!/.test(cmd)) {
    return { key: 'alias.*', why: 'a `!`-prefixed git alias runs a shell command every time that alias is used' };
  }
  return null;
}

// Strip leading `VAR=value` env assignments so guards can't be bypassed by
// prefixing a command with environment variables (e.g. `GIT_PAGER=cat git ...`).
function stripEnv(cmd) {
  return cmd.replace(
    /^(?:[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|\S*)\s+)+/,
    ''
  );
}

function unquote(value) {
  return value.replace(/^['"]|['"]$/g, '');
}

const QUOTED_OPTION_RE = /^--?[A-Za-z][A-Za-z-]*$/;

// Return actual git command segments, not arbitrary prose containing "git".
// Bash tool calls commonly chain `cd repo && git ...`; guards inspect each real
// command boundary and carry a preceding `cd` into branch/rebase checks.
//
// Heredoc bodies and quoted strings are scrubbed first so embedded text (commit
// messages, `echo` args, doc heredocs that mention git commands) is never
// mis-read as a command to block. This deliberately also blinds the guard to
// `sh -c "git ..."` obfuscation: distinguishing quoted-code from quoted-data
// needs a real shell parser, and this is an accident-prevention guardrail, not
// a laundering boundary (see HARNESS.md "guardrail, not a jail"). A git command
// inside `$( )`, or one that `xargs` or `find -exec` starts, is not seen either.
//
// Quoted spans collapse to INDEXED placeholders rather than empty quotes, and
// each hit carries an `expand` function that (a) restores quoted content and
// (b) substitutes $VAR/${VAR} from same-command assignments. Path-extraction
// sites (cd targets, `-C` args) call it so `wt=/x; git -C "$wt" commit` is
// attributed to /x rather than silently falling back to the session cwd —
// which both denied innocent worktree commits when the launch checkout sat on
// main (145+/wk papercut) AND allowed `git -C "<main checkout>" commit` from a
// feature cwd (the same one-line bug in both directions, fixed 2026-08-07).
// Restored content is only ever treated as a PATH STRING, never re-parsed as
// commands, so the prose immunity above is preserved. A path that still holds
// an unexpandable `$VAR` resolves to '' = "repo unknowable", and branch
// checks stay silent exactly like the existing not-a-git-repo posture. The
// unknown folder is the empty string and never null: the compiled build types
// a segment's folder as a string and throws when one with a null folder is
// added to the list, and run() turns a throw into a pass-through, so
// `cd "$DIR" && git reset --hard` passed the compiled hook.
function gitCommands(command, baseCwd = process.cwd()) {
  const quoted = [];
  const scrub = scanSpans(command, (span) => {
    const text = span.slice(1, -1);
    // A quoted option (`"--hard"`) is the option: it stays readable.
    if (QUOTED_OPTION_RE.test(text)) return text;
    // Collapsed to an indexed placeholder: it keeps the token shape and drops the
    // content from command-shape matching; \x01 never appears in real input.
    quoted.push(text);
    return span[0] + '\x01' + (quoted.length - 1) + span[0];
  })
    // `>|` is a redirect (write even under noclobber), not a pipe: left as it
    // is, the split below cuts the command there and loses the redirect target.
    .replace(/>\|/g, '>')
    // A single `&` ends a command as `;` does. `2>&1` and `&>log` are redirects.
    .replace(/([^<>&])&(?![&>])/g, '$1;');

  const restoreQuoted = (s) =>
    s.replace(/\x01(\d+)/g, (_, i) => (quoted[+i] !== undefined ? quoted[+i] : ''));

  // Same-command `VAR=value` assignments, harvested from the SCRUBBED text so
  // an assignment-shaped string inside quoted prose is invisible here.
  const vars = Object.create(null);
  // The space after a separator stays on its line: a later newline is a separator too.
  for (const m of scrub.matchAll(/(?:^|[;&|\n][^\S\n]*)([A-Za-z_]\w*)=("[^"]*"|'[^']*'|[^\s;&|]+)/g)) {
    vars[m[1]] = restoreQuoted(unquote(m[2]));
  }
  const expand = (s) => {
    const out = restoreQuoted(s).replace(/\$\{?([A-Za-z_]\w*)\}?/g, (all, name) =>
      name in vars ? vars[name] : all
    );
    return out;
  };
  // For a branch name: a variable the command sets twice, or in a loop or a `read`, may not
  // hold the value found above, so it stays unread.
  // How often each word stands in the command other than as `$word`, counted once.
  const named = new Map();
  let counted = false;
  const sure = (s) => {
    const names = restoreQuoted(s).match(/\$\{?[A-Za-z_]\w*/g) || [];
    if (names.length && !counted) {
      counted = true;
      for (const found of scrub.match(/(?:^|[^\w${-])\w+/g) || []) {
        const word = found.replace(/^\W/, '');
        named.set(word, named.has(word) ? named.get(word) + 1 : 1);
      }
    }
    const once = (n) => named.get(n.replace(/^\$\{?/, '')) === 1;
    return names.every(once) ? expand(s) : restoreQuoted(s);
  };

  const hits = [];
  // A place the command stands in: a folder ('' for unknown) and the `cd` targets since, joined.
  // They are resolved once a rule asks for the place, or a further `cd` makes them too long: each
  // place that is asked for reads them again, and each time they are resolved the folder is read.
  // normalize() first, because on a long folder each `a/..` costs resolve() a copy of it.
  const place = (base, steps) => ({ base, steps, folder: steps ? '' : base });
  const resolved = (base, steps) => path.resolve(base, path.normalize(steps));
  const folderOf = (at) => {
    if (!at.folder && at.base) at.folder = resolved(at.base, at.steps);
    return at.folder;
  };
  let here = place(typeof baseCwd === 'string' && baseCwd ? baseCwd : process.cwd(), '');
  // The blocks open at this point and the place each began in. A `cd` in a block is
  // followed to its end and no further: a subshell never moves the shell around it,
  // and a branch may not have run. A plain `{ }` ('group') does move it.
  const blocks = [];
  const began = [];
  const open = (kind) => {
    blocks.push(kind);
    began.push(here);
  };
  const close = (kind) => {
    const last = blocks.length ? blocks[blocks.length - 1] : '';
    if (last !== kind && !(kind === '{' && last === 'group')) return;
    blocks.pop();
    const from = began.pop();
    if (from && last !== 'group') here = from;
  };
  // The branch an `&&` chain has put itself on, '' when it has not said. It is a string
  // for the same reason the folder is.
  let branch = '';
  // Even entries are segments, odd ones what separates them. An operator takes the
  // newlines around it. The space before a separator is left to the segment's trim(): a
  // pattern that starts with `\s*` reads a long run of blanks again from each of them.
  const parts = scrub.split(/((?:\n\s*)?(?:&&|\|\||;|\|)|\n)\s*/);
  for (let i = 1; i < parts.length; i += 2) parts[i] = parts[i].trim() || '\n';
  for (let i = 0; i < parts.length; i += 2) {
    const segment = parts[i].trim();
    // Past a `;` or a new line a failed switch goes unnoticed. That can put a commit on
    // main by accident, so only a switch to main is still believed there.
    if (i > 0 && parts[i - 1] !== '&&' && !(PROTECTED_BRANCHES.has(branch) && /^[;\n]$/.test(parts[i - 1]))) branch = '';
    if (/^(?:fi|done)\b/.test(segment)) close('then');
    if (/^esac\b/.test(segment)) close('case');
    if (segment.startsWith('}')) close('{');
    const lead = LEADS_RE.exec(segment);
    let led = lead ? segment.slice(lead[0].length) : segment;
    // Parentheses this segment leaves open (below zero: closes).
    let depth = segment.split('(').length - segment.split(')').length;
    // An assignment is no keyword. Its words are told apart before the keywords are
    // looked for: one pattern for both rescans a long word from each of its places.
    const words = [];
    for (const run of lead ? lead[0].match(/\S+/g) || [] : []) {
      if (run.indexOf('=', 1) !== -1) continue;
      for (const word of run.match(/[({]|[a-z]+/g) || []) words.push(word);
    }
    for (const word of words) {
      if (word === 'else' || word === 'elif') close('then');
      if (word === 'then' || word === 'do' || word === 'else') open('then');
      if (word === '{') open(i > 0 && /^(?:&&|\|\|)$/.test(parts[i - 1]) ? '{' : 'group');
      if (word === '(') {
        open('(');
        depth--;
      }
    }
    for (; depth > 0; depth--) open('(');
    // The `)` after a pattern closes nothing.
    if (/^case\s/.test(led)) open('case');
    // A `)` that closes a subshell is not part of its last word.
    let end = led.length;
    for (let n = depth; n < 0 && end > 0 && /[\s)]/.test(led[end - 1]); end--) if (led[end - 1] === ')') n++;
    led = led.slice(0, end).trim();
    const cd = /^cd\s+("[^"]*"|'[^']*'|\S+)$/.exec(led);
    // `/usr/bin/git` is git.
    const bare = led.replace(/^\S*\/git(?=\s)/, 'git');
    if (cd) {
      const target = expand(unquote(cd[1]));
      if (target && !target.includes('$')) {
        const steps = here.steps && !path.isAbsolute(target) ? here.steps + '/' + target : target;
        if (!here.base) here = place(path.isAbsolute(target) ? target : '', '');
        else if (steps.length > 256 + here.base.length / 16) here = place(resolved(here.base, steps), '');
        else here = place(here.base, steps);
      } else {
        // Unresolvable cd target: everything after it runs somewhere we cannot
        // name. Mark unknown rather than mis-attributing the session cwd.
        here = place('', '');
      }
    } else if (/^git\s/.test(bare)) {
      const onBranch = led === segment && SAME_BRANCH_RE.test(bare) ? branch : '';
      const at = here;
      hits.push({ git: parseGit(bare), folder: () => folderOf(at), branch: onBranch, expand, sure });
    }
    // After `a || git switch x` the switch may not have run.
    const ran = led === segment && !blocks.length && parts[i - 1] !== '||' && parts[i - 1] !== '|';
    branch = ran ? branchAfter(bare, branch, sure) : '';
    for (; depth < 0; depth++) close('(');
  }
  // The first command of a `case` arm or a function body. Where a `cd` stands anywhere
  // in the command its folder is not known here, which leaves the branch rules quiet.
  const bodyFolder = /\bcd\s/.test(scrub) ? '' : baseCwd || process.cwd();
  for (const body of bodyCommands(scrub)) {
    let end = body.length;
    while (end > 0 && /[\s)}]/.test(body[end - 1])) end--;
    hits.push({ git: parseGit(body.slice(0, end)), folder: () => bodyFolder, branch: '', expand, sure });
  }
  return hits;
}

// Extract the `-C <dir>` target from a git command, else the command segment's
// cwd. Returns null or '' when the repo is unknowable (unexpandable variable in
// the path, or a relative -C under an already-unknown segment cwd) — callers
// must treat either as "cannot attribute", not as the session cwd.
function extractCwd(git, fallbackCwd = process.cwd(), expand = (s) => s) {
  // `-C` may sit after other global options (`git -c x=y -C dir commit`).
  const m = dashC(git);
  if (!m) return fallbackCwd;
  const target = expand(unquote(m[1]));
  if (!target || target.includes('$')) return null;
  if (path.isAbsolute(target)) return target;
  if (!fallbackCwd) return null;
  return path.resolve(fallbackCwd, target);
}

// Is a rebase in progress in the repo at `cwd`? (recovery commands are OK then)
function rebaseInProgress(cwd) {
  if (!cwd) return false;
  try {
    const gitDir = execFileSync('git', ['rev-parse', '--git-dir'], {
      encoding: 'utf8',
      timeout: 3000,
      stdio: ['pipe', 'pipe', 'pipe'],
      cwd,
    }).trim();
    const abs = path.isAbsolute(gitDir) ? gitDir : path.join(cwd, gitDir);
    return (
      fs.existsSync(path.join(abs, 'rebase-merge')) ||
      fs.existsSync(path.join(abs, 'rebase-apply'))
    );
  } catch {
    return false;
  }
}

/**
 * @param {string} rawInput - JSON string from Claude Code stdin
 * @returns {string} JSON response or pass-through
 */
function run(rawInput, ctx) {
  try {
    const input = ctx ? ctx.input : JSON.parse(rawInput);
    const command = input && input.tool_input?.command;

    if (typeof command !== 'string') return rawInput;

    const hasGit = command.includes('git');
    const hasGh = command.includes('gh');
    if (!hasGit && !hasGh && !(command.includes('=') && INLINE_CONFIG_EXEC_RE.test(command))) {
      return rawInput;
    }

    // Attribute any deny below to a papercut record. A PreToolUse denial reaches
    // no post-hook, so this is the only place a guard block can be counted.
    // Never throws; enforcement does not depend on it.
    setDenyContext({
      guard: 'git-guard',
      cwd: input.cwd,
      sessionId: input.session_id,
      agentId: input.agent_id,
      tool: input.tool_name || 'Bash',
      command,
    });

    const trimmed = command.trim();
    let scrubbed = null;
    const getScrubbed = () => {
      if (scrubbed === null) scrubbed = scrubTextSpans(trimmed);
      return scrubbed;
    };
    // Scrubbing never joins two pieces of a name, so a command without it needs no scrub.
    // Its answer holds for the whole command, however many segments ask.
    const escapes = new Map();
    const escapeLeads = (name) => {
      if (!escapes.has(name)) {
        escapes.set(name, process.env[name] === '1' || (command.includes(name) && assignsFirst(getScrubbed(), name)));
      }
      return escapes.get(name) === true;
    };

    // 2b. Block: `git config` exec/persistence vectors (hooksPath, fsmonitor,
    //     `!`-alias, inline `-c`). Runs on the RAW command, not the scrubbed
    //     split: a `!`-alias VALUE is legitimately quoted, so scrubbing quotes
    //     would blind this check. Escape: ALLOW_GIT_CONFIG_EXEC=1.
    const configHit = gitConfigExec(stripEnv(trimmed));
    if (configHit && !escapeLeads('ALLOW_GIT_CONFIG_EXEC')) {
      return deny(
        'Blocked: `git config ' + configHit.key + '`, ' + configHit.why +
          '. This is an arbitrary-code-execution / persistence vector, not a normal config write. ' +
          'If genuinely intended, prefix the command with ALLOW_GIT_CONFIG_EXEC=1.'
      );
    }

    const inputCwd = typeof input.cwd === 'string' && input.cwd ? input.cwd : process.cwd();
    const hits = hasGit ? gitCommands(trimmed, inputCwd) : [];

    // 5. Block: an AI attribution trailer written INTO the commit message. Runs
    //    on the RAW command like 2b, because heredoc bodies — where the trailer
    //    lives — are scrubbed before the segment split; the segment split only
    //    proves a real `git commit` / `git merge -m` is present. Escape:
    //    ALLOW_AI_TRAILER=1 — recognised only as an env assignment leading a
    //    segment (the shape stripEnv() removes), and only on the scrubbed text,
    //    so the token inside the very message this rule inspects cannot disarm
    //    it. Precedence: this deny fires before the per-segment rules, so a
    //    trailer commit on main reports the trailer first and the main-branch
    //    doctrine once the trailer is gone — lossy by design, never permissive.
    const carriesMessage =
      hits.some((h) => isSub(h.git, String.raw`(?:commit|merge)\b`)) ||
      (hasGh && writesGhText(getScrubbed()));
    if (carriesMessage) {
      const trailer = aiAttributionTrailer(command);
      if (trailer && !escapeLeads('ALLOW_AI_TRAILER')) {
        return deny(
          'Blocked: commit or PR text carries an AI attribution trailer (`' + trailer + '`). ' +
            'Harness policy keeps attribution off (settings attribution.commit and attribution.pr are ""), so this ' +
            'came from the prompt or an instruction template, not from Claude Code. Re-run without the ' +
            'attribution lines. If it is genuinely wanted, prefix the command with ALLOW_AI_TRAILER=1.'
        );
      }
    }


    // Why a segment was allowed: a recovery command mid-rebase (2, below), or
    // ALLOW_MAIN_COMMIT=1 (3). The answer waits until every later segment has
    // been checked, so the second half of `git checkout -- a.txt && git reset --hard`
    // or of `ALLOW_MAIN_COMMIT=1 git push origin main && git prune` is still refused.
    let allowed = '';
    const escapedDestructive = hits.length > 0 && escapeLeads('ALLOW_DESTRUCTIVE_GIT');

    for (const { git: parsed, folder, branch: chainBranch, expand, sure } of hits) {
      // 1. Block: git add . / git add -A / git add --all (-C-aware). The deny
      // names the actual changed files (capped) so the very next command can be
      // the fix, and points at `git add -u`, which stages tracked modifications
      // and deletions without sweeping in untracked junk — the safe form of
      // what `git add .` is usually reaching for. This rule alone was 145 of
      // 518 weekly guard denials (2026-08) purely on message actionability.
      if (isDangerousAdd(parsed)) {
        let hint = '';
        try {
          const segmentCwd = folder();
          const addCwd =
            extractCwd(parsed, segmentCwd, expand) || segmentCwd || inputCwd;
          // --no-optional-locks: a hint killed at its 3 s timeout mid-status must not
          // leave a partial index.lock behind (dotfiles#1590).
          const files = execFileSync('git', ['--no-optional-locks', 'status', '--porcelain'], {
            encoding: 'utf8',
            timeout: 3000,
            stdio: ['pipe', 'pipe', 'pipe'],
            cwd: addCwd,
          })
            // No trim(): a first line of ` M path` would lose its leading space, and
            // slice(3) below would then drop the path's first letter.
            .split('\n')
            .filter(Boolean)
            .map((l) => {
              const p = l.slice(3).replace(/^"|"$/g, '');
              const arrow = p.lastIndexOf(' -> ');
              return arrow === -1 ? p : p.slice(arrow + 4);
            })
            .filter((f) => f && !f.endsWith('/'));
          if (files.length) {
            hint =
              ' In this repo right now that is: `git add ' +
              files.slice(0, 8).join(' ') +
              (files.length > 8 ? '` (+' + (files.length - 8) + ' more)' : '`') +
              '.';
          }
        } catch {
          // status unavailable -- generic message still stands
        }
        return deny(
          'Use specific file paths instead of `git add .` to avoid staging worktrees, secrets, and unrelated files. ' +
            'For already-tracked files, `git add -u` stages modifications and deletions without touching untracked files.' +
            hint
        );
      }

      // 2. Block: destructive git commands that lose work/history.
      for (const rule of DESTRUCTIVE_GIT) {
        if (escapedDestructive && !rule.permanent) continue;
        if (rule.danger(parsed, expand, folder)) {
          if (rule.recoverable && rebaseInProgress(extractCwd(parsed, folder(), expand))) {
            allowed =
              allowed ||
              'Rebase in progress — allowing `' + rule.label +
                '` as the documented recovery path.';
            break;
          }
          // Some hosts run dcg on the same calls and some do not. It never honours this
          // override, so the text has to be true on both.
          return deny(
            'Blocked: `' + rule.label + '` — ' + rule.why + '. Safer: ' + rule.safe + '. ' +
              (rule.permanent
                ? 'ALLOW_DESTRUCTIVE_GIT=1 does not clear this one, because nothing here can bring all of it back: ask the operator to run it.'
                : 'If the loss is meant and the work is your own, put ALLOW_DESTRUCTIVE_GIT=1 in front of the command; ' +
                  "for anyone else's work, or if dcg then refuses it, ask the operator.")
          );
        }
      }

      // 3. Block: git commit / git push while on main/master.
      const gitMutation = gitSub(parsed, String.raw`(commit|push)\b`);
      if (!gitMutation) continue;

      // 3a. Block: a push whose DESTINATION refspec is a protected branch, even
      // when the checked-out branch is innocent. The current-branch check in (3)
      // cannot see these -- `git push origin HEAD:main` from a feature branch
      // writes main while `git branch --show-current` reports the feature branch.
      // Covers: HEAD:main, HEAD:refs/heads/main, :main (delete), feature:master,
      // `--delete origin main`, and a bare `git push origin main` from elsewhere.
      if (gitMutation[1] === 'push') {
        // pushTokens[0] is the remote; everything after it is a refspec.
        const pushTokens = pushArgTokens(parsed) || [];
        for (const spec of pushTokens.slice(1)) {
          const dest = pushDest(expand(spec));
          if (PROTECTED_BRANCHES.has(dest)) {
            if (escapeLeads('ALLOW_MAIN_COMMIT')) {
              allowed = allowed || 'ALLOW_MAIN_COMMIT=1 set — proceeding with push to ' + dest + '.';
              break;
            }
            return deny(
              'Blocked: git push targeting ' + dest + ' via refspec `' + expand(spec) + '`. ' +
                'Doctrine: never push directly to main/master — work in a worktree/branch ' +
                'and ship via PR. If this is genuinely intended, prefix the command ' +
                'with ALLOW_MAIN_COMMIT=1.'
            );
          }
        }
      }

      // A push that names its branches writes those and not the current one; 3a has
      // judged each. A bare push goes where git's settings send it.
      let dests = gitMutation[1] === 'push' ? namedPushDests(parsed.text, sure) : ['HEAD'];

      try {
        const cwd = extractCwd(parsed, folder(), expand);
        // Repo unknowable (unexpandable $VAR in cd/-C): cannot attribute a
        // branch, so stay silent — same posture as the not-a-repo catch below.
        // Never guess the session cwd here: that exact guess produced both
        // false "commit on main" denies and false allows (2026-08-07).
        if (!cwd) continue;
        const git = (args) =>
          execFileSync('git', args, { encoding: 'utf8', timeout: 3000, stdio: ['pipe', 'pipe', 'pipe'], cwd }).trim();
        if (dests && !dests.includes('HEAD')) {
          // Two settings send a branch pushed by name somewhere else, main included. With
          // neither set git exits 1, and the catch below lets the push through.
          if (!/^(?:push\.default (?:upstream|tracking)$|remote\.)/im.test(git(['config', '--get-regexp', '^(push\\.default|remote\\..*\\.push)$']))) continue;
          dests = null;
        }
        const branch =
          ((dests || PROTECTED_BRANCHES.has(chainBranch)) && chainBranch) || git(['branch', '--show-current']);

        if (PROTECTED_BRANCHES.has(branch.toLowerCase())) {
          if (escapeLeads('ALLOW_MAIN_COMMIT')) {
            allowed =
              allowed || 'ALLOW_MAIN_COMMIT=1 set — proceeding with git ' + gitMutation[1] + ' on ' + branch + '.';
            continue;
          }
          return deny(
            'Blocked: git ' + gitMutation[1] + ' on ' + branch + '. Doctrine: never commit or push ' +
              'directly to main/master — work in a worktree/branch and ship via PR. ' +
              'If this is genuinely intended, prefix the command with ALLOW_MAIN_COMMIT=1.'
          );
        }
      } catch {
        // Not in a git repo or git not available -- allow silently
      }
    }

    if (allowed) return allow(allowed);
  } catch {
    // Invalid JSON -- pass through
  }

  return rawInput;
}

// Standalone entry point (backwards-compatible)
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
