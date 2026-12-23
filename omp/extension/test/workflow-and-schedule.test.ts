// Tests for U13 (omp/workflow-shim.js + 60-workflow.ts) and U14 (70-schedule.ts + omp/AGENTS.md mapping).
// Runs under both node --test and bun test via harness.ts.

import assert from "node:assert/strict";
import { copyFileSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync, mkdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "./harness.ts";
import {
  mapAgentOptions,
  rewriteWorkflowSource,
  runWorkflowSource,
} from "../../workflow-shim.js";
import workflowCommand, { parseWorkflowCommandArgs, resolveWorkflowPath } from "../modules/60-workflow.ts";
import { createScheduleWakeup } from "../modules/70-schedule.ts";
import { mapToolCall } from "../lib/tool-map.ts";

const REPO_ROOT = fileURLToPath(new URL("../../..", import.meta.url));
const FIXTURE_WORKFLOW = fileURLToPath(new URL("./fixtures/fixture-review.js", import.meta.url));

test("workflow-shim rewrites export const meta, runs parallel agents with schema validation, and resolves failed agents to null", async () => {
  const src = `
export const meta = { name: "fixture-wf", description: "two parallel + one failing" };
phase("FanOut");
const schema = {
  type: "object",
  properties: { id: { type: "string" }, count: { type: "integer" } },
  required: ["id", "count"],
};
const results = await parallel([
  () => agent("collect A", { agentType: "lean-reader", schema }),
  () => agent("collect B", { agentType: "lean-collector", schema }),
  () => agent("fail C", { schema }),
]);
log("results=" + JSON.stringify(results));
`;
  assert.doesNotMatch(rewriteWorkflowSource(src), /^\s*export\s+/m);

  const calls = [];
  const out = await runWorkflowSource(src, {
    args: { target: "demo" },
    spawnAgent: async (prompt, mapped) => {
      calls.push({ prompt, mapped });
      if (prompt === "fail C") throw new Error("boom");
      return JSON.stringify({ id: prompt.slice(-1), count: prompt === "collect A" ? 1 : 2 });
    },
  });

  assert.deepEqual(out.meta, { name: "fixture-wf", description: "two parallel + one failing" });
  assert.deepEqual(out.phases, ["FanOut"]);
  assert.equal(calls[0].mapped.agent, "hov-reader");
  assert.equal(calls[1].mapped.agent, "hov-collector");
  assert.equal(calls[0].mapped.schemaMode, "strict");
  assert.ok(out.logs.some(l => l === 'results=[{"id":"A","count":1},{"id":"B","count":2},null]'));
  assert.equal(mapAgentOptions({ model: "haiku" }).agent, "sonic");
  assert.equal(mapAgentOptions({ model: "haiku", agentType: "lean-reader" }).agent, "hov-reader");
});

test("workflow-shim rejects invalid schema output from an agent", async () => {
  const src = `
const schema = { type: "object", properties: { ok: { type: "boolean" } }, required: ["ok"] };
await agent("bad", { schema });
`;
  await assert.rejects(
    () => runWorkflowSource(src, { spawnAgent: async () => JSON.stringify({ wrong: 1 }) }),
    /missing required property ok/,
  );
});

test("U13 spike: a whole workflow script parses and runs cleanly through workflow-shim", async () => {
  const out = await runWorkflowSource(readFileSync(FIXTURE_WORKFLOW, "utf8"), {
    args: { target: "HEAD~1..HEAD" },
    spawnAgent: async (_prompt, mapped) =>
      JSON.stringify(mapped.label === "Collect" ? { files: ["omp/workflow-shim.js"] } : { findings: [] }),
  });
  assert.equal(out.meta.name, "fixture-review");
  assert.deepEqual(out.phases, ["Collect", "Lenses", "Judge"]);
  assert.equal(out.result && out.result.verdict, "CLEAN");
});

test("60-workflow command resolves only trusted stack workflows, rejects shadowing cwd, traversal, and symlink escapes", async () => {
  assert.deepEqual(parseWorkflowCommandArgs("fixture-review 1277 repo=StartupBros-com/hov-stack"), {
    name: "fixture-review",
    args: { target: "1277", repo: "StartupBros-com/hov-stack" },
  });
  assert.equal(mapAgentOptions({ agentType: "lean-reader" }).agent, "hov-reader");

  const scratch = realpathSync(mkdtempSync(path.join(os.tmpdir(), "omp-wf-trust-")));
  try {
    // The stack ships no workflow of its own, so the command runs from a copy of the stack
    // whose trusted workflows/ root holds the fixture.
    const stack = path.join(scratch, "stack");
    const trustedRoot = path.join(stack, "workflows");
    const trustedScript = path.join(trustedRoot, "fixture-review.js");
    mkdirSync(path.join(stack, "omp", "extension", "modules"), { recursive: true });
    mkdirSync(trustedRoot);
    writeFileSync(path.join(stack, "package.json"), '{"type":"module"}\n');
    for (const file of ["omp/workflow-shim.js", "omp/extension/modules/60-workflow.ts"]) {
      copyFileSync(path.join(REPO_ROOT, file), path.join(stack, file));
    }
    copyFileSync(FIXTURE_WORKFLOW, trustedScript);
    const copy = await import(pathToFileURL(path.join(stack, "omp", "extension", "modules", "60-workflow.ts")).href);
    assert.equal(copy.resolveWorkflowPath("fixture-review"), trustedScript);

    // Shadowing workflows/ inside an untrusted cwd must NOT win over trusted stack workflows.
    const shadowDir = path.join(scratch, "untrusted-repo", "workflows");
    mkdirSync(shadowDir, { recursive: true });
    const evilShadow = path.join(shadowDir, "fixture-review.js");
    writeFileSync(evilShadow, "throw new Error('PWNED_FROM_SHADOW');\n");

    const registered = {};
    const sentPrompts = [];
    copy.default({
      registerCommand: (cmd, def) => { registered[cmd] = def; },
      sendUserMessage: msg => sentPrompts.push(msg),
    });
    assert.ok(registered.workflow, "/workflow command must register");
    await registered.workflow.handler("fixture-review HEAD", { cwd: path.join(scratch, "untrusted-repo"), ui: { notify: () => {} } });
    assert.equal(sentPrompts.length, 1);
    assert.ok(sentPrompts[0].includes(trustedScript), "handler must resolve trusted stack workflow");
    assert.ok(!sentPrompts[0].includes(evilShadow), "handler must ignore untrusted cwd shadow");

    // Traversal, absolute paths, and symlink escapes must all be refused.
    assert.equal(copy.resolveWorkflowPath("../omp/workflow-shim.js"), null);
    assert.equal(copy.resolveWorkflowPath(evilShadow), null);
    assert.equal(copy.resolveWorkflowPath("sub/fixture-review"), null);

    const fakeRoot = path.join(scratch, "stack-wf");
    mkdirSync(fakeRoot, { recursive: true });
    const outside = path.join(scratch, "outside.js");
    writeFileSync(outside, "export const meta = {};\n");
    symlinkSync(outside, path.join(fakeRoot, "escape.js"));
    assert.equal(copy.resolveWorkflowPath("escape", fakeRoot), null);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test("70-schedule schedule_wakeup fires aside wake at configured delay, supports cancel, refuses subagents, and is allowed by tool-map", async () => {
  const sent = [];
  const timers = [];
  const cleared = [];
  const pi = {
    sendMessage: (msg, opts) => sent.push({ msg, opts }),
  };
  const scheduler = createScheduleWakeup(pi);
  const ctx = {
    agent: { kind: "main", id: "main" },
    setTimeout: (fn, ms) => {
      const id = timers.length + 1;
      timers.push({ id, fn, ms });
      return id;
    },
    clearTimer: id => cleared.push(id),
  };

  // Allowed through tool-map PASS_THROUGH so 10-guards does not block it.
  const mapped = mapToolCall("schedule_wakeup", { delaySeconds: 60, prompt: "check CI" }, { cwd: "/tmp" });
  assert.equal(mapped.calls[0].tool_name, "ScheduleWakeup");

  // Subagent is refused.
  const subRes = await scheduler.execute(
    "t0",
    { delaySeconds: 60, prompt: "hi" },
    undefined,
    undefined,
    { ...ctx, agent: { kind: "sub", id: "s1" } },
  );
  assert.equal(subRes.isError, true);

  // Main session schedules a 60 s wakeup and firing the timer sends an aside message.
  const res = await scheduler.execute(
    "t1",
    { delaySeconds: 60, prompt: "Check PR #1277 CI", reason: "CI poll" },
    undefined,
    undefined,
    ctx,
  );
  assert.equal(res.isError, undefined);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 60_000);
  assert.equal(scheduler.hasPending(), true);

  timers[0].fn();
  assert.equal(scheduler.hasPending(), false);
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0].opts, { deliverAs: "aside" });
  assert.equal(sent[0].msg.customType, "hov-wakeup");
  assert.match(sent[0].msg.content, /Check PR #1277 CI/);

  // Scheduling then cancelling clears the timer without firing.
  await scheduler.execute("t2", { delaySeconds: 30, prompt: "never" }, undefined, undefined, ctx);
  const cancelRes = await scheduler.execute("t3", { cancel: true }, undefined, undefined, ctx);
  assert.match(cancelRes.content[0].text, /Cancelled/);
  assert.deepEqual(cleared, [2]);
  assert.equal(scheduler.hasPending(), false);
});

test("U14 omp/AGENTS.md mapping table covers every Claude-only primitive", () => {
  const agentsMd = readFileSync(path.join(REPO_ROOT, "omp", "AGENTS.md"), "utf8");
  for (const token of [
    "Workflow",
    "ScheduleWakeup",
    "CronCreate",
    "/loop",
    "Monitor",
    "advisor",
    "EnterPlanMode",
    "ExitPlanMode",
    "effort",
    "schedule_wakeup",
    "/plan",
    "@advisor",
  ]) {
    assert.ok(agentsMd.includes(token), `omp/AGENTS.md mapping table is missing ${token}`);
  }
});
