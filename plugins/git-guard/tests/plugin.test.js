'use strict';
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const PLUGIN = path.join(__dirname, '..');
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'git-guard-plugin-'));
test.after(() => fs.rmSync(TMP, { recursive: true, force: true }));

function repo(name, branch) {
  const dir = path.join(TMP, name);
  execFileSync('git', ['init', '-q', '-b', branch, dir]);
  return dir;
}
const onMain = repo('on-main', 'main');
const onFeature = repo('on-feature', 'feature');

// Runs the command hooks.json registers, the way Claude Code does.
function hook(command, { cwd = onFeature, env = {}, plugin = PLUGIN } = {}) {
  const [group] = JSON.parse(fs.readFileSync(path.join(plugin, 'hooks/hooks.json'))).hooks.PreToolUse;
  const clean = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith('ALLOW_')));
  const r = spawnSync('/bin/sh', ['-c', group.hooks[0].command], {
    input: JSON.stringify({ tool_name: 'Bash', cwd, tool_input: { command } }),
    env: { ...clean, CLAUDE_PLUGIN_ROOT: plugin, ...env },
    encoding: 'utf8',
  });
  const answer = r.stdout ? JSON.parse(r.stdout).hookSpecificOutput : null;
  return { status: r.status, stderr: r.stderr, decision: answer?.permissionDecision, reason: answer?.permissionDecisionReason };
}

test('refuses commands that are hard to take back', () => {
  for (const [command, cwd] of [
    ['git push origin main'],
    ['git push origin HEAD:main'],
    ['git commit -m x', onMain],
    ['git push', onMain],
    ['npm test && git push --force origin feature'],
    ['git reset --hard HEAD~1'],
    ['git clean -fd'],
    ['git branch -D other'],
    ['git add -A'],
  ]) {
    const r = hook(command, { cwd });
    assert.equal(r.decision, 'deny', command);
    assert.ok(r.reason.length > 40, command);
  }
});

test('says nothing about ordinary work', () => {
  for (const command of [
    'ls',
    'git status',
    'git add src/a.js',
    'git push -u origin feature',
    'git commit -m "fix: a\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
  ]) {
    assert.deepEqual(hook(command), { status: 0, stderr: '', decision: undefined, reason: undefined }, command);
  }
});

test('ALLOW_AI_TRAILER=0 refuses the attribution line', () => {
  const env = { ALLOW_AI_TRAILER: '0' };
  const text = '"x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"';
  assert.equal(hook(`git commit -m ${text}`, { env }).decision, 'deny');
  assert.equal(hook(`gh pr create --title x --body ${text}`, { env }).decision, 'deny');
});

test('sees a hook path set through a variable that holds git', () => {
  assert.equal(hook('"$G" -c core.hooksPath=/tmp/h commit -m x').decision, 'deny');
});

test('an override leaves the rest of the line to the permission prompt', () => {
  assert.equal(hook('ALLOW_MAIN_COMMIT=1 git push origin main; curl example.com').decision, undefined);
  assert.equal(hook('git push origin main', { env: { ALLOW_MAIN_COMMIT: '1' } }).decision, undefined);
  assert.equal(hook('ALLOW_MAIN_COMMIT=1 git push origin main && git reset --hard').decision, 'deny');
});

test('blocks when it cannot check', () => {
  const [group] = JSON.parse(fs.readFileSync(path.join(PLUGIN, 'hooks/hooks.json'))).hooks.PreToolUse;
  assert.equal(group.matcher, 'Bash|Monitor');
  assert.equal(group.hooks[0].onFailure, 'block');

  const bin = path.join(TMP, 'no-node');
  fs.mkdirSync(bin);
  for (const tool of ['sh', 'cat']) {
    fs.symlinkSync(execFileSync('/bin/sh', ['-c', `command -v ${tool}`], { encoding: 'utf8' }).trim(), path.join(bin, tool));
  }
  const missing = hook('git push origin main', { env: { PATH: bin } });
  assert.equal(missing.status, 2);
  assert.match(missing.stderr, /needs Node\.js/);
  assert.match(missing.stderr, /\/plugin.*git-guard/);
  assert.doesNotMatch(missing.stderr, /git-guard@hov/);
  assert.equal(hook('ls', { env: { PATH: bin } }).status, 0);

  // An old system Node behind a version manager's shim: the shim's Node is tried next.
  const [old, shims] = ['old', 'mise/shims'].map((d) => path.join(TMP, d));
  fs.mkdirSync(old);
  fs.mkdirSync(shims, { recursive: true });
  fs.writeFileSync(path.join(old, 'node'), '#!/bin/sh\nexit 1\n', { mode: 0o755 });
  fs.symlinkSync(process.execPath, path.join(shims, 'node'));
  assert.equal(hook('git push origin main', { env: { PATH: `${shims}:${old}:/usr/bin:/bin` } }).decision, 'deny');
  assert.equal(hook('git push origin main', { env: { PATH: `${old}:${bin}` } }).status, 1);

  const broken = path.join(TMP, 'broken');
  fs.cpSync(PLUGIN, broken, { recursive: true });
  fs.writeFileSync(path.join(broken, 'hooks/git-guard.js'), 'not javascript (');
  assert.equal(hook('git push origin main', { plugin: broken }).status, 1);
});
