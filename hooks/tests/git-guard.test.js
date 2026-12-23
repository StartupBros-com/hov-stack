'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { runHook, decisionOf, assertPreToolUseDeny, assertPreToolUseAllow, assertQuietPassThrough, mkTmp, rmTmp } = require('./lib/harness');

const HOOK = 'PreToolUse/git-guard.js';
const cmd = (command) => ({ tool_input: { command } });

// The global rules do not list the escapes, so the refusal has to: an agent that meets one of
// these rules on purpose learns the way out from the message it is given.
test('every escape variable git-guard honours is named by the refusal it clears', async () => {
  const refusedFor = {
    ALLOW_MAIN_COMMIT: 'git push origin HEAD:main',
    ALLOW_DESTRUCTIVE_GIT: 'git reset --hard',
    ALLOW_GIT_CONFIG_EXEC: 'git config core.hooksPath /tmp/hooks',
    ALLOW_AI_TRAILER: 'git commit -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
  };
  const guardSource = fs.readFileSync(path.join(__dirname, '..', 'PreToolUse', 'git-guard.js'), 'utf8');
  assert.deepStrictEqual(
    new Set(guardSource.match(/\bALLOW_[A-Z0-9_]+\b/g) || []),
    new Set(Object.keys(refusedFor)),
    'give each escape variable in git-guard.js a command here that only it clears'
  );
  // Outside any repo: in a checkout on main the no-commits-on-main rule refuses the commit as well.
  const noRepo = mkTmp('gg-escapes-');
  try {
    for (const [name, command] of Object.entries(refusedFor)) {
      const refused = await runHook(HOOK, cmd(command), { cwd: noRepo });
      assertPreToolUseDeny(refused);
      assert.ok(refused.stdout.includes(`${name}=1`), `the refusal of ${command} must name ${name}=1`);
      const cleared = await runHook(HOOK, cmd(command), { cwd: noRepo, env: { [name]: '1' } });
      assert.notStrictEqual(decisionOf(cleared), 'block', `${name}=1 must clear ${command}`);
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('blocks `git add .` and `git add -A`', async () => {
  const addBlocked = await runHook(HOOK, cmd('git add .'));
  assert.strictEqual(decisionOf(addBlocked), 'block');
  assertPreToolUseDeny(addBlocked); // locks the current PreToolUse (permissionDecision) schema
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git add -A'))), 'block');
  // A global option before the subcommand must not hide it.
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git -c core.quotepath=off add -A'))), 'block');
});

test('allows `git add <specific paths>`', async () => {
  const payload = cmd('git add src/foo.ts src/bar.ts');
  assertQuietPassThrough(await runHook(HOOK, payload));
});

test('blocks pathspec-separator / slash stage-all forms (`git add -- .`, `./`, `-C ... -- .`)', async () => {
  for (const c of ['git add -- .', 'git add ./', 'git add -- ./', 'git -C /tmp add -- .']) {
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c))), 'block', c);
  }
});

test('allows a specific `./path` (not the whole cwd)', async () => {
  const payload = cmd('git add ./src/foo.ts');
  assertQuietPassThrough(await runHook(HOOK, payload));
});

// With pathspecs, `git add -A a b` stages exactly what `git add a b` does, so the
// guard refused a safe command and agents fell back to `git add -u` or bare paths.
test('allows `git add -A` / `--all` limited to plain relative paths', async () => {
  for (const c of [
    'git add -A src/foo.ts src/bar.ts',
    'git add --all -- docs/a.md',
    'git add src/x.ts -A',
    'git add -A ./src/x.ts',
    'git -C /tmp add -A a.txt',
    'git add -A a.txt 2>&1',
    'git add -A a.txt > /tmp/add.log',
    'git add -A a.txt>/tmp/add.log',
    'git add -A a.txt # staged for the fix',
    'git add -A a.txt && git status',
  ]) {
    assertQuietPassThrough(await runHook(HOOK, cmd(c)));
  }
});

test('keeps blocking `git add -A` when a pathspec is not plain', async () => {
  for (const c of [
    'git add -A .',
    'git add -A :/',
    "git add -A ':(top)'",
    'git add -A ..',
    'git add -A ../x',
    'git add -A src/../..',
    'git add -A ./.',
    'git add -A .//',
    "git add -A '*.md'",
    'git add -A *.md',
    'git add -A /abs/x',
    'git add -A ~/x',
    'git add -A $X',
    'git add -A "a b.txt"',
    'git add -A --pathspec-from-file=list.txt',
    'git add -A --',
    'git add -A # a.txt',
    'git add --all 2>&1',
    'git add -A a.txt && git add .',
  ]) {
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c))), 'block', c);
  }
});

test('blocks `git push --force`, allows `--force-with-lease`', async () => {
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git push --force'))), 'block');
  // Run outside any git repo so git-guard's on-branch check safely fails → allow.
  // (Otherwise the result would depend on whatever branch the suite runs from.)
  const noRepo = mkTmp('gg-norepo-');
  try {
    const payload = cmd('git push --force-with-lease');
    assertQuietPassThrough(await runHook(HOOK, payload, { cwd: noRepo }));
  } finally {
    rmTmp(noRepo);
  }
});

test('blocks `git reset --hard`; ALLOW_DESTRUCTIVE_GIT=1 lets it through', async () => {
  const blocked = await runHook(HOOK, cmd('git reset --hard HEAD~1'));
  assert.strictEqual(decisionOf(blocked), 'block');
  assertPreToolUseDeny(blocked); // lock the DESTRUCTIVE_GIT deny path's schema
  const payload = cmd('git reset --hard HEAD~1');
  assertQuietPassThrough(await runHook(HOOK, payload, { env: { ALLOW_DESTRUCTIVE_GIT: '1' } }));
});

test('allows a documented recovery command (git checkout --) mid-rebase via the new allow schema', async () => {
  const repo = mkTmp('gg-rebase-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    execFileSync('git', ['init', '-q'], { cwd: repo, stdio: 'pipe', env: gitEnv });
    // Simulate an in-progress rebase so git-guard's recoverable-path exception fires.
    fs.mkdirSync(path.join(repo, '.git', 'rebase-merge'), { recursive: true });
    const recovered = await runHook(HOOK, cmd('git checkout -- somefile'), { cwd: repo });
    assertPreToolUseAllow(recovered); // locks the migrated allow() escape path schema
  } finally {
    rmTmp(repo);
  }
});

test('blocks other destructive commands (clean -f, branch -D, stash drop)', async () => {
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git clean -f'))), 'block');
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git branch -D feature/x'))), 'block');
  for (const spelled of ['-d -f', '-df', '--delete --force', '-f -d']) {
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(`git branch ${spelled} feature/x`))), 'block', spelled);
  }
  assert.notStrictEqual(decisionOf(await runHook(HOOK, cmd('git branch -f feature/x HEAD~1'))), 'block');
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git stash drop'))), 'block');
});

// The checkout and switch forms that throw uncommitted work away: a forced
// switch, and checkout in path mode (files overwritten from the index or a
// commit). Run outside a repo so no rebase can be in progress.
test('blocks checkout and switch forms that discard uncommitted work', async () => {
  const noRepo = mkTmp('gg-discard-');
  try {
    for (const c of [
      'git checkout -f main',
      'git checkout --force main',
      'git checkout --for main',
      'git checkout -qf main',
      'git checkout -f',
      'git -C repo checkout -f main',
      'git switch -f main',
      'git switch --force main',
      'git switch --discard-changes main',
      'git switch --disc main',
      'git switch -qf main',
      'git checkout HEAD~1 -- src/app.js',
      'git checkout origin/main -- src/app.js docs/a.md',
      'git checkout -q origin/main -- src/app.js',
      'git checkout --theirs -- src/app.js',
      'git checkout "$base" -- src/app.js',
      'git checkout HEAD -- src/app.js 2>&1',
      'git checkout HEAD -- src/app.js>log',
      'git checkout HEAD .',
      'git checkout HEAD ./src',
      'git status && git checkout HEAD~1 -- src/app.js',
      '(cd repo && git checkout -f)',
      'git checkout -f main # start clean',
      'git checkout HEAD -- src/app.js # restore it',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: noRepo })), 'block', c);
    }
    assertPreToolUseDeny(await runHook(HOOK, cmd('git checkout HEAD~1 -- src/app.js'), { cwd: noRepo }));
  } finally {
    rmTmp(noRepo);
  }
});

test('passes checkout and switch forms that only move HEAD or create a branch', async () => {
  const noRepo = mkTmp('gg-switch-');
  try {
    for (const c of [
      'git checkout main',
      'git checkout -',
      'git checkout -q main',
      'git checkout -b feature',
      'git checkout -bfix',
      'git checkout -B feature origin/main',
      'git checkout -t origin/feature',
      'git checkout --detach origin/main',
      'git checkout feature-f',
      'git checkout fix/-f-flag',
      'git checkout main --',
      'git checkout main -- 2>&1',
      'git checkout main 2>/dev/null',
      // A shell comment is not an argument.
      'git checkout main # not -f',
      'git checkout main -- # switch only',
      'git switch main # --force later',
      'git switch main',
      'git switch -',
      'git switch -c feature',
      'git switch -cfix',
      'git switch --force-create feature',
      'git switch --detach origin/main',
      'git log --oneline -- src/app.js',
      'git diff main -- src/app.js',
      'git show HEAD~1:src/app.js',
      'git commit -m "docs: say why checkout -f is refused"',
      'echo "git checkout -f main"',
      'sh -c "git checkout HEAD~1 -- src/app.js"',
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: noRepo }));
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('ALLOW_DESTRUCTIVE_GIT=1 clears the checkout and switch discard rules', async () => {
  const noRepo = mkTmp('gg-escape-');
  try {
    for (const c of [
      'ALLOW_DESTRUCTIVE_GIT=1 git checkout -f main',
      'ALLOW_DESTRUCTIVE_GIT=1 git switch --discard-changes main',
      'ALLOW_DESTRUCTIVE_GIT=1 git checkout HEAD~1 -- src/app.js',
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: noRepo }));
    }
    // The token inside quoted text is not an escape.
    const quoted = 'echo "ALLOW_DESTRUCTIVE_GIT=1" && git checkout -f main';
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(quoted), { cwd: noRepo })), 'block');
  } finally {
    rmTmp(noRepo);
  }
});

test('mid-rebase, the path forms of checkout are allowed and a forced switch is still blocked', async () => {
  const repo = mkTmp('gg-rebase-paths-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    execFileSync('git', ['init', '-q'], { cwd: repo, stdio: 'pipe', env: gitEnv });
    fs.mkdirSync(path.join(repo, '.git', 'rebase-merge'), { recursive: true });
    assertPreToolUseAllow(await runHook(HOOK, cmd('git checkout --theirs -- somefile'), { cwd: repo }));
    assertPreToolUseAllow(await runHook(HOOK, cmd('git checkout ORIG_HEAD -- somefile'), { cwd: repo }));
    assertPreToolUseAllow(await runHook(HOOK, cmd('git checkout HEAD .'), { cwd: repo }));
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git checkout -f main'), { cwd: repo })), 'block');
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd('git switch -f main'), { cwd: repo })), 'block');
  } finally {
    rmTmp(repo);
  }
});

// The mid-rebase allow answers for the whole command, so it is given only after
// every later segment has passed the same rules it would meet run alone.
test('mid-rebase, a recovery command does not carry a later destructive segment through', async () => {
  const repo = mkTmp('gg-rebase-chain-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    execFileSync('git', ['init', '-q'], { cwd: repo, stdio: 'pipe', env: gitEnv });
    fs.mkdirSync(path.join(repo, '.git', 'rebase-merge'), { recursive: true });
    for (const c of [
      'git checkout --theirs -- somefile && git add somefile',
      'git checkout -- somefile && git add somefile && git status',
      'git status && git restore somefile',
    ]) {
      assertPreToolUseAllow(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
    for (const c of [
      'git checkout -- somefile && git reset --hard',
      'git checkout ORIG_HEAD -- somefile && git reset --hard',
      'git checkout -- somefile; git clean -f',
      'git restore somefile && git branch -D other',
      'git checkout -- somefile && git add -A',
      'git reset --hard && git checkout -- somefile',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
  } finally {
    rmTmp(repo);
  }
});

// A `cd` whose target cannot be read (a variable, a command substitution)
// leaves the folder unknown. The rules still apply there. The compiled hook
// once let every one of these through, so this runs against it as well.
test('keeps refusing after a cd into a folder it cannot read', async () => {
  const noRepo = mkTmp('gg-unknown-cd-');
  try {
    for (const c of [
      'cd "$DIR" && git reset --hard',
      'cd $DIR && git checkout -f',
      'cd "$HOME/project" && git clean -fd',
      'cd "$(pwd)" && git reset --hard',
      'cd "$DIR"; git branch -D topic',
      'cd "$DIR" && cd sub && git reset --hard',
      'cd "$DIR" && git add .',
      'cd "$DIR" && git checkout -- a.txt',
      'cd "$DIR" && git -C sub checkout -- a.txt',
      'cd "$DIR" && git -C sub commit -m note && git reset --hard',
      'cd "$DIR" && git gc --prune=now',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: noRepo })), 'block', c);
    }
    for (const c of ['cd "$DIR" && git status', 'cd "$DIR" && git commit -m note', 'cd "$DIR" && git show HEAD:a.js > b.js']) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: noRepo }), c);
    }
  } finally {
    rmTmp(noRepo);
  }
});

// Forms that reach the same losses by another spelling: an older version of a
// file redirected onto the file, a ref deleted by plumbing, a forced `git rm`,
// and the two commands that erase what recovery depends on (the reflog, the
// unreachable objects). Run outside a repo so no rebase can be in progress.
test('blocks the history forms that lose uncommitted work or the means to recover it', async () => {
  const noRepo = mkTmp('gg-history-');
  try {
    for (const c of [
      'git show HEAD~1:src/app.js > src/app.js',
      'git show HEAD:src/app.js >src/app.js',
      'git show HEAD:./src/app.js > src/app.js',
      'git show HEAD:src/app.js > ./src/app.js',
      'git show HEAD:"my file.txt" > "my file.txt"',
      'git show :2:src/app.js > src/app.js',
      'git --no-pager show HEAD:a.txt 1> a.txt',
      'f=src/app.js; git show HEAD:$f > $f',
      'git show HEAD:src/app.js > src/app.js 2>/dev/null',
      'git status && git show origin/main:README.md > README.md',
      // The redirect in its other spellings, and the target at the end of a
      // subshell or before a `&`.
      '(cd sub && git show HEAD:a.js > a.js)',
      'git show HEAD:a.js >&a.js',
      'git show HEAD:a.js >| a.js',
      'git show HEAD:a.js > a.js&',
      'git show HEAD:a.js 2> a.js',
      // One file named two ways. Under `-C` the redirect still empties the
      // file of that name in the folder the command runs in.
      'git -C sub show HEAD:a.js > a.js',
      'git -C repo show HEAD:a.js > repo/a.js',
      'git -C "$REPO" show HEAD:a.js > "$REPO/a.js"',
      'git show HEAD:src/app.js > src//app.js',
      'git show HEAD:src/app.js > src/../src/app.js',
      'git cat-file -p HEAD:src/app.js > src/app.js',
      'git reset --merge',
      'git reset --merge HEAD~1',
      'git update-ref -d refs/heads/topic',
      'git update-ref -d refs/stash',
      'git update-ref -m cleanup -d refs/heads/topic',
      'git rm -f a.txt',
      'git rm -rf build',
      'git rm --force a.txt',
      'git rm -q -f -- a.txt',
      'git rm --forc a.txt',
      'git reflog expire --expire=now --all',
      'git reflog expire --expire-unreachable=now --all',
      'git reflog expire --expire now --all',
      'git gc --prune=now',
      'git gc --aggressive --prune=now',
      'git gc --prun=now',
      // git takes these shortened or clustered options.
      'git reset --me',
      'git reflog expire --expire-u=now --all',
      'git update-ref -dm note refs/heads/topic',
      // git opens the --output file for writing before it reads the source.
      'git show --output=a.js HEAD:a.js',
      'git show --output a.js HEAD:a.js',
      // A subshell's closing parenthesis right after the subcommand or a value.
      '(cd repo && git prune)',
      '(cd repo && git reflog expire --all --expire=now)',
      // The folder is not known after a cd into a variable.
      'cd "$DIR" && git show HEAD:src/app.js > src/app.js',
      'git -c gc.reflogExpire=now gc',
      'git -c gc.reflogExpire=90.days -c gc.reflogExpireUnreachable=now gc',
      'git -c gc.reflogExpire=now reflog expire --all',
      // git reads an age of `0` as this moment.
      'git gc --prune=0',
      'git -c gc.pruneExpire=now gc',
      'git reflog expire --expire=0 --all',
      'git reflog expire --expire="now" --all',
      'git prune',
      'git prune --expire=now',
      'git prune --expire=0',
      'git prune --expire now -v',
      'git read-tree --reset -u HEAD',
      'git read-tree -u --reset HEAD',
      'git read-tree --res -u HEAD',
      '(cd sub && git gc --prune=now)',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: noRepo })), 'block', c);
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('passes the history forms that lose nothing', async () => {
  const noRepo = mkTmp('gg-history-ok-');
  try {
    for (const c of [
      'git show HEAD~1:src/app.js',
      'git show HEAD~1:src/app.js > /tmp/app.js.old',
      'git show HEAD~1:src/app.js > src/app.js.orig',
      'git show HEAD~1:src/app.js >> src/app.js',
      'git show HEAD~1:src/app.js 2> src/app.js.err',
      'git show HEAD:a.txt > b.txt && git show HEAD:b.txt > c.txt',
      'git show --stat HEAD > summary.txt',
      'git log --oneline > log.txt',
      'git -C sub show HEAD:a.js > other.js',
      'git show HEAD:a.js >&2',
      'git show HEAD:a.js > /tmp/a.js 2>&1',
      'git cat-file -p HEAD:src/app.js',
      'git cat-file -p HEAD:src/app.js > /tmp/app.js',
      'git reset --keep HEAD~1',
      'git reset --soft HEAD~1',
      'git reset HEAD -- a.txt',
      'git merge --abort',
      'git update-ref refs/heads/topic HEAD',
      'git update-ref --stdin',
      // Here `-d` is the reflog message that `-m` takes.
      'git update-ref -m -d refs/heads/topic HEAD',
      'git rm a.txt',
      'git rm -r build',
      'git rm --cached -f a.txt',
      'git rm --cach -f a.txt',
      'git rm -n -f a.txt',
      'git rm --dry-run -f a.txt',
      'git rm -- -f',
      'git reflog expire --all',
      'git reflog expire --expire=90.days --all',
      'git reflog show',
      'git gc',
      'git gc --auto',
      'git gc --prune=2.weeks.ago',
      'git reflog expire --dry-run --expire=now --all',
      'git update-ref -md refs/heads/topic HEAD',
      'git show --output=b.js HEAD:a.js',
      'git -c gc.reflogExpire=90.days gc',
      'git -c gc.reflogExpire=now reflog expire --dry-run --all',
      'git -c gc.pruneExpire=2.weeks.ago gc',
      'git -c gc.auto=0 gc',
      'git prune -n',
      'git prune --dry-run',
      'git prune --expire=2.weeks.ago',
      'git worktree prune',
      'git remote prune origin',
      'git fetch --prune',
      'git read-tree -m -u HEAD',
      'git read-tree --reset HEAD',
      'git read-tree -n --reset -u HEAD',
      'git commit -m "notes: git rm -f and git gc --prune=now are refused"',
      // A shell comment is not part of the command.
      'git show HEAD:src/app.js > /tmp/app.js # then: git show HEAD:x > x',
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: noRepo }));
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('ALLOW_DESTRUCTIVE_GIT=1 clears the history rules, and a rebase in progress does not', async () => {
  const repo = mkTmp('gg-history-rebase-');
  try {
    for (const c of [
      'ALLOW_DESTRUCTIVE_GIT=1 git show HEAD:a.txt > a.txt',
      'ALLOW_DESTRUCTIVE_GIT=1 git update-ref -d refs/heads/topic',
      'ALLOW_DESTRUCTIVE_GIT=1 git rm -f a.txt',
      'ALLOW_DESTRUCTIVE_GIT=1 git reset --merge',
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    execFileSync('git', ['init', '-q'], { cwd: repo, stdio: 'pipe', env: gitEnv });
    fs.mkdirSync(path.join(repo, '.git', 'rebase-merge'), { recursive: true });
    for (const c of ['git show HEAD:a.txt > a.txt', 'git rm -f a.txt', 'git checkout -- a.txt && git gc --prune=now']) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
  } finally {
    rmTmp(repo);
  }
});

test('env-var prefix cannot smuggle a destructive command past the guard', async () => {
  assert.strictEqual(decisionOf(await runHook(HOOK, cmd('GIT_PAGER=cat git reset --hard'))), 'block');
});

test('blocks guarded git operations after shell command boundaries', async () => {
  for (const c of [
    'cd /tmp && git add -A',
    'ls; git reset --hard',
    'true || git clean -f',
    'printf x | git branch -D feature/x',
  ]) {
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c))), 'block', c);
  }
});

test('scrubs quoted + heredoc content so embedded git commands are not mis-blocked', async () => {
  // Commit messages, echo args, and doc heredocs that merely MENTION dangerous
  // git commands must not trip the guard. (Deliberately also passes `sh -c`
  // obfuscation — a guardrail, not a laundering boundary.)
  const noRepo = mkTmp('gg-scrub-');
  try {
    for (const c of [
      'echo "then run git push --force to overwrite"',
      "printf '%s\\n' 'git reset --hard HEAD~1'",
      "cat > note.txt <<'EOF'\nremember: git branch -D old-branch\nEOF",
      'sh -c "git stash clear"',
    ]) {
      const payload = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, payload, { cwd: noRepo }));
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('blocks compound commit on main and resolves a preceding cd', async () => {
  const parent = mkTmp('gg-parent-');
  const repo = path.join(parent, 'repo');
  try {
    fs.mkdirSync(repo);
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args) => execFileSync('git', args, { cwd: repo, stdio: 'pipe', env: gitEnv });
    git(['init', '-q']);
    git(['checkout', '-q', '-b', 'main']);
    assert.strictEqual(
      decisionOf(await runHook(HOOK, cmd('cd repo && git commit -m x'), { cwd: parent })),
      'block'
    );
  } finally {
    rmTmp(parent);
  }
});

test('blocks commit on main, allows commit on a feature branch', async () => {
  const repo = mkTmp('gg-repo-');
  try {
    // Isolate from the runner's global/system git config (hooksPath, templateDir)
    // so no ambient hook fires inside this throwaway repo.
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args) => execFileSync('git', args, { cwd: repo, stdio: 'pipe', env: gitEnv });
    git(['init', '-q']);
    git(['config', 'user.email', 't@example.com']);
    git(['config', 'user.name', 'tester']);
    git(['checkout', '-q', '-b', 'main']);
    const mainBlocked = await runHook(HOOK, cmd('git commit -m x'), { cwd: repo });
    assert.strictEqual(decisionOf(mainBlocked), 'block');
    assertPreToolUseDeny(mainBlocked); // lock the commit-on-main deny path schema
    // Global options before the subcommand must not hide it: `git -c k=v commit`
    // walked past this rule until the 2026-09-01 inward vet of #832.
    for (const c of ['git -c commit.gpgsign=false commit -m x', 'git --no-pager commit -m x', 'git -c core.quotepath=off -C . commit -m x', 'git --git-dir=.git push origin HEAD']) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    // ALLOW_MAIN_COMMIT=1 escape hatch emits the new allow schema (not pass-through).
    const escaped = await runHook(HOOK, cmd('git commit -m x'), { cwd: repo, env: { ALLOW_MAIN_COMMIT: '1' } });
    assertPreToolUseAllow(escaped);
    git(['checkout', '-q', '-b', 'feature/x']);
    assertQuietPassThrough(await runHook(HOOK, cmd('git commit -m x'), { cwd: repo }));
  } finally {
    rmTmp(repo);
  }
});

test('blocks git-config exec/persistence vectors (hooksPath, fsmonitor, !-alias, inline -c); reads and benign writes pass', async () => {
  // Code-exec / persistence config writes -> deny in the current schema.
  for (const c of ['git config core.hooksPath /tmp/x', 'git -c core.fsmonitor=/tmp/x status', "git config alias.p '!sh -c evil'"]) {
    const blocked = await runHook(HOOK, cmd(c));
    assert.strictEqual(decisionOf(blocked), 'block', c);
    assertPreToolUseDeny(blocked); // G1 must emit the current schema, not the deprecated {decision:'block'} form
  }
  // Reads and benign writes must NOT be blocked.
  for (const c of ['git config --get core.hooksPath', 'git config user.name tester', 'git config --list']) {
    assertQuietPassThrough(await runHook(HOOK, cmd(c)));
  }
  // Escape hatch.
  const payload = cmd('git config core.hooksPath /tmp/x');
  assertQuietPassThrough(await runHook(HOOK, payload, { env: { ALLOW_GIT_CONFIG_EXEC: '1' } }));
});

test('ignores non-git commands and malformed input', async () => {
  assertQuietPassThrough(await runHook(HOOK, cmd('ls -la')));
  assertQuietPassThrough(await runHook(HOOK, 'not-json{{{'));
});

// --- cwd attribution through quotes and variables (2026-08-07) --------------
// The scrub used to collapse `"$wt"` and quoted paths to empty quotes, so
// cd/-C targets vanished and branch checks ran against the SESSION cwd: false
// "commit on main" denies from worktrees whenever the launch checkout sat on
// main, and false ALLOWS for `git -C "<main checkout>" commit` from elsewhere.
test('attributes quoted and $VAR cd/-C paths to the real repo, not the session cwd', async () => {
  const parent = mkTmp('gg-varpath-');
  const mainRepo = path.join(parent, 'mainrepo');
  try {
    fs.mkdirSync(mainRepo);
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args, cwd = mainRepo) => execFileSync('git', args, { cwd, stdio: 'pipe', env: gitEnv });
    git(['init', '-q', '-b', 'main']);
    git(['-c', 'user.email=t@t', '-c', 'user.name=t', 'commit', '-q', '--allow-empty', '-m', 'x']);
    const wt = path.join(parent, 'feature-wt');
    git(['worktree', 'add', '-q', wt, '-b', 'feature']);

    // Innocent worktree shapes, issued FROM the main checkout: must pass.
    for (const c of [
      `wt=${wt}; cd "$wt" && git commit -m "msg"`,
      `wt=${wt}; git -C "$wt" commit -m "msg"`,
      `git -C "${wt}" commit -m "msg"`,
    ]) {
      const payload = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, payload, { cwd: mainRepo }));
    }

    // Main-targeting shapes, issued from ELSEWHERE: must block (previously the
    // false-allow hole -- quoted and $VAR -C paths were invisible).
    for (const c of [
      `git -C "${mainRepo}" commit -m "msg"`,
      `r=${mainRepo}; git -C "$r" commit -m "msg"`,
      `cd "${mainRepo}" && git push origin HEAD`,
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: wt })), 'block', c);
    }

    // Unresolvable variable: repo unknowable -> silent pass, never "on main".
    const unres = cmd('git -C "$TOTALLY_UNSET_VAR" commit -m "msg"');
    assertQuietPassThrough(await runHook(HOOK, unres, { cwd: mainRepo }));

    // Restored quote content is a path string, never re-parsed as commands.
    const prose = cmd(`git -C "${wt}" commit -m "cd /tmp && git push origin main"`);
    assertQuietPassThrough(await runHook(HOOK, prose, { cwd: mainRepo }));
  } finally {
    rmTmp(parent);
  }
});

test('`git add .` deny suggests -u and names the actual changed files', async () => {
  const { reasonOf } = require('./lib/harness');
  const repo = mkTmp('gg-addmsg-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    execFileSync('git', ['init', '-q', '-b', 'feature'], { cwd: repo, stdio: 'pipe', env: gitEnv });
    fs.writeFileSync(path.join(repo, 'newfile.txt'), 'x');
    const res = await runHook(HOOK, cmd('git add .'), { cwd: repo });
    assert.strictEqual(decisionOf(res), 'block');
    const reason = reasonOf(res) || '';
    assert.ok(reason.includes('git add -u'), 'mentions git add -u: ' + reason);
    assert.ok(reason.includes('newfile.txt'), 'names the actual file: ' + reason);
  } finally {
    rmTmp(repo);
  }
});

// A modified tracked file is listed first as ` M path`; trimming the whole status
// output ate that leading space and the hint said `git add ONCEPTS.md`.
test('`git add .` deny names a modified tracked file with its first letter', async () => {
  const { reasonOf } = require('./lib/harness');
  const repo = mkTmp('gg-addmod-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (...a) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@t', ...a], { cwd: repo, stdio: 'pipe', env: gitEnv });
    git('init', '-q', '-b', 'feature');
    fs.writeFileSync(path.join(repo, 'CONCEPTS.md'), 'a\n');
    git('add', 'CONCEPTS.md');
    git('commit', '-q', '-m', 'init');
    fs.writeFileSync(path.join(repo, 'CONCEPTS.md'), 'b\n');
    fs.writeFileSync(path.join(repo, 'zz-new.txt'), 'x');
    const res = await runHook(HOOK, cmd('git add .'), { cwd: repo });
    assert.strictEqual(decisionOf(res), 'block');
    const reason = reasonOf(res) || '';
    assert.ok(reason.includes('`git add CONCEPTS.md zz-new.txt`'), 'names both files whole: ' + reason);
  } finally {
    rmTmp(repo);
  }
});

// --- push --delete/-d/:ref and bare +refspec force (2026-08-10) ------------
// `git push --force`/`-f` only catches the FLAG form; a bare `+` refspec
// prefix (`git push origin +feature:feature`) force-pushes independently of
// that flag and was previously invisible to this guard. Likewise remote
// branch deletion (`--delete`, `-d`, or a bare `:branch` refspec) was never
// classified as destructive unless the target happened to be main/master
// (caught incidentally by 3a's protected-branch check, for the wrong reason
// and with the wrong escape hatch).
// Both tests below assert behaviour "on non-protected branches", so they have to
// SUPPLY one. git-guard resolves the branch by running `git branch
// --show-current` in the hook process's cwd (git-guard.js:251 defaults it to
// process.cwd()), which the harness points at HOOKS_DIR — i.e. whatever branch
// this checkout happens to be on. Run the suite from a main checkout and the
// protected-branch rule fires FIRST, so the ALLOW_DESTRUCTIVE_GIT escape does not
// pass through and both tests fail. That is the guard behaving correctly (main
// deliberately needs BOTH escapes — the test below this pair asserts exactly
// that); the bug was the tests inheriting an ambient branch.
// Latent until 2026-08-11, when the retired health report began running these suites and
// immediately failed on a main launch pad — the first time they had ever run
// anywhere but a feature branch. An unborn branch reports fine, so no commit
// is needed.
function tmpRepoOnBranch(branch = 'feature-x') {
  const dir = mkTmp('gg-branch-');
  execFileSync('git', ['init', '-q', '-b', branch, '.'], { cwd: dir });
  return dir;
}

test('blocks git push --delete/-d/:ref (remote branch deletion) on non-protected branches', async () => {
  const repo = tmpRepoOnBranch();
  try {
    for (const c of ['git push --delete feature-x', 'git push -d origin feature-x', 'git push origin :feature-x']) {
      const blocked = await runHook(HOOK, cmd(c), { cwd: repo });
      assert.strictEqual(decisionOf(blocked), 'block', c);
      assertPreToolUseDeny(blocked);
    }
    // ALLOW_DESTRUCTIVE_GIT=1 escape.
    const payload = cmd('git push origin :feature-x');
    assertQuietPassThrough(
      await runHook(HOOK, payload, { cwd: repo, env: { ALLOW_DESTRUCTIVE_GIT: '1' } }));
  } finally {
    rmTmp(repo);
  }
});

test('blocks bare `+refspec` force-push on non-protected branches; ALLOW_DESTRUCTIVE_GIT=1 lets it through', async () => {
  const repo = tmpRepoOnBranch();
  try {
    const blocked = await runHook(HOOK, cmd('git push origin +feature-x'), { cwd: repo });
    assert.strictEqual(decisionOf(blocked), 'block');
    assertPreToolUseDeny(blocked);
    const payload = cmd('git push origin +feature-x');
    assertQuietPassThrough(
      await runHook(HOOK, payload, { cwd: repo, env: { ALLOW_DESTRUCTIVE_GIT: '1' } }));
  } finally {
    rmTmp(repo);
  }
});

test('what nothing brings back stays refused with ALLOW_DESTRUCTIVE_GIT=1, and says who can run it', async () => {
  const repo = mkTmp('gg-permanent-');
  try {
    for (const c of ['git gc --prune=now', 'git prune', 'git reflog expire --expire=now --all', 'git clean -fdx', 'git clean -fdX', 'git clean --force -d -x']) {
      for (const [text, env] of [[c, {}], ['ALLOW_DESTRUCTIVE_GIT=1 ' + c, {}], [c, { ALLOW_DESTRUCTIVE_GIT: '1' }]]) {
        const r = await runHook(HOOK, cmd(text), { cwd: repo, env });
        assert.strictEqual(decisionOf(r), 'block', text);
        assert.match(r.stdout + r.stderr, /does not clear this one.*ask the operator to run it/, text);
      }
    }
    for (const c of ['git clean -fd', 'git clean --force -d', 'git clean -fd -e notes']) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
      assertQuietPassThrough(await runHook(HOOK, cmd('ALLOW_DESTRUCTIVE_GIT=1 ' + c), { cwd: repo }));
    }
    // What follows -e is a pattern, never an option.
    for (const c of ['git clean -fdx -enode', 'git clean -fdx -e -n', 'git clean -e -- -fdx', 'git clean -fdx --exclude -n', 'git clean "-fdx"', 'git clean "" -fdx', 'git clean>log -fdx']) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd('ALLOW_DESTRUCTIVE_GIT=1 ' + c), { cwd: repo })), 'block', c);
    }
    for (const c of ['git clean -fd -ex', 'git clean -fd -e -x']) {
      assertQuietPassThrough(await runHook(HOOK, cmd('ALLOW_DESTRUCTIVE_GIT=1 ' + c), { cwd: repo }));
    }
    for (const c of ['git clean -ndx', 'git clean -fdxn', 'git clean --dry-run -fdX']) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
    const other = await runHook(HOOK, cmd('git reset --hard'), { cwd: repo });
    assert.match(other.stdout + other.stderr, /put ALLOW_DESTRUCTIVE_GIT=1 in front of the command/);
  } finally {
    rmTmp(repo);
  }
});

test('a git command is seen behind a bracket, a shell keyword, a wrapper program, a path or a line break', async () => {
  const repo = mkTmp('gg-lead-');
  try {
    const reset = 'git reset --hard';
    const led = [
      `(${reset})`, `true || { ${reset}; }`, `if true; then ${reset}; fi`, `for d in a b; do ${reset}; done`, `! ${reset}`,
      `env A=1 ${reset}`, `timeout 60 ${reset}`, `nice -n 10 ${reset}`, `sudo -u me ${reset}`, `/usr/bin/${reset}`,
      `git fetch & ${reset}`, `${reset}&`, `# don't\n${reset}\necho 'x'`, `echo "it's"; ${reset}; echo "it's"`, `cat <<EOF > f && ${reset}\nx\nEOF`, `ls # see \\\n${reset}`,
      `x="$(git log -1 --grep="fix #12")"; ${reset}`, `git commit -m "$(echo "fix (#12)")" && ${reset}`, `echo "$(a "$(b "x #1")")"; ${reset}`, `echo "$(a" ; ${reset}`, `[[ $l =~ ^(#|x) ]] && ${reset}`, 'git -P reset --hard', 'git reset \\\n  --hard', 'git reset "--hard"',
    ];
    for (const c of led) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    // The override is read in the same places.
    for (const c of [`(ALLOW_DESTRUCTIVE_GIT=1 ${reset})`, `if true; then ALLOW_DESTRUCTIVE_GIT=1 ${reset}; fi`, `env ALLOW_DESTRUCTIVE_GIT=1 ${reset}`]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
    for (const c of [`echo "(${reset})"`, `# then ${reset}`, `# run tests; then ${reset}`, `git status # (x) & ${reset}`, `git commit -F - <<\\EOF\n(${reset}) is refused\nEOF`, `git log --grep "(${reset})"`, 'git fetch >log 2>&1 && git status &>log', 'if git diff --quiet; then echo same; fi']) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
  } finally {
    rmTmp(repo);
  }
});

test('a git command is seen inside a case arm and a function body', async () => {
  const repo = tmpRepoOnBranch();
  try {
    const reset = 'git reset --hard';
    const seen = [
      `case x in x) ${reset} ;; esac`, `case "$1" in a|b) ${reset};; esac`, `case $x in (a | b) ${reset} ;; esac`,
      `case x in a) echo a ;; *) ${reset} ;; esac`, `case x in\n  a)\n    ${reset}\n    ;;\nesac`, `case x in a) echo a ;;\n  b) ${reset} ;; esac`,
      `if true; then case x in x) ${reset} ;; esac; fi`,
      `f() { ${reset}; }; f`, `f () { ${reset}; }`, `function f { ${reset}; }; f`, `function f() { ${reset}; }; f`, `f() ( ${reset} ); f`,
      `f()\n{\n  ${reset}\n}\nf`, `cd . && f() { ${reset}; }; f`,
    ];
    for (const c of seen) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    const quiet = [
      `case x in x) git status ;; esac`, `f() { git -C "$1" log -1; }; f .`, `case x in x) ALLOW_DESTRUCTIVE_GIT=1 ${reset} ;; esac`,
      `f() { ALLOW_DESTRUCTIVE_GIT=1 ${reset}; }; f`, `echo "case x in x) ${reset} ;; esac"`, `echo 'f() { ${reset}; }'`,
      `cat <<'EOF'\ncase x in x) ${reset} ;; esac\nEOF`, `(for x in a b; do echo in; done) && git status`,
    ];
    for (const c of quiet) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
  } finally {
    rmTmp(repo);
  }
});

test('what is inside a case arm or a function body does not hide the command after it', async () => {
  const main = tmpRepoOnBranch('main');
  const branch = tmpRepoOnBranch();
  try {
    const commit = 'git commit -m x';
    const reset = 'git reset --hard';
    for (const c of [
      `(cd ${branch}; case x in a) true ;; esac); ${commit}`, `f() { cd ${branch}; (make) }; ${commit}`, `f() { cd ${branch}; if true; then make; fi }; ${commit}`,
      `case "$1" in wt) cd ${branch}; ${commit} ;; main) ${reset} ;; esac`, `wt=${main}; case $1 in x) wt=${branch} ;; esac; git -C "$wt" commit -m x`,
      `(cd ${branch}; echo upper case is in caps); ${commit}`, `(cd ${branch}; for ((i=0;;i++)); do break; done); ${commit}`,
      `f() { ALLOW_DESTRUCTIVE_GIT=1 echo ok; }; ${reset}`, `case x in y) ALLOW_MAIN_COMMIT=1 true ;; esac; ${commit}`,
      `case x in x) ${commit} ;; esac`, `f() { ${commit}; }; f`,
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: main })), 'block', c);
    }
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(`go() {\ncd ${main}\n}\ngo\n${commit}`), { cwd: branch })), 'block');
    for (const c of [
      `(cd ${main}; case x in a) true ;; esac); ${commit}`, `f() { cd ${main}; (make) }; ${commit}`, `case "$1" in a) cd ${main} ;; b) ${commit} ;; esac`,
      `(cd ${main}; echo case a in b); ${commit}`, `case x in x) ${commit} ;; esac`, `f() { ${commit}; }; f`,
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: branch }));
    }
  } finally {
    rmTmp(main);
    rmTmp(branch);
  }
});

test('a chain is judged by the branch it has put itself on', async () => {
  const main = tmpRepoOnBranch('main');
  const branch = tmpRepoOnBranch();
  const commit = 'git commit -m x';
  try {
    for (const c of [
      `git switch -c new && ${commit}`, `git checkout -b new origin/main && git add a && ${commit} && git push -u origin new 2>&1 | tail -1`,
      `git switch -q -c "new" 2>&1 && ${commit} && git push -u origin HEAD`, `b=new; git switch -c "$b" && ${commit}`, `b=new; git checkout -b "$b" && ${commit}`, `git switch other && ${commit}`,
      'git push origin other', 'git push -u origin other 2>&1 | tail -3', 'git push origin main:other', 'git push origin tag v1',
      'git push --tags', 'git push origin --tags', 'git push --dry-run', 'b=other; git push origin $b',
    ]) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: main }));
    }
    for (const c of [
      `git switch -c new; ${commit}`, `git switch -c new\n${commit}`, `git switch -c new || ${commit}`, `true || git switch -c new && ${commit}`,
      `git switch -c new | cat && ${commit}`, `(git switch -c new) && ${commit}`, `git switch -c new && cd . && ${commit}`, `git switch -c new && make && ${commit}`,
      `git switch -c "$unknown" && ${commit}`, `git switch -c main && ${commit}`, `git checkout notes.md && ${commit}`, `git switch -c new && git -C ${main} commit -m x`,
      `git -C ${branch} switch -c new && ${commit}`, 'git switch -c new origin/main && git push', 'git switch -c new && git push origin',
      'git push origin HEAD', 'git push origin @', 'git push -o ci.skip origin', 'git push origin "$unknown"', 'git push origin :', "git push origin 'refs/heads/*'", 'git push --all origin',
      'git push $OPTS origin', 'o=-q; git push $o origin', 'git push "--repo=origin" origin', 'git push --follow-tags',
      'b=main; git push origin $b; b=other', 'b=other; for b in main; do git push origin $b; done', 'b=other; read b <<< main; git push origin $b',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: main })), 'block', c);
    }
    // Git's own settings can send a branch pushed by name to main.
    for (const [key, value, want] of [['push.default', 'upstream', 'block'], ['push.default', 'current', 'pass'], ['remote.origin.push', 'refs/heads/other:refs/heads/main', 'block']]) {
      execFileSync('git', ['config', key, value], { cwd: main });
      const r = await runHook(HOOK, cmd('git push -u origin other'), { cwd: main });
      if (want === 'block') assert.strictEqual(decisionOf(r), 'block', value);
      else assertQuietPassThrough(r);
      execFileSync('git', ['config', '--unset', key], { cwd: main });
    }
    for (const c of [
      `git switch main && ${commit}`, `git checkout main && git pull && git push`, `git checkout main\ngit pull\n${commit}`, 'git push "origin" "HEAD:main"', "git push origin 'main'",
      'b=main; git push origin HEAD:$b', 'git push origin HEAD:heads/main',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: branch })), 'block', c);
    }
    for (const c of [`git checkout main && git pull && git switch -c new && ${commit}`, `git checkout main && git checkout - && ${commit}`, 'git checkout main && git pull -q && git tag v1 && git push --tags', 'b=main; git push origin "fix/$b"']) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: branch }));
    }
  } finally {
    rmTmp(main);
    rmTmp(branch);
  }
});

test('a quote that never ends does not slow the guard down', async () => {
  const repo = tmpRepoOnBranch();
  try {
    for (const c of ['"' + '$()'.repeat(5000), '"$('.repeat(5000), `"$('`.repeat(5000), '"$(a) '.repeat(5000)]) {
      const started = Date.now();
      await runHook(HOOK, cmd(`${c}; git status`), { cwd: repo });
      assert.ok(Date.now() - started < 5000, c.slice(0, 12));
    }
  } finally {
    rmTmp(repo);
  }
});

test('a cd is followed to the end of its block and no further', async () => {
  const main = tmpRepoOnBranch('main');
  const branch = tmpRepoOnBranch();
  const commit = 'git commit -m x';
  try {
    for (const [from, to, inside, after] of [[main, branch, 'pass', 'block'], [branch, main, 'block', 'pass']]) {
      const cases = [
        [inside, [`cd ${to}; ${commit}`, `{ cd ${to}; ${commit}; }`, `if true; then cd ${to}; ${commit}; fi`, `{\ncd ${to}\n}\n${commit}`, `(\ncd ${to}\ncase $x in\n a) ls ;;\nesac\n${commit}\n)`, `(cd ${to} && ${commit})`, `(cd ${to} && x=$(git rev-parse HEAD) && if true; then env A=1 ${commit}; fi)`]],
        [after, [`if [ -d x ]; then cd ${to}; fi; ${commit}`, `if [ -d x ]; then\ncd ${to}\nfi\n${commit}`, `for d in a; do\ncd ${to}\ndone\n${commit}`, `case $x in\n a)\ncd ${to}\n;;\nesac\n${commit}`, `[ -d x ] || { cd ${to}; exit 1; }; ${commit}`, `(cd ${to} && ls); ${commit}`, `(cd ${to}); ${commit}`, `x=$(cd ${to} && pwd); ${commit}`, `if a; then cd ${to}; else ${commit}; fi`]],
      ];
      for (const [want, commands] of cases) {
        for (const c of commands) {
          const r = await runHook(HOOK, cmd(c), { cwd: from });
          if (want === 'block') assert.strictEqual(decisionOf(r), 'block', c);
          else assertQuietPassThrough(r);
        }
      }
    }
  } finally {
    rmTmp(main);
    rmTmp(branch);
  }
});

test('a push that deletes the remote branches this clone lacks is refused; the override clears --prune, not --mirror', async () => {
  const repo = tmpRepoOnBranch();
  try {
    const env = { ALLOW_DESTRUCTIVE_GIT: '1' };
    const prunes = ['git push origin --prune "refs/heads/*"', 'git push --prune origin', 'git push --all --prune origin'];
    for (const c of ['git push --mirror origin', 'git push --mir https://git.example/o/r.git', ...prunes]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    for (const c of prunes) assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo, env }));
    const mirror = await runHook(HOOK, cmd('git push --mirror origin'), { cwd: repo, env: { ...env, ALLOW_MAIN_COMMIT: '1' } });
    assert.strictEqual(decisionOf(mirror), 'block');
    for (const c of ['git push --mirror --dry-run origin', 'git push -n --prune origin', 'git push --prune origin feature-x', 'git push --progress origin feature-x', 'git push origin mirror', 'git fetch --prune origin']) {
      assertQuietPassThrough(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
  } finally {
    rmTmp(repo);
  }
});

test('ALLOW_MAIN_COMMIT=1 on one git command does not end the check of the next', async () => {
  const repo = tmpRepoOnBranch();
  try {
    const env = { ALLOW_MAIN_COMMIT: '1' };
    for (const c of ['git push origin main && git prune', 'git push origin main && git reset --hard']) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo, env })), 'block', c);
    }
    assertPreToolUseAllow(await runHook(HOOK, cmd('git push origin main && git status'), { cwd: repo, env }));
  } finally {
    rmTmp(repo);
  }
});

test('allows a plain non-forced push and a same-name refspec push', async () => {
  const noRepo = mkTmp('gg-pushplain-');
  try {
    for (const c of ['git push origin feature-x', 'git push origin feature:feature']) {
      const payload = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, payload, { cwd: noRepo }));
    }
  } finally {
    rmTmp(noRepo);
  }
});

test('a non-forced push to main:main is still blocked, but via the existing protected-branch path (ALLOW_MAIN_COMMIT), not the new destructive rules', async () => {
  const { reasonOf } = require('./lib/harness');
  const blocked = await runHook(HOOK, cmd('git push origin main:main'));
  assert.strictEqual(decisionOf(blocked), 'block');
  const reason = reasonOf(blocked) || '';
  assert.ok(/targeting main via refspec/.test(reason), 'expected the 3a protected-branch message, got: ' + reason);
  // ALLOW_DESTRUCTIVE_GIT=1 must NOT clear this on its own -- it's gated by
  // ALLOW_MAIN_COMMIT, not the destructive-git escape (this command never trips
  // either of the two new DESTRUCTIVE_GIT rules: no --delete/-d/:ref, no `+`).
  const stillBlocked = await runHook(HOOK, cmd('git push origin main:main'), { env: { ALLOW_DESTRUCTIVE_GIT: '1' } });
  assert.strictEqual(decisionOf(stillBlocked), 'block');
  const escaped = await runHook(HOOK, cmd('git push origin main:main'), { env: { ALLOW_MAIN_COMMIT: '1' } });
  assertPreToolUseAllow(escaped); // 3a's escape emits the allow() schema, not raw pass-through
});

// git push --delete/:ref/+refspec targeting a PROTECTED branch trips the new
// DESTRUCTIVE_GIT rule FIRST (section 2 runs before 3a), so ALLOW_DESTRUCTIVE_GIT=1
// alone clears rule 2 but the command then falls through to 3a's own
// protected-branch check, which still denies until ALLOW_MAIN_COMMIT=1 is ALSO
// set. Deleting/force-pushing main needs both acknowledgements; either escape
// alone is insufficient, and that is intentional layering, not a bug.
test('git push --delete/:ref/+refspec targeting main needs BOTH ALLOW_DESTRUCTIVE_GIT and ALLOW_MAIN_COMMIT to clear', async () => {
  for (const c of ['git push --delete origin main', 'git push origin :main', 'git push origin +main']) {
    const blocked = await runHook(HOOK, cmd(c));
    assert.strictEqual(decisionOf(blocked), 'block', c);
    assertPreToolUseDeny(blocked);

    // ALLOW_DESTRUCTIVE_GIT alone clears rule 2 but 3a still denies (protected branch).
    const partial = await runHook(HOOK, cmd(c), { env: { ALLOW_DESTRUCTIVE_GIT: '1' } });
    assert.strictEqual(decisionOf(partial), 'block', c + ' (ALLOW_DESTRUCTIVE_GIT alone)');

    // ALLOW_MAIN_COMMIT alone never reaches 3a's check -- rule 2 denies first.
    const partial2 = await runHook(HOOK, cmd(c), { env: { ALLOW_MAIN_COMMIT: '1' } });
    assert.strictEqual(decisionOf(partial2), 'block', c + ' (ALLOW_MAIN_COMMIT alone)');

    // Both together clear it -- 3a's escape emits the allow() schema (not raw pass-through).
    const escaped = await runHook(HOOK, cmd(c), { env: { ALLOW_DESTRUCTIVE_GIT: '1', ALLOW_MAIN_COMMIT: '1' } });
    assertPreToolUseAllow(escaped);
  }
});

// --- rule 5: AI attribution trailers written into the message (dotfiles#823) ---
// The attribution setting governs only the trailer Claude Code appends itself;
// a trailer handed to the model by a prompt or an instruction template lands
// verbatim. The planted negative is the heredoc case: comment out the rule-5
// block in git-guard.js and it is the one assertion here that flips, while the
// human co-author and trailer-free commits stay pass-through.
test('blocks a commit whose message carries an AI attribution trailer; human co-authors and trailer-free commits pass', async () => {
  const repo = mkTmp('gg-trailer-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args) => execFileSync('git', args, { cwd: repo, stdio: 'pipe', env: gitEnv });
    git(['init', '-q']);
    git(['config', 'user.email', 't@example.com']);
    git(['config', 'user.name', 'tester']);
    git(['checkout', '-q', '-b', 'feature/trailer']);
    const heredoc = "git commit -F - <<'EOF'\nfeat: x\n\nCo-Authored-By: Claude Opus 4.7 <noreply@anthropic.com>\nEOF";
    const blocked = await runHook(HOOK, cmd(heredoc), { cwd: repo });
    assert.strictEqual(decisionOf(blocked), 'block', 'heredoc trailer must be denied');
    assertPreToolUseDeny(blocked);
    // The exact smaug shape (2026-08-20): byline + versioned trailer from a template.
    const smaug = "git commit -m \"docs: process 43 Twitter bookmarks\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)\n\nCo-Authored-By: Claude Fable 5 <noreply@anthropic.com>\"";
    assert.strictEqual(decisionOf(await runHook(HOOK, cmd(smaug), { cwd: repo })), 'block', 'smaug template shape');
    for (const c of [
      'git commit -m "feat: x" --trailer "Co-authored-by: Codex <codex@openai.com>"',
      'git commit --trailer "Co-authored-by=Claude <noreply@example.com>"', // git's key=value form
      'git commit -m "feat: x\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"',
      'git commit -m "feat: x\n\nCo-authored-by: Cursor <cursoragent@cursor.com>"',
      'cd . && git commit -q -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
      // Global options before the subcommand must not hide it (2026-09-01 vet).
      'git -c commit.gpgsign=false commit -m "feat: x" -m "Co-Authored-By: Claude <noreply@anthropic.com>"',
      'git --no-pager commit -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
      // merge -m creates a commit object too.
      'git merge --no-ff feature/y -m "Co-Authored-By: Claude <noreply@anthropic.com>"',
      // Vendor names / addresses outside the product list.
      'git commit -m "feat: x" -m "Co-Authored-By: Anthropic <hi@anthropic.com>"',
      'git commit -m "feat: x" -m "Co-Authored-By: GPT-5 <noreply@example.com>"',
      'git commit -m "feat: x" -m "Co-Authored-By: Devin <devin@cognition.ai>"',
      'git commit -m "feat: x" -m "Co-Authored-By: Happy <yesreply@happy.engineering>"',
      // The escape token inside the message body must not disarm the rule.
      'git commit -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>\nALLOW_AI_TRAILER=1 is mentioned in prose"',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    // The deny text names the trailer but never echoes an address.
    const named = await runHook(HOOK, cmd('git commit -m "feat: x" -m "Co-Authored-By: Claude Smith <claude.smith@example.com>"'), { cwd: repo });
    assert.strictEqual(decisionOf(named), 'block');
    assert.ok(!JSON.stringify(named).includes('claude.smith@'), 'deny text must not echo the address');
    // Human co-authors (including first names that are also assistant names but
    // with a non-vendor address), plain commits, prose about the convention, and
    // non-commit commands mentioning the trailer all pass.
    for (const c of [
      'git commit -m "feat: x\n\nCo-authored-by: Jane Doe <jane@example.com>"',
      'git commit -m "feat: x\n\nCo-authored-by: Devin Smith <devin@example.com>"',
      'git commit -m "feat: x"',
      'git commit -m "docs: note that noreply@anthropic.com trailers and the Co-Authored-By: Claude convention are denied by rule 5"',
      'echo "Co-Authored-By: Claude <noreply@anthropic.com>" > notes.txt',
      'git log --format=%B | grep -c "Co-Authored-By: Claude"',
    ]) {
      const payload = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, payload, { cwd: repo }));
    }
    // Escape hatch skips rule 5 only; the rest of the guard still runs. Env form,
    // leading inline form, and inline form after a `cd &&` all count.
    const payload = cmd(heredoc);
    assertQuietPassThrough(await runHook(HOOK, payload, { cwd: repo, env: { ALLOW_AI_TRAILER: '1' } }));
    for (const c of [
      'ALLOW_AI_TRAILER=1 git commit -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
      'cd . && ALLOW_AI_TRAILER=1 git commit -m "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
    ]) {
      const p = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, p, { cwd: repo }));
    }
    // PR and issue bodies are covered too (dotfiles#840): the byline in a
    // `--body` came from a template, and attribution.pr="" cannot see it.
    for (const c of [
      'gh pr create --title "fix: x" --body "Summary\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"',
      'gh pr comment 123 --body "Reviewed.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"',
      'gh issue comment 9 --body "Co-Authored-By: Claude <noreply@anthropic.com>"',
      'gh pr merge 5 --squash --body "docs\n\nCo-Authored-By: Claude Fable 5 <noreply@anthropic.com>"',
      // Non-first line of a multi-line script, and the generic gh api form.
      'git push\ngh pr create --title "fix: x" --body "Summary\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"',
      'gh api repos/o/r/pulls -f title=x -f body="🤖 Generated with [Claude Code](https://claude.com/claude-code)"',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    for (const c of [
      'gh pr view 123 --json body',
      'gh pr create --title "fix: x" --body "Summary of the change"',
      'echo "gh pr create --body \\"Generated with [Claude Code]\\""',
    ]) {
      const p = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, p, { cwd: repo }));
    }
  } finally {
    rmTmp(repo);
  }
});

// --- escapes are parsed, not grepped (dotfiles#840) ---------------------------
// Each ALLOW_* token must count only as a real env var or an assignment leading
// a segment. Planted negatives: the token inside a commit body, a heredoc or a
// trailing comment previously disarmed the rule; with escapeLeads reverted to
// the substring test every "must deny" case here allows again.
test('ALLOW_* escapes count only as leading env assignments, never as text inside the command', async () => {
  const repo = mkTmp('gg-escape-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args) => execFileSync('git', args, { cwd: repo, stdio: 'pipe', env: gitEnv });
    git(['init', '-q']);
    git(['config', 'user.email', 't@example.com']);
    git(['config', 'user.name', 'tester']);
    git(['checkout', '-q', '-b', 'main']);
    // Legitimate spellings seen in 60 days of transcripts still escape (allow
    // schema for the main rule): leading, after `;` / `&&`, on its own line,
    // and `export`ed earlier in the same command.
    for (const c of [
      'ALLOW_MAIN_COMMIT=1 git commit -m x',
      'git remote -v; echo "---"; ALLOW_MAIN_COMMIT=1 git commit -am msg',
      'cd . && ALLOW_MAIN_COMMIT=1 git commit -m x',
      'git status\nALLOW_MAIN_COMMIT=1 git commit -m x',
      'export ALLOW_MAIN_COMMIT=1 && git commit -m x',
      'export ALLOW_MAIN_COMMIT=1\ngit commit -m x',
    ]) {
      assertPreToolUseAllow(await runHook(HOOK, cmd(c), { cwd: repo }));
    }
    // Planted negatives: the token as message text or comment must NOT escape.
    for (const c of [
      'git commit -m "feat: x\n\nALLOW_MAIN_COMMIT=1 is mentioned in prose"',
      "git commit -F - <<'EOF'\nfeat: x\n\nALLOW_MAIN_COMMIT=1 mentioned here\nEOF",
      'git commit -m x # ALLOW_MAIN_COMMIT=1',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
    // History-loss and config-exec escapes: same grammar.
    for (const c of ['cd . && ALLOW_DESTRUCTIVE_GIT=1 git reset --hard HEAD~1', 'ALLOW_GIT_CONFIG_EXEC=1 git config core.hooksPath /tmp/x']) {
      const p = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, p, { cwd: repo }));
    }
    for (const c of [
      'git reset --hard HEAD~1 # note: ALLOW_DESTRUCTIVE_GIT=1 is mentioned in this ticket',
      'git config core.hooksPath /tmp/x # ALLOW_GIT_CONFIG_EXEC=1',
      'git push --force origin main # ALLOW_DESTRUCTIVE_GIT=1 ALLOW_MAIN_COMMIT=1',
    ]) {
      assert.strictEqual(decisionOf(await runHook(HOOK, cmd(c), { cwd: repo })), 'block', c);
    }
  } finally {
    rmTmp(repo);
  }
});

// Identity overrides are deliberately NOT a rule: 60 days of transcripts hold
// 114 agent commits under scoped `-c user.*` identities (dotfiles#840). Pin
// that a scoped-identity commit on a feature branch stays pass-through so a
// future rule cannot land without changing this test on purpose.
test('scoped identity overrides on a feature branch stay pass-through (not a rule, by measurement)', async () => {
  const repo = mkTmp('gg-identity-');
  try {
    const gitEnv = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_SYSTEM: '/dev/null', GIT_CONFIG_NOSYSTEM: '1' };
    const git = (args) => execFileSync('git', args, { cwd: repo, stdio: 'pipe', env: gitEnv });
    git(['init', '-q']);
    git(['config', 'user.email', 't@example.com']);
    git(['config', 'user.name', 'tester']);
    git(['checkout', '-q', '-b', 'feature/identity']);
    for (const c of [
      'git -c user.name="Someone" -c user.email=someone@example.com commit -m x',
      'git config user.email t@example.com && git config user.name tester',
    ]) {
      const p = cmd(c);
      assertQuietPassThrough(await runHook(HOOK, p, { cwd: repo }));
    }
  } finally {
    rmTmp(repo);
  }
});
