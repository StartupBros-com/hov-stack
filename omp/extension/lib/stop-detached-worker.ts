// Detached Stop-hook worker process (plan U6, U12).
// Plain JavaScript in a .ts file: node and bun run it directly.
//
// Spawned detached with stdio: "ignore" by 20-hooks.ts so long-running Stop hooks (such as
// verify-on-stop.js at 270 s) outlive print-mode (`hov-omp -p`) process exit and still write their
// verdict file for U12's launcher to read.

import { extractHookOutput, runRawHook } from "./claude-hooks.ts";
import { writeStopVerdict } from "./stop-verdict.ts";

const rawJob = process.env.HOV_OMP_STOP_JOB_JSON;
if (!rawJob) process.exit(0);

let job;
try {
  job = JSON.parse(rawJob);
} catch {
  process.exit(0);
}

const childEnv = { ...process.env };
delete childEnv.HOV_OMP_STOP_JOB_JSON;

const entries = Array.isArray(job.entries) ? job.entries : [];
const payload = job.payload || {};
const cwd = job.cwd || process.cwd();
const sessionId = job.sessionId || "unknown";
const home = job.home;

try {
  writeStopVerdict(sessionId, { decision: "pending", reason: "", mode: "detached", workerPid: process.pid }, childEnv, home);
  const results = await Promise.all(entries.map(entry => runRawHook(entry, payload, { cwd, env: childEnv })));
  const blocked = results.map(extractHookOutput).find(p => p.blocked);
  if (blocked) {
    const reason = blocked.reason || "Stop hook blocked completion";
    writeStopVerdict(sessionId, { decision: "block", reason, mode: "detached" }, childEnv, home);
  } else {
    writeStopVerdict(sessionId, { decision: "allow", reason: "", mode: "detached" }, childEnv, home);
  }
} catch {
  try {
    writeStopVerdict(sessionId, { decision: "allow", reason: "", mode: "detached" }, childEnv, home);
  } catch {
    /* fail open */
  }
}
