// Persisted Stop-hook verdicts for detached Stop checks (plan U6, U12).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Long-running Stop hooks (such as verify-on-stop.js with a 270 s timeout) outlive omp's fixed
// 30 s session_stop budget. 20-hooks.ts spawns them detached and writes their outcome here keyed
// by session id so interactive sessions receive an aside and print-mode launchers (U12) can read
// the verdict after exit.

import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

/** Directory holding per-session Stop verdict JSON files. */
export function verdictDir(env = process.env, home = os.homedir()) {
  if (env.HOV_OMP_STOP_VERDICT_DIR) return path.resolve(env.HOV_OMP_STOP_VERDICT_DIR);
  const stateHome = env.XDG_STATE_HOME && path.isAbsolute(env.XDG_STATE_HOME)
    ? env.XDG_STATE_HOME
    : path.join(home, ".local", "state");
  return path.join(stateHome, "hov", "omp-stop-verdicts");
}

/** Verdict file path for one session id. */
export function verdictPath(sessionId, env = process.env, home = os.homedir()) {
  const safe = String(sessionId || "unknown").replace(/[^A-Za-z0-9._-]/g, "_");
  return path.join(verdictDir(env, home), `${safe}.json`);
}
/** Atomically write a session's Stop verdict. */
export function writeStopVerdict(sessionId, verdict, env = process.env, home = os.homedir()) {
  const file = verdictPath(sessionId, env, home);
  mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  writeFileSync(tmp, JSON.stringify({ sessionId, updatedAt: new Date().toISOString(), ...verdict }, null, 2));
  renameSync(tmp, file);
  return file;
}

/** Read a session's Stop verdict, or null when absent or unreadable. */
export function readStopVerdict(sessionId, env = process.env, home = os.homedir()) {
  try {
    const raw = readFileSync(verdictPath(sessionId, env, home), "utf8");
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

/** Remove any previous verdict file for a session (best-effort). */
export function clearStopVerdict(sessionId, env = process.env, home = os.homedir()) {
  try {
    unlinkSync(verdictPath(sessionId, env, home));
  } catch {
    /* absent */
  }
}
