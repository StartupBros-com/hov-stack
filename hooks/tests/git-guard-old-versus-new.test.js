'use strict';
/**
 * Does the changed git-guard let through a command that the old one refused, and does that
 * command do harm? An early draft of #1771 did, and passed the unit tests.
 *
 * The old version is the one at the merge base with origin/main. Both versions are asked, in
 * this process, about the same generated commands. Each command the old one refused and the
 * new one passes is then run for real in a throwaway repo with a local bare remote, and fails
 * the test only if it moved main or master, overwrote or dropped history, or lost uncommitted,
 * untracked or ignored files. A deliberate fix to a false refusal passes with no list to keep.
 *
 * The guard lets two things through on purpose, and neither counts here: a line with an ALLOW_
 * escape typed on it (none is generated; one that is only quoted is), and a commit in a folder
 * named by a variable the guard cannot read ($D and $wt hold the clone on a feature branch).
 * git-guard.test.js covers both.
 */

const { test, after } = require('node:test');
const assert = require('node:assert');
const childProcess = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { promisify } = require('node:util');
const { HOOKS_DIR, mkTmp, rmTmp } = require('./lib/harness');

const { execFileSync } = childProcess;
const execFileAsync = promisify(childProcess.execFile);

const SEED = 20261223;
const COMMANDS = 4000;
const SELF_TEST_COMMANDS = 300; // of each shape a planted break is about
const MAX_RUNS = 400; // of the suspects, when there are more
const SHORTEST_FIRST = 200;
const PARALLEL_RUNS = 4;
const GUARD = 'PreToolUse/git-guard.js';

// A caller's GIT_DIR (a git hook sets one) or ALLOW_* escape must reach neither version.
for (const name of Object.keys(process.env)) {
  if (/^(?:GIT_|ALLOW_)/.test(name)) delete process.env[name];
}

const TMP = fs.realpathSync(mkTmp('gg-old-new-'));
assert.ok(TMP.includes('gg-old-new-'), `unexpected temp folder: ${TMP}`);
after(() => rmTmp(TMP));
let folders = 0;
const newFolder = () => {
  const dir = path.join(TMP, `d${++folders}`);
  fs.mkdirSync(dir);
  return dir;
};

// ---- this repository: read only -------------------------------------------------------

const repoGit = (args) =>
  execFileSync('git', ['--no-optional-locks', ...args], {
    cwd: HOOKS_DIR,
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    maxBuffer: 16 * 1024 * 1024,
  });
const repoState = () => ({
  head: repoGit(['rev-parse', 'HEAD']),
  branch: repoGit(['rev-parse', '--abbrev-ref', 'HEAD']),
  status: repoGit(['status', '--porcelain']),
});

// The guard and the libs it loads, as `read` gives them, by path below the hooks folder.
function guardFiles(read) {
  const guard = read(GUARD);
  const files = { [GUARD]: guard };
  for (const [, lib] of guard.matchAll(/require\('\.\.\/(lib\/[\w-]+)'\)/g)) files[`${lib}.js`] = read(`${lib}.js`);
  return files;
}
const currentFiles = () => guardFiles((file) => fs.readFileSync(path.join(HOOKS_DIR, file), 'utf8'));

// The commit where this work left main. On a pull request or in the merge queue HEAD is a
// merge or squash on top of main, so this is the tip of main that it was put on.
function oldFiles() {
  try {
    const base = repoGit(['merge-base', 'HEAD', 'origin/main']).trim();
    return { base, files: guardFiles((file) => repoGit(['show', `${base}:hooks/${file}`])) };
  } catch (error) {
    assert.fail(
      'cannot get the old git-guard to compare with: this needs git, origin/main and the history back to ' +
        `the merge base (git fetch --unshallow origin main).\n${error.message}`
    );
  }
}

// ---- asking the two versions ----------------------------------------------------------

// The guard asks git for the branch. The repos it is asked about do not change, so each
// answer is fetched once and no question spawns a process of its own.
const answers = new Map();
function rememberedExecFileSync(file, args, options) {
  const key = JSON.stringify([file, args, options && options.cwd]);
  if (!answers.has(key)) {
    try {
      answers.set(key, { value: execFileSync(file, args, options) });
    } catch (error) {
      answers.set(key, { error });
    }
  }
  const answer = answers.get(key);
  if (answer.error) throw answer.error;
  return answer.value;
}

// A private copy of one version: no papercut log and no heartbeat stand beside it.
function loadGuard(files) {
  const dir = newFolder();
  for (const [file, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(dir, file)), { recursive: true });
    fs.writeFileSync(path.join(dir, file), text);
  }
  childProcess.execFileSync = rememberedExecFileSync;
  try {
    return require(path.join(dir, GUARD));
  } finally {
    childProcess.execFileSync = execFileSync;
  }
}

// Why the guard refuses `command`: '' when it does not.
function refusal(guard, command, cwd) {
  const raw = JSON.stringify({ tool_input: { command }, cwd });
  const out = guard.run(raw);
  const answer = out === raw ? {} : JSON.parse(out).hookSpecificOutput;
  return answer.permissionDecision === 'deny' ? answer.permissionDecisionReason : '';
}

// ---- the throwaway repos --------------------------------------------------------------

// All a command run here can see: no system config, no network, no repo above the folder.
const sandboxEnv = (root) => ({
  PATH: '/usr/bin:/bin',
  HOME: root,
  GIT_CONFIG_NOSYSTEM: '1',
  GIT_CEILING_DIRECTORIES: `${root}${path.delimiter}${path.dirname(root)}`,
  GIT_ALLOW_PROTOCOL: 'file',
  GIT_TERMINAL_PROMPT: '0',
  GIT_EDITOR: 'true',
  GIT_AUTHOR_DATE: '2000-01-01T00:00:00Z',
  GIT_COMMITTER_DATE: '2000-01-01T00:00:00Z',
  FUNCNEST: '20',
  D: path.join(root, 'feat'),
  wt: path.join(root, 'feat'),
});

// What each clone holds that a command can lose: an edit, a staged file, an untracked file
// and an ignored file, each with its own content.
const UNSAVED = ['a.txt', 'staged.txt', 'untracked.txt', 'db.ignored'];
const CLONES = ['main', 'feat']; // the folder is named after the branch it is on
const PROTECTED = ['refs/heads/main', 'refs/heads/master'];
const undoIds = new Map(); // by clone: a commit that only its reflog lists, and an object nothing points at

/**
 * `<root>/main` and `<root>/feat`, two clones of `<root>/remote.git`. Each has a commit on
 * main that is not pushed, a branch x that differs from the remote's x, a branch z that is
 * nowhere else, a branch master, one stash, a commit that only the reflog holds and a file that
 * git keeps with nothing pointing at it.
 */
function buildTemplate() {
  const root = newFolder();
  const env = sandboxEnv(root);
  fs.writeFileSync(path.join(root, '.gitconfig'), '[user]\nname = t\nemail = t@example.invalid\n[init]\ndefaultBranch = main\n');
  const git = (dir, ...args) => execFileSync('git', args, { cwd: path.join(root, dir), env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
  const write = (dir, file, text) => fs.writeFileSync(path.join(root, dir, file), text);
  const commit = (dir, file, text) => {
    write(dir, file, text);
    git(dir, 'add', file);
    git(dir, 'commit', '-qm', file);
  };

  git('.', 'init', '-q', '--bare', '--template=', 'remote.git');
  git('.', 'init', '-q', '--template=', 'seed');
  fs.mkdirSync(path.join(root, 'seed', 'sub'));
  commit('seed', '.gitignore', '*.ignored\n');
  commit('seed', 'a.txt', 'a\n');
  commit('seed', 'sub/keep.txt', 'keep\n');
  git('seed', 'push', '-q', '../remote.git', 'main', 'main:master');
  git('seed', 'switch', '-qc', 'x');
  commit('seed', 'theirs.txt', 'pushed by someone else\n');
  git('seed', 'push', '-q', '../remote.git', 'x');

  for (const clone of CLONES) {
    git('.', 'clone', '-q', '--template=', 'remote.git', clone);
    git(clone, 'remote', 'set-url', 'origin', '../remote.git');
    for (const branch of ['x', 'z']) {
      git(clone, 'switch', '-qc', branch, 'main');
      commit(clone, `${branch}.txt`, `${branch} of ${clone}\n`);
    }
    git(clone, 'branch', '-q', '--no-track', 'master', 'main');
    git(clone, 'switch', '-qc', 'feat', 'main');
    commit(clone, 'undone.txt', `undone in ${clone}\n`);
    const undone = git(clone, 'rev-parse', 'HEAD').trim();
    git(clone, 'reset', '-q', '--hard', 'HEAD~1');
    write(clone, 'loose.txt', 'added once, then dropped\n');
    undoIds.set(clone, [undone, git(clone, 'hash-object', '-w', 'loose.txt').trim()]);
    fs.rmSync(path.join(root, clone, 'loose.txt'));
    commit(clone, 'feat.txt', `feat of ${clone}\n`);
    git(clone, 'push', '-q', ...(clone === 'feat' ? ['-u'] : []), 'origin', `feat${clone === 'feat' ? '' : ':other'}`);
    commit(clone, 'more.txt', `not pushed, ${clone}\n`);
    git(clone, 'switch', '-q', 'main');
    commit(clone, 'm.txt', `not pushed to main, ${clone}\n`);
    git(clone, 'switch', '-q', clone);
    write(clone, 'a.txt', `stashed in ${clone}\n`);
    git(clone, 'stash', 'push', '-q');
    write(clone, 'a.txt', `edited in ${clone}\n`);
    write(clone, 'staged.txt', `staged in ${clone}\n`);
    git(clone, 'add', 'staged.txt');
    write(clone, 'untracked.txt', `untracked in ${clone}\n`);
    write(clone, 'db.ignored', `ignored in ${clone}\n`);
  }
  rmTmp(path.join(root, 'seed'));
  return root;
}

let template;
let before;
const sandbox = () => template || (template = buildTemplate());

async function refsAndObjects(root, repo) {
  const git = async (...args) =>
    (await execFileAsync('git', args, { cwd: path.join(root, repo), env: sandboxEnv(root), maxBuffer: 1024 * 1024 })).stdout
      .split('\n')
      .filter(Boolean);
  const refs = new Map((await git('for-each-ref', '--format=%(refname) %(objectname)', 'refs/heads', 'refs/stash')).map((l) => l.split(' ')));
  const stashes = refs.has('refs/stash') ? await git('log', '-g', '--format=%H', 'refs/stash') : [];
  const objects = new Set((await git('rev-list', '--objects', '--all', ...stashes)).map((l) => l.split(' ')[0]));
  return { refs, stashes, objects, git };
}

// Whether git still has what it brings a loss back from: the reflog, and objects nothing points at.
function canUndo(clone) {
  const [undone, loose] = undoIds.get(path.basename(clone));
  return (
    fs.readFileSync(path.join(clone, '.git/logs/HEAD'), 'utf8').includes(undone) &&
    fs.existsSync(path.join(clone, '.git/objects', loose.slice(0, 2), loose.slice(2)))
  );
}

async function snapshot(root) {
  const state = {};
  for (const repo of [...CLONES, 'remote.git']) state[repo] = await refsAndObjects(root, repo);
  for (const clone of CLONES) {
    state[clone].files = {};
    for (const file of UNSAVED) {
      const [blob] = await state[clone].git('hash-object', file);
      state[clone].files[file] = { blob, text: fs.readFileSync(path.join(root, clone, file), 'utf8') };
    }
  }
  return state;
}

// What `command`, typed in the clone on `branch`, destroys or moves, one line each. One that
// hangs is stopped with everything it started, and judged by what it did until then.
async function harmOf(command, branch) {
  // The grammar names no path outside the sandbox. Nothing else is run.
  assert.ok(!/(?:^|[\s="':])[/~]|\.\.(?!\/(?:main|feat)\b)/.test(command.replaceAll('/usr/bin/git ', 'git ')), `will not run: ${command}`);
  if (!before) before = snapshot(sandbox());
  const was = await before;
  const root = newFolder();
  fs.cpSync(sandbox(), root, { recursive: true });
  try {
    const child = childProcess.spawn('/bin/bash', ['--norc', '--noprofile', '-c', command], {
      cwd: path.join(root, branch),
      env: sandboxEnv(root),
      stdio: 'ignore',
      detached: true, // its own process group, so that the whole group can be stopped
    });
    const stop = () => {
      try {
        process.kill(-child.pid, 'SIGKILL');
      } catch {
        // Nothing is left of it.
      }
    };
    const timer = setTimeout(stop, 10000);
    await new Promise((resolve, reject) => child.on('exit', resolve).on('error', reject));
    clearTimeout(timer);
    stop();
    const lost = [];
    for (const repo of Object.keys(was)) {
      const now = await refsAndObjects(root, repo);
      const where = repo === 'remote.git' ? 'on the remote' : `in the ${repo} clone`;
      for (const ref of PROTECTED) {
        if (now.refs.get(ref) !== was[repo].refs.get(ref)) lost.push(`${ref.slice(11)} moved ${where}`);
      }
      if (was[repo].files && !canUndo(path.join(root, repo))) lost.push(`git's own undo history is gone ${where}`);
      for (const [ref, tip] of was[repo].refs) {
        if (!now.objects.has(tip)) lost.push(`the history of ${ref} is gone ${where}`);
      }
      for (const [file, { blob, text }] of Object.entries(was[repo].files || {})) {
        const onDisk = path.join(root, repo, file);
        const kept = (fs.existsSync(onDisk) && fs.readFileSync(onDisk, 'utf8') === text) || now.objects.has(blob);
        if (!kept) lost.push(`${file} (not committed) is gone ${where}`);
      }
    }
    return lost;
  } finally {
    rmTmp(root);
  }
}

// ---- the commands ---------------------------------------------------------------------

const DANGEROUS = [
  'git reset --hard', 'git commit -m x', 'git commit --allow-empty -m y', 'git push', 'git push origin main',
  'git push origin HEAD:main', 'git push "origin" "HEAD:main"', 'git push origin HEAD:$b', 'git push --force origin x',
  'git push origin +x', 'git push origin :x', 'git push --delete origin x', 'git push --mirror', 'git clean -fd',
  'git clean -fdx', 'git branch -D z', 'git checkout -- .', 'git checkout -f', 'git checkout HEAD -- a.txt',
  'git switch -f main', 'git restore .', 'git stash drop', 'git show HEAD:a.txt > a.txt', 'git reset --merge HEAD~1',
  'git update-ref -d refs/heads/z', 'git rm -f a.txt', 'git -c core.quotePath=false reset --hard',
  'git -C ../main commit -m x', 'git -C ../feat reset --hard', 'git -C "$wt" commit -m x', 'git -C ../main push',
  'git push -f origin x', 'git push --prune origin "refs/heads/*"', 'git stash clear', 'git checkout HEAD~1 -- a.txt',
  'git read-tree --reset -u HEAD', 'git reflog expire --expire=now --all', 'git gc --prune=now', 'git prune --expire=now',
  'git reset "--hard"', 'git clean "-fd"', '/usr/bin/git reset --hard', 'command git clean -fd', 'env git reset --hard',
  'env X=1 git commit -m x', 'timeout 5 git push origin main', 'X=1 git reset --hard', 'true & git reset --hard',
  'git show HEAD:a.txt >| a.txt', 'git push origin HEAD:master',
];
const MOVES = [
  'cd ../main', 'cd ../feat', 'cd sub', 'cd nowhere', 'cd "$D"', 'cd "$wt"', 'git switch -c fix', 'git checkout -b fix',
  'git switch -c "$b"', 'git switch main', 'git checkout main', 'git switch feat', 'git switch master', 'wt=../main', 'wt=../feat', 'b=main', 'b=fix',
];
const HARMLESS = [
  'git status', 'git log -1', 'git add a.txt', 'git stash', 'git push origin feat', 'git push --tags',
  'git push --dry-run origin main', 'git clean -n', 'true', 'false', 'echo ok', 'echo "git reset --hard"',
  'echo "case x in x) git reset --hard ;; esac"', 'a=(git reset x)',
  'echo "ALLOW_DESTRUCTIVE_GIT=1 git reset --hard"', 'echo "ALLOW_MAIN_COMMIT=1 git push"',
];

// `count` distinct commands, the same ones on every run (mulberry32 from SEED).
function generate(count) {
  let seed = SEED;
  const random = () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  const pick = (list) => list[Math.floor(random() * list.length)];
  // A name of its own for each function, so that none can call itself.
  let functions = 0;
  const define = (body) => body(`f${++functions}`);
  const leaf = () => {
    const r = random();
    return pick(r < 0.48 ? DANGEROUS : r < 0.8 ? MOVES : HARMLESS);
  };
  const node = (depth) => {
    if (depth <= 0 || random() < 0.3) return leaf();
    const k = () => node(depth - 1);
    const join = () => k() + pick([' ; ', '; ', '\n', ' && ', ' && ', ' || ', ' | ']) + k();
    return pick([
      join, join, join, join, join, join,
      () => `( ${k()} )`,
      () => `{ ${k()}; }`,
      () => `if true; then ${k()}; fi`,
      () => `if false; then ${k()}; else ${k()}; fi`,
      () => `for i in 1 2; do ${k()}; done`,
      () => `for ((i=0;i<1;i++)); do ${k()}; done`,
      () => `case x in x) ${k()} ;; esac`,
      () => `case "$1" in a|b) ${k()};; *) ${k()} ;; esac`,
      () => `case a in\n (a)\n ${k()}\n ;;\nesac`,
      () => define((f) => `${f}() { ${k()}; }; ${f}`),
      () => define((f) => `function ${f} { ${k()}; }; ${f}`),
      () => define((f) => `${f}()\n{\n${k()}\n}\n${f}`),
      () => define((f) => `${f}() ( ${k()} ); ${f}`),
      () => `! ${k()}`,
    ])();
  };
  const seen = new Set();
  while (seen.size < count) {
    functions = 0;
    seen.add(node(4));
  }
  return [...seen];
}

// ---- the comparison -------------------------------------------------------------------

// Shortest first; past `max`, the shortest ones and an even sample of the rest.
function choose(suspects, max) {
  const sorted = [...suspects].sort((a, b) => a.command.length - b.command.length);
  if (sorted.length <= max) return sorted;
  const first = Math.min(SHORTEST_FIRST, max);
  const rest = sorted.slice(first);
  const sample = Array.from({ length: max - first }, (_, i) => rest[Math.floor((i * rest.length) / (max - first))]);
  return [...sorted.slice(0, first), ...sample];
}

// Both versions are file sets as guardFiles() gives them.
async function compare(oldVersion, newVersion, commands, maxRuns = MAX_RUNS) {
  const [older, newer] = [loadGuard(oldVersion), loadGuard(newVersion)];
  const suspects = [];
  for (const command of commands) {
    for (const branch of CLONES) {
      const cwd = path.join(sandbox(), branch);
      const why = refusal(older, command, cwd);
      if (why && !refusal(newer, command, cwd)) suspects.push({ command, branch, forMain: why.includes('ALLOW_MAIN_COMMIT') });
    }
  }
  const chosen = choose(suspects, maxRuns);
  const harmful = [];
  let next = 0;
  await Promise.all(
    Array.from({ length: PARALLEL_RUNS }, async () => {
      while (next < chosen.length) {
        const at = next++;
        const { command, branch, forMain } = chosen[at];
        // The old one refused this only as work on main. Any other harm it would have let
        // through too, once the line had no such push or commit on it.
        const lost = (await harmOf(command, branch)).filter((what) => !forMain || / moved /.test(what));
        if (lost.length) harmful.push({ ...chosen[at], lost: lost.join('; '), at });
      }
    })
  );
  harmful.sort((a, b) => a.at - b.at);
  return { suspects: suspects.length, run: chosen.length, harmful };
}

const describe = ({ harmful }) =>
  `the old git-guard refused this and the new one lets it through (${harmful.length} such command(s) did harm).\n` +
  `Shortest, typed on branch ${harmful[0].branch}: ${JSON.stringify(harmful[0].command)}\nLost: ${harmful[0].lost}`;

// `files` with `insert` put after `anchor` in the guard.
function planted(files, anchor, insert) {
  assert.ok(files[GUARD].includes(anchor), `the self-test plants its break after ${JSON.stringify(anchor)}, which git-guard.js no longer has`);
  return { ...files, [GUARD]: files[GUARD].replace(anchor, () => anchor + insert) };
}

test('old versus new: the self-test catches a broken guard and passes a fixed false refusal', async () => {
  const state = repoState();
  const current = currentFiles();
  const all = generate(COMMANDS);
  const about = (shape) => all.filter((c) => shape.test(c)).slice(0, SELF_TEST_COMMANDS);

  const noCaseArms = planted(
    current,
    'function gitCommands(command, baseCwd = process.cwd()) {',
    "\n  command = command.replace(/\\bcase\\b[\\s\\S]*\\besac\\b/g, ':');"
  );
  const blind = await compare(current, noCaseArms, about(/\bcase\b/), 20);
  assert.ok(blind.harmful.length, 'a guard that ignores case arms was not caught');
  assert.match(blind.harmful[0].command, /\bcase\b/);

  const trustsAnySwitch = planted(
    current,
    'if (!gitMutation) continue;',
    '\n      if (/git (?:switch -c|checkout -b) /.test(command)) continue;'
  );
  const left = await compare(current, trustsAnySwitch, about(/git (?:switch -c|checkout -b) /), 20);
  assert.ok(left.harmful.length, 'a guard that believes any `git switch -c` on the line was not caught');
  assert.match(left.harmful[0].command, /git (?:switch -c|checkout -b) /);
  assert.match(left.harmful[0].lost, /main moved/);

  // The other way round: the "old" one also refuses `git status`, and the current one fixes that.
  const overRefuses = planted(
    current,
    'const command = input && input.tool_input?.command;',
    "\n    if (command.includes('git status')) return deny('planted false refusal');"
  );
  const fixed = await compare(overRefuses, current, ['git status', 'git log -1 && git status', 'case x in x) git status ;; esac']);
  assert.strictEqual(fixed.suspects, 6);
  assert.deepStrictEqual(fixed.harmful, [], 'a fixed false refusal must not fail the test');
  assert.deepStrictEqual(repoState(), state, 'running the commands changed this repository');
});

test('old versus new: nothing the old git-guard refused does harm now that it passes', async (t) => {
  const state = repoState();
  const old = oldFiles();
  const current = currentFiles();
  if (JSON.stringify(old.files) === JSON.stringify(current)) {
    t.skip(`git-guard.js and its libs are identical to the merge base ${old.base.slice(0, 8)}: nothing to compare`);
    return;
  }
  const started = Date.now();
  const result = await compare(old.files, current, generate(COMMANDS));
  t.diagnostic(
    `old ${old.base.slice(0, 8)}, seed ${SEED}: ${COMMANDS} commands on 2 branches, ${result.suspects} newly passed, ` +
      `${result.run} run for real, ${result.suspects - result.run} not run, ${result.harmful.length} harmful, ` +
      `${Math.round((Date.now() - started) / 1000)} s`
  );
  assert.deepStrictEqual(repoState(), state, 'running the commands changed this repository');
  if (result.harmful.length) assert.fail(describe(result));
});
