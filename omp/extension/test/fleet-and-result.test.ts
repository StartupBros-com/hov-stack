// Tests for U9 (hov-fleet.ts presence writer) and U12 (50-result-line.ts).
// Runs under both node --test and bun test via harness.ts.

import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, realpathSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "./harness.ts";
import hovFleet, { presencePath } from "../../../plugins/hov/omp/hov-fleet.ts";
import { createResultLineGuard, extractOutcomeLine } from "../modules/50-result-line.ts";

function makeTempDir(prefix) {
  return realpathSync(mkdtempSync(path.join(process.env.OMP_TEST_TMP || os.tmpdir(), prefix)));
}

test("hov-fleet writes presence on start, flips working/idle on turns, skips subagents, and cleans up on shutdown", () => {
  const stateDir = makeTempDir("omp-fleet-state-");
  const env = { HOV_STATE_DIR: stateDir, HOV_AS: "worker-alpha" };
  const handlers = new Map();
  let timerFn = null;
  let cleared = false;
  const pi = {
    on: (ev, fn) => handlers.set(ev, fn),
    getSessionName: () => "",
  };
  hovFleet(pi, { env });

  const sid = "11111111-2222-3333-4444-555555555555";
  const mainCtx = {
    cwd: "/tmp/work",
    agent: { kind: "main", id: "main" },
    sessionManager: { getSessionId: () => sid },
    setInterval: fn => { timerFn = fn; return 42; },
    clearTimer: () => { cleared = true; },
  };
  const file = presencePath(sid, env);

  // Subagent session_start never creates a presence file.
  handlers.get("session_start")({}, { ...mainCtx, agent: { kind: "sub", id: "sub-1" } });
  assert.equal(existsSync(file), false);

  // Main session_start creates idle presence row and schedules heartbeat.
  handlers.get("session_start")({}, mainCtx);
  assert.equal(existsSync(file), true);
  assert.equal(typeof timerFn, "function");
  let row = JSON.parse(readFileSync(file, "utf8"));
  assert.equal(row.sessionId, sid);
  assert.equal(row.name, "worker-alpha");
  assert.equal(row.state, "done");
  assert.equal(row.status, "idle");
  assert.equal(row.harness, "omp");
  assert.equal(row.pid, process.pid);
  assert.equal(row.cwd, "/tmp/work");

  // agent_start flips to working/busy; agent_end flips back to done/idle.
  handlers.get("agent_start")({}, mainCtx);
  row = JSON.parse(readFileSync(file, "utf8"));
  assert.equal(row.state, "working");
  assert.equal(row.status, "busy");

  handlers.get("agent_end")({}, mainCtx);
  row = JSON.parse(readFileSync(file, "utf8"));
  assert.equal(row.state, "done");
  assert.equal(row.status, "idle");

  // session_shutdown clears timer and deletes presence file.
  handlers.get("session_shutdown")({}, mainCtx);
  assert.equal(cleared, true);
  assert.equal(existsSync(file), false);
});

test("50-result-line prompts once when outcome line is missing under HOV_JOB=1, then writes outcome file", () => {
  const tmp = makeTempDir("omp-result-line-");
  const outFile = path.join(tmp, "outcome.txt");
  const env = { HOV_JOB: "1", HOV_JOB_OUTCOME_FILE: outFile };
  const guard = createResultLineGuard({ env });
  const mainCtx = { agent: { kind: "main" } };

  assert.equal(extractOutcomeLine("done!\nresult: merged at abc123"), "result: merged at abc123");
  assert.equal(extractOutcomeLine("needs input: issue #42"), "needs input: issue #42");
  assert.equal(extractOutcomeLine("failed: tests red"), "failed: tests red");
  assert.equal(extractOutcomeLine("just chatting with no outcome prefix"), null);

  // Missing outcome line: first session_stop returns continue once.
  guard.onMessageEnd({ message: { role: "assistant", content: [{ type: "text", text: "I finished the edit." }] } });
  const first = guard.onSessionStop({}, mainCtx);
  assert.ok(first && first.continue === true);
  assert.match(first.additionalContext, /result:/);

  // Still missing on second stop: allows stop and writes failed: missing result line.
  const second = guard.onSessionStop({}, mainCtx);
  assert.equal(second, undefined);
  assert.equal(readFileSync(outFile, "utf8").trim(), "failed: missing result line");

  // Present outcome line: passes immediately and records the outcome.
  guard.reset();
  guard.onAgentEnd({
    messages: [{ role: "assistant", content: [{ type: "text", text: "All checks green.\nresult: ok" }] }],
  });
  assert.equal(guard.onSessionStop({}, mainCtx), undefined);
  assert.equal(readFileSync(outFile, "utf8").trim(), "result: ok");

  // Inactive when HOV_JOB is not "1".
  const inactive = createResultLineGuard({ env: {} });
  inactive.onMessageEnd({ message: { role: "assistant", content: "no outcome" } });
  assert.equal(inactive.onSessionStop({}, mainCtx), undefined);
});
