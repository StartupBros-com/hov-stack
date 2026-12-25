'use strict';
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');

// Not otherwise used: the require re-points this process's HOME at a throwaway
// sandbox (issue #526). run() below executes IN-PROCESS, and a deny appends a
// papercut record under os.homedir() — without this, into the LIVE store. CI
// also invokes this file directly, bypassing run.sh's suite-wide sandbox, so
// the require is load-bearing there too.
require('./lib/harness');

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'route-guard-'));
const resolver = path.join(tmp, 'resolver.py');
fs.writeFileSync(resolver, `
import json, os, sys
repo = sys.argv[sys.argv.index('--repo') + 1]
results = json.loads(os.environ['ROUTE_RESULTS'])
print(json.dumps(results.get(repo, results['*'])))
`);
process.env.REPO_ROUTE_RESOLVER = resolver;
const { run } = require('../PreToolUse/canonical-worktree-route-guard.js');

const call = (result, toolInput = { name: 'new-work' }, cwd = tmp, subjects = {}) => {
  process.env.ROUTE_RESULTS = JSON.stringify({ '*': result, [cwd]: result, ...subjects });
  return JSON.parse(run(JSON.stringify({ cwd, tool_input: toolInput })));
};
const unchanged = (cwd, toolInput) => JSON.parse(JSON.stringify({ cwd, tool_input: toolInput }));
const denied = (value) => value.hookSpecificOutput?.permissionDecision === 'deny';

let input = { name: 'new-work' };
let value = call({ classification: 'canonical', route: 'r', mode: 'observe' }, input);
assert.deepStrictEqual(value, unchanged(tmp, input), 'observe must be silent');
value = call({ classification: 'canonical', route: 'r', mode: 'warn' });
assert.strictEqual(value.hookSpecificOutput.permissionDecision, 'allow', 'warn must allow with advisory');
value = call({ classification: 'canonical', route: 'r', mode: 'enforce', canonical_path: '/canonical' });
assert(denied(value), 'enforce rejects direct new creation even on canonical host');
{
  const reason = value.hookSpecificOutput.permissionDecisionReason;
  assert(reason.includes('from /canonical run ~/.claude/scripts/wt-new.sh <repo> <slug>'), 'enforce denial names the command and where to run it');
  assert(reason.includes('EnterWorktree with path set to'), 'enforce denial names the allowed entry form');
  assert(!reason.includes('EnterWorktree is not allowed here'), 'enforce denial must not claim every EnterWorktree is refused');
}

input = { path: '/canonical/.claude/worktrees/x' };
value = call(
  { classification: 'unhosted' },
  input,
  tmp,
  { [input.path]: { classification: 'canonical-sibling', route: 'r', mode: 'enforce', canonical_path: '/canonical' } },
);
assert.deepStrictEqual(value, unchanged(tmp, input), 'canonical sibling entry must remain allowed');

input = { path: '../independent/.claude/worktrees/x' };
value = call(
  { classification: 'unhosted' },
  input,
  '/parent/workspace',
  { '/parent/independent/.claude/worktrees/x': { classification: 'noncanonical-independent-clone', route: 'r', mode: 'enforce', canonical_path: '/canonical' } },
);
assert(denied(value), 'existing entry must resolve its target against cwd instead of laundering through a parent workspace');

value = call({ classification: 'canonical-sibling', route: 'r', mode: 'observe', canonical_missing: true });
assert(denied(value), 'missing launchpad suppresses new creation even during observe rollout');
input = { path: '/surviving/sibling' };
value = call(
  { classification: 'unhosted' },
  input,
  tmp,
  { [input.path]: { classification: 'canonical-sibling', route: 'r', mode: 'enforce', canonical_missing: true } },
);
assert.deepStrictEqual(value, unchanged(tmp, input), 'missing launchpad still permits existing sibling resumption');
input = { path: '/independent' };
value = call(
  { classification: 'unhosted' },
  input,
  tmp,
  { [input.path]: { classification: 'noncanonical-independent-clone', route: 'r', mode: 'observe', canonical_missing: true } },
);
assert(denied(value), 'missing launchpad blocks independent-clone entry even during observe rollout');

value = call({ classification: 'unregistered', route: 'r', mode: 'enforce', authority_registered: false });
assert(denied(value), 'portable enforce must close direct work before host authority bootstrap');
value = call({ classification: 'unregistered', route: 'r', mode: 'warn', authority_registered: false });
assert.strictEqual(value.hookSpecificOutput.permissionDecision, 'allow', 'portable warn must advise while allowing');
input = { name: 'new-work' };
value = call({ classification: 'unregistered' }, input);
assert.deepStrictEqual(value, unchanged(tmp, input), 'policy-unmatched repository must remain untouched');
value = call({ classification: 'unhosted' }, input);
assert.deepStrictEqual(value, unchanged(tmp, input), 'unhosted repository must remain untouched');
value = call({ classification: 'unverified', error: 'bad state' });
assert(denied(value), 'resolver errors fail closed');
value = call({ classification: 'future-route-state', route: 'r', mode: 'observe' });
assert(denied(value), 'unknown resolver classifications must fail closed');
assert(denied(JSON.parse(run('{'))), 'malformed hook input must fail closed');
assert(denied(JSON.parse(run('null'))), 'non-object hook input must fail closed');

// Entering a worktree cuts off the shell of helpers that did not start in it (claude-code#98307).
{
  const now = new Date().toISOString();
  const session = path.join(tmp, 'projects', 'p', 's-1');
  const worktree = path.join(tmp, 'wt');
  fs.mkdirSync(worktree, { recursive: true });
  const running = { type: 'assistant', timestamp: now, cwd: tmp, message: { stop_reason: 'tool_use', content: [] } };
  const enter = (helpers, toolInput = { path: worktree }, extra = {}) => {
    fs.rmSync(session, { recursive: true, force: true });
    for (const [i, h] of helpers.entries()) {
      const file = path.join(session, 'subagents', h.flow ? 'workflows/wf_1' : '', `agent-a${i}.jsonl`);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      const start = JSON.stringify({ type: 'user', timestamp: now, cwd: tmp, message: { content: 'go' } });
      fs.writeFileSync(file, `${start}\n${JSON.stringify({ ...running, ...h.last })}\n`);
      if (h.meta) fs.writeFileSync(file.replace(/\.jsonl$/, '.meta.json'), JSON.stringify(h.meta));
      if (h.after) fs.appendFileSync(file, h.after);
      if (h.quietMin) { const t = Date.now() / 1000 - h.quietMin * 60; fs.utimesSync(file, t, t); }
    }
    process.env.ROUTE_RESULTS = JSON.stringify({ '*': { classification: 'unhosted' } });
    return JSON.parse(run(JSON.stringify({ cwd: tmp, transcript_path: `${session}.jsonl`, tool_input: toolInput, ...extra })));
  };
  const reason = (out) => out.hookSpecificOutput?.permissionDecisionReason ?? '';

  value = enter([{ meta: { description: 'read 331-385' } }, { flow: true, meta: { description: 'ci-flakes' } }]);
  assert(denied(value), 'running helpers elsewhere refuse the entry');
  assert(reason(value).includes('2 helpers') && reason(value).includes('"read 331-385"') && reason(value).includes('"ci-flakes"'), 'the refusal names them');
  assert(denied(enter([{}], { name: 'new' })), 'a new worktree is one no helper started in');
  const read = (text) => ({ type: 'user', message: { content: [{ type: 'tool_result', content: text }] } });
  const note = `${JSON.stringify({ type: 'attachment', timestamp: now })}\n`;
  for (const [why, helper] of [
    ['in a long command', { quietMin: 25 }],
    ['that read the words of an interruption', { last: read('[Request interrupted by user]') }],
    ['whose last result is longer than the tail', { last: read('x'.repeat(3 << 20)) }],
    ['with a note of the harness after its call', { after: note }],
  ]) assert(denied(enter([helper])), `a helper ${why} is still running`);

  for (const [why, helper, toolInput, extra] of [
    ['a helper in the worktree being entered', { last: { cwd: worktree } }],
    ['a helper in a worktree of its own', { meta: { worktreePath: '/w' } }],
    ['a helper without a shell', { meta: { agentType: 'lean-reader' } }],
    ['a finished helper', { meta: { finished: true } }],
    ['a helper that gave its answer', { last: { message: { stop_reason: 'end_turn' } } }],
    ['a workflow agent that gave its answer', { flow: true, last: { type: 'user', toolEndsTurn: true, message: { content: [] } } }],
    ['a stopped helper', { last: { type: 'user', message: { content: [{ type: 'text', text: '[Request interrupted by user]' }] } } }],
    ['a helper gone quiet after a result', { last: read('ok'), quietMin: 20 }],
    ['a helper gone quiet in a command', { quietMin: 40 }],
    ['a finished helper with a note after its answer', { last: { message: { stop_reason: 'end_turn' } }, after: note }],
    ['an entry by a helper itself', {}, undefined, { agent_id: 'a9' }],
  ]) assert(!denied(enter([helper], toolInput, extra)), `${why} does not refuse the entry`);
  assert(!denied(enter([])), 'no helpers, no refusal');
}
console.log('ok — canonical worktree route guard');
