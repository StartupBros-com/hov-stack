// Tests for U13 (omp/workflow-shim.js + 60-workflow.ts) and U14 (70-schedule.ts + omp/AGENTS.md mapping).
// Runs under both node --test and bun test via harness.ts.

import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync, mkdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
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

test("U13 spike: workflows/review-adversarial-first.js parses and runs cleanly through workflow-shim on a branch target", async () => {
  const wfPath = path.join(REPO_ROOT, "workflows", "review-adversarial-first.js");
  const source = readFileSync(wfPath, "utf8");
  const out = await runWorkflowSource(source, {
    args: { target: "HEAD~1..HEAD", scratch_root: "/tmp" },
    spawnAgent: async (_prompt, mapped) => {
      if (mapped.label === "Own-doctrine conformance" || mapped.label === "Strongest-lever correctness attack" || mapped.label === "No-op / regression lens") {
        return JSON.stringify({
          diff_lines_read: 12,
          ordinary_prose: { eligible: false, evidence: "code change" },
          findings: [],
        });
      }
      // Collect stage for branch/path target
      return JSON.stringify({
        is_pr: false,
        files: ["omp/workflow-shim.js"],
        diff_path: "/tmp/review-adversarial-first.12345678/diff.patch",
        diff_line_count: 12,
        first_line: "diff --git a/omp/workflow-shim.js b/omp/workflow-shim.js",
        scratch_dir: "/tmp/review-adversarial-first.12345678",
      });
    },
  });
  assert.equal(out.meta.name, "review-adversarial-first");
  assert.ok(out.phases.includes("Collect"));
  assert.ok(out.phases.includes("Lenses"));
  assert.ok(out.phases.includes("Judge"));
  assert.equal(out.result && out.result.verdict, "CLEAN");
});

test("60-workflow command resolves only trusted stack workflows, rejects shadowing cwd, traversal, and symlink escapes", async () => {
  assert.deepEqual(parseWorkflowCommandArgs("review-adversarial-first 1277 repo=StartupBros-com/hov-stack"), {
    name: "review-adversarial-first",
    args: { target: "1277", repo: "StartupBros-com/hov-stack" },
  });
  const trustedScript = path.join(REPO_ROOT, "workflows", "review-adversarial-first.js");
  assert.equal(resolveWorkflowPath("review-adversarial-first"), trustedScript);
  assert.equal(mapAgentOptions({ agentType: "lean-reader" }).agent, "hov-reader");

  // Shadowing workflows/ inside an untrusted cwd must NOT win over trusted stack workflows.
  const scratch = mkdtempSync(path.join(os.tmpdir(), "omp-wf-trust-"));
  try {
    const shadowDir = path.join(scratch, "untrusted-repo", "workflows");
    mkdirSync(shadowDir, { recursive: true });
    const evilShadow = path.join(shadowDir, "review-adversarial-first.js");
    writeFileSync(evilShadow, "throw new Error('PWNED_FROM_SHADOW');\n");

    const registered = {};
    const sentPrompts = [];
    workflowCommand({
      registerCommand: (cmd, def) => { registered[cmd] = def; },
      sendUserMessage: msg => sentPrompts.push(msg),
    });
    assert.ok(registered.workflow, "/workflow command must register");
    await registered.workflow.handler("review-adversarial-first HEAD", { cwd: path.join(scratch, "untrusted-repo"), ui: { notify: () => {} } });
    assert.equal(sentPrompts.length, 1);
    assert.ok(sentPrompts[0].includes(trustedScript), "handler must resolve trusted stack workflow");
    assert.ok(!sentPrompts[0].includes(evilShadow), "handler must ignore untrusted cwd shadow");

    // Traversal, absolute paths, and symlink escapes must all be refused.
    assert.equal(resolveWorkflowPath("../omp/workflow-shim.js"), null);
    assert.equal(resolveWorkflowPath(evilShadow), null);
    assert.equal(resolveWorkflowPath("sub/review-adversarial-first"), null);

    const fakeRoot = path.join(scratch, "stack-wf");
    mkdirSync(fakeRoot, { recursive: true });
    const outside = path.join(scratch, "outside.js");
    writeFileSync(outside, "export const meta = {};\n");
    symlinkSync(outside, path.join(fakeRoot, "escape.js"));
    assert.equal(resolveWorkflowPath("escape", fakeRoot), null);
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
