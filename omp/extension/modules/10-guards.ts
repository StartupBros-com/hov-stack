// The guard shim: every omp tool call passes Claude Code's PreToolUse hooks and deny list before
// it runs (plan KTD5, U4). Plain JavaScript in a .ts file: node and bun load it.
//
// For each tool_call event (subagents included: plain and restricted task children re-bind this
// extension) it:
//   1. maps the call to the Claude Code call(s) the hooks are written for (lib/tool-map.ts); a
//      tool the map refuses or does not know is blocked;
//   2. asks before an edit to omp's own config and guard files (lib/omp-surface.ts);
//   3. applies permissions.deny from every Claude Code settings file (lib/deny-floor.ts);
//   4. runs every matching PreToolUse hook from those settings files and the plugins hov-omp
//      loaded (lib/claude-hooks.ts), all at once, as Claude Code does.
// A deny, a hook that could not give a verdict, or an unreadable settings file blocks the call
// with the reason, which omp returns to the model. An ask opens omp's confirm dialog when there
// is a screen, and blocks when there is none. A hook's updatedInput replaces the command of a
// real bash call (checked against the deny list again); on any other call it blocks, since the
// shim cannot carry it into what omp runs.

import os from "node:os";
import { loadHooks, runMatchingHooks } from "../lib/claude-hooks.ts";
import { denyFloorVerdict, loadDenyFloor } from "../lib/deny-floor.ts";
import { protectedSurface, surfaceReason } from "../lib/omp-surface.ts";
import { mapToolCall } from "../lib/tool-map.ts";

const block = reason => ({ block: true, reason: `hov-stack guard: ${reason}` });

function sessionInfo(ctx, env) {
  const sm = ctx && ctx.sessionManager;
  let own;
  let file;
  try {
    own = sm && typeof sm.getSessionId === "function" ? sm.getSessionId() : undefined;
    file = sm && typeof sm.getSessionFile === "function" ? sm.getSessionFile() : undefined;
  } catch {
    /* a session with no persistence */
  }
  const sub = ctx && ctx.agent && ctx.agent.kind === "sub";
  // A Claude Code subagent's hooks see its parent's session_id; hov-omp's id stands for it here.
  const sessionId = (sub ? env.HOV_SESSION_ID || own : own || env.HOV_SESSION_ID) || `omp-${process.pid}`;
  return { sessionId, transcriptPath: file || "/dev/null", sub };
}

/** The PreToolUse payload a Claude Code hook gets for one mapped call. */
export function hookPayload(call, event, ctx, env = process.env) {
  const { sessionId, transcriptPath, sub } = sessionInfo(ctx, env);
  const payload = {
    session_id: sessionId,
    transcript_path: transcriptPath,
    cwd: (ctx && ctx.cwd) || process.cwd(),
    // Not Claude Code's bypass mode: omp puts a hook's ask on screen itself, so guards must not refuse instead.
    permission_mode: "default",
    hook_event_name: "PreToolUse",
    tool_name: call.tool_name,
    tool_input: call.tool_input,
    tool_use_id: event.toolCallId,
  };
  if (sub) {
    payload.agent_id = ctx.agent.id;
    payload.agent_type = ctx.agent.name;
  }
  return payload;
}

/** The tool_call result for one event: undefined to proceed, { block, reason } or { input }. */
export async function decideToolCall(event, ctx, { tools = [], env = process.env, home = os.homedir() } = {}) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const plan = mapToolCall(event.toolName, event.input, { tools, cwd, home });
  if (plan.block) return block(plan.block);

  const asks = [];
  const surface = protectedSurface(env, home);
  for (const call of plan.calls) {
    if ((call.tool_name === "Write" || call.tool_name === "Edit") && typeof call.path === "string") {
      const reason = surfaceReason(call.path, surface);
      if (reason) asks.push(reason);
    }
  }

  let floor;
  try {
    floor = loadDenyFloor({ cwd, env });
  } catch (err) {
    return block(`Claude Code's deny rules could not be loaded: ${err && err.message}`);
  }
  for (const call of plan.calls) {
    const reason = denyFloorVerdict(call, floor);
    if (reason) return block(reason);
  }

  let entries;
  try {
    entries = loadHooks({ cwd, env });
  } catch (err) {
    return block(`Claude Code's PreToolUse hooks could not be loaded: ${err && err.message}`);
  }
  const results = await Promise.all(
    plan.calls.map(call => runMatchingHooks(entries, hookPayload(call, event, ctx, env), { cwd, env })),
  );
  for (const verdict of ["deny", "error"]) {
    const hit = results.find(r => r.verdict === verdict);
    if (hit) return block(hit.reason);
  }
  for (const r of results) if (r.verdict === "ask") asks.push(r.reason);

  let input;
  const rewrites = [];
  results.forEach((r, i) => {
    if (!plan.calls[i].synthetic) for (const u of r.updatedInputs) rewrites.push(u);
  });
  if (rewrites.length) {
    if (event.toolName !== "bash") {
      return block(`a hook asked to change this ${event.toolName} call's input, which the omp guard applies only to bash; the call was not run`);
    }
    const commands = new Set(rewrites.map(u => u.command));
    if (commands.size !== 1 || typeof [...commands][0] !== "string") {
      return block("hooks asked to rewrite this command in different ways; the call was not run");
    }
    const [command] = commands;
    if (command !== event.input.command) {
      const reason = denyFloorVerdict({ tool_name: "Bash", command }, floor);
      if (reason) return block(reason);
      input = { ...event.input, command };
    }
  }

  if (asks.length) {
    const reason = asks.join(" ");
    const ui = ctx && ctx.ui;
    if (ctx && ctx.hasUI && ui && typeof ui.confirm === "function") {
      if (!(await ui.confirm("hov-stack guard", reason))) return block(`not confirmed: ${reason}`);
    } else {
      return block(`needs a yes from someone at the screen, and this omp session has none: ${reason}`);
    }
  }
  return input ? { input } : undefined;
}

export default function guards(pi) {
  const tools = () => {
    try {
      return pi.getAllTools();
    } catch {
      return [];
    }
  };
  pi.on("tool_call", (event, ctx) => decideToolCall(event, ctx, { tools }));
}
