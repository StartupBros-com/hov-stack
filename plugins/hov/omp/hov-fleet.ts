// hov-fleet: live presence publisher for oh-my-pi (OMP) sessions (plan U9).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Writes ~/.local/state/hov/omp/<sessionId>.json (or $HOV_STATE_DIR/omp/<sessionId>.json) with
// the row keys `hov-agents` merges alongside Claude Code rows:
//   { sessionId, name, state, status, pid, cwd, harness: "omp", updatedAt }
//
// Updates on session_start/session_switch, agent_start (working/busy), agent_end (done/idle),
// and a periodic heartbeat; unlinks the file on session_shutdown. Subagents never write presence.

import { randomUUID } from "node:crypto";
import { chmodSync, mkdirSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";

const FALLBACK_SESSION = `omp-${randomUUID()}`;
const DEFAULT_HEARTBEAT_MS = 15_000;

/** Directory holding live omp presence JSON files. */
export function presenceDir(env = process.env, home = homedir()) {
  if (env.HOV_STATE_DIR) return join(resolve(env.HOV_STATE_DIR), "omp");
  const xdg = env.XDG_STATE_HOME;
  const base = typeof xdg === "string" && xdg.startsWith("/") ? xdg : join(home, ".local", "state");
  return join(base, "hov", "omp");
}

/** Presence file path for one session id. */
export function presencePath(sessionId, env = process.env, home = homedir()) {
  const safe = String(sessionId || "unknown").replace(/[^A-Za-z0-9._-]/g, "_");
  return join(presenceDir(env, home), `${safe}.json`);
}

/** Unified hov name for an omp session: explicit HOV_AS, else pi.getSessionName(), else omp-<sid8>. */
export function resolveOmpName(sid, pi, env = process.env) {
  if (env.HOV_AS_GENERATED !== "1" && typeof env.HOV_AS === "string" && env.HOV_AS.trim()) {
    return env.HOV_AS.trim();
  }
  try {
    const titled = pi && typeof pi.getSessionName === "function" ? pi.getSessionName() : "";
    if (typeof titled === "string" && titled.trim()) return titled.trim();
  } catch {
    /* ignore */
  }
  const base = String(sid || "");
  const short = base.startsWith("omp-") ? base.slice(4, 12) : base.slice(0, 8);
  return `omp-${short || "session"}`;
}

/** Atomically write one presence row with owner-only permissions. */
export function writePresence(row, env = process.env, home = homedir()) {
  const file = presencePath(row.sessionId, env, home);
  const dir = dirname(file);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  const payload = JSON.stringify({ ...row, harness: "omp", updatedAt: new Date().toISOString() });
  writeFileSync(tmp, payload, { mode: 0o600 });
  try {
    chmodSync(tmp, 0o600);
  } catch {
    /* best effort */
  }
  renameSync(tmp, file);
  return file;
}

/** Remove one session's presence file (best effort). */
export function removePresence(sessionId, env = process.env, home = homedir()) {
  if (!sessionId) return;
  try {
    unlinkSync(presencePath(sessionId, env, home));
  } catch {
    /* absent */
  }
}

export default function hovFleet(pi, { env = process.env, home = homedir() } = {}) {
  let currentSid = null;
  let currentState = "done";
  let currentStatus = "idle";
  let currentCwd = process.cwd();
  let cancelTimer;
  let stopped = false;

  const rawHb = Number(env.HOV_OMP_HEARTBEAT_MS);
  const heartbeatMs = Number.isFinite(rawHb) && rawHb >= 100 ? rawHb : DEFAULT_HEARTBEAT_MS;

  function sessionIdOf(ctx) {
    try {
      const id = ctx && ctx.sessionManager && ctx.sessionManager.getSessionId && ctx.sessionManager.getSessionId();
      if (id) return String(id);
    } catch {
      /* ignore */
    }
    return env.HOV_SESSION_ID || FALLBACK_SESSION;
  }

  function publish(ctx) {
    if (stopped || (ctx && ctx.agent && ctx.agent.kind === "sub")) return;
    const sid = sessionIdOf(ctx);
    if (currentSid && currentSid !== sid) removePresence(currentSid, env, home);
    currentSid = sid;
    if (ctx && typeof ctx.cwd === "string" && ctx.cwd) currentCwd = ctx.cwd;
    try {
      writePresence(
        {
          sessionId: sid,
          name: resolveOmpName(sid, pi, env),
          state: currentState,
          status: currentStatus,
          pid: process.pid,
          cwd: currentCwd,
        },
        env,
        home,
      );
    } catch {
      /* presence is best-effort and must never fail a turn */
    }
  }

  function stopHeartbeat() {
    if (cancelTimer) {
      cancelTimer();
      cancelTimer = undefined;
    }
  }

  function start(_event, ctx) {
    stopHeartbeat();
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return;
    stopped = false;
    currentState = "done";
    currentStatus = "idle";
    publish(ctx);
    if (ctx && typeof ctx.setInterval === "function") {
      const timer = ctx.setInterval(() => publish(ctx), heartbeatMs);
      cancelTimer = () => ctx.clearTimer(timer);
    }
  }

  pi.on("session_start", start);
  pi.on("session_switch", start);
  pi.on("agent_start", (_event, ctx) => {
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return;
    currentState = "working";
    currentStatus = "busy";
    publish(ctx);
  });
  pi.on("agent_end", (_event, ctx) => {
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return;
    currentState = "done";
    currentStatus = "idle";
    publish(ctx);
  });
  pi.on("session_shutdown", () => {
    stopped = true;
    stopHeartbeat();
    removePresence(currentSid, env, home);
    currentSid = null;
  });
}
