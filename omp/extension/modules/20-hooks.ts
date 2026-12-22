// Non-blocking Claude Code lifecycle hooks under omp (plan KTD5, U6).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Maps omp lifecycle events onto Claude Code's manifests (settings.json + HOV_OMP_HOOK_DIRS plugins):
//   tool_result         -> PostToolUse (success) or PostToolUseFailure (error)
//   input               -> UserPromptSubmit (additionalContext injected on before_agent_start)
//   session_start       -> SessionStart (skipping Claude-only settings-apply / gateway-models-refresh)
//   session.compacting  -> PreCompact (stdout -> compacting context[], preserving async compaction)
//   session_stop        -> Stop (hooks <= 25 s inline; longer hooks such as verify-on-stop run
//                          detached, persist via stop-verdict.ts, and send a block aside when ready)
//
// Every lifecycle hook fails open: a broken advisory hook never blocks or wedges a session.

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { extractHookOutput, loadEventHooks, matcherMatches, runRawHook } from "../lib/claude-hooks.ts";
import { readStopVerdict, writeStopVerdict } from "../lib/stop-verdict.ts";
import { mapToolCall } from "../lib/tool-map.ts";

const DETACHED_STOP_WORKER = fileURLToPath(new URL("../lib/stop-detached-worker.ts", import.meta.url));

// Claude-only SessionStart hooks that manage ~/.claude/settings.json or Claude Code's gateway
// model cache; running them under omp is redundant or counterproductive (plan Appendix B).
const CLAUDE_ONLY_SESSION_START = /\b(?:settings-apply|gateway-models-refresh|plugin-auto-update)\.(?:js|sh)\b/;
// hov's Claude Stop hook uses asyncRewake; under omp, 05-hov-mail.ts already delivers mail.
const SKIP_STOP_HOOKS = /\basyncRewake\b|\bplugins\/hov\/.*stop/i;
const INLINE_STOP_BUDGET_S = 25;
const RESPONSE_CAP = 64 * 1024;

// settings.json no longer registers verify-on-stop, so omp adds it where the harness
// has installed it, unless an entry already runs it under any spelling of its path.
const VERIFY_ON_STOP = {
  matcher: "*",
  source: "omp",
  hook: {
    type: "command",
    command:
      '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/bin/node-hook" "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/Stop/verify-on-stop.js"',
    timeout: 270,
  },
};

function verifyOnStopEntries(registered, env, home) {
  if (registered.some(e => String(e.hook.command).includes("/hooks/Stop/verify-on-stop.js"))) return [];
  const cfg = env.CLAUDE_CONFIG_DIR || path.join(env.HOME || home, ".claude");
  return existsSync(path.join(cfg, "hooks", "Stop", "verify-on-stop.js")) ? [VERIFY_ON_STOP] : [];
}

function sessionInfo(ctx, env) {
  const sm = ctx && ctx.sessionManager;
  let own;
  let file;
  try {
    own = sm && typeof sm.getSessionId === "function" ? sm.getSessionId() : undefined;
    file = sm && typeof sm.getSessionFile === "function" ? sm.getSessionFile() : undefined;
  } catch {
    /* ephemeral session */
  }
  const sub = Boolean(ctx && ctx.agent && ctx.agent.kind === "sub");
  const sessionId = (sub ? env.HOV_SESSION_ID || own : own || env.HOV_SESSION_ID) || `omp-${process.pid}`;
  return { sessionId, transcriptPath: file || "/dev/null", sub };
}

function dedupeHooks(entries, matchValue) {
  const seen = new Set();
  const out = [];
  for (const entry of entries) {
    if (matchValue !== undefined && !matcherMatches(entry.matcher, matchValue)) continue;
    const key = `${entry.pluginRoot || ""}\0${typeof entry.hook.command === "string" ? entry.hook.command : JSON.stringify(entry.hook)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(entry);
  }
  return out;
}

function safeLoad(eventName, opts) {
  try {
    return loadEventHooks(eventName, { ...opts, requireProjectTrust: true });
  } catch {
    return [];
  }
}

function summarizeContent(content) {
  if (typeof content === "string") return content.slice(0, RESPONSE_CAP);
  if (!Array.isArray(content)) return "";
  let out = "";
  for (const part of content) {
    if (part && typeof part.text === "string") {
      out += (out ? "\n" : "") + part.text;
      if (out.length >= RESPONSE_CAP) break;
    }
  }
  return out.slice(0, RESPONSE_CAP);
}

/** Run PostToolUse / PostToolUseFailure hooks for one omp tool_result event. */
export async function handleToolResult(event, ctx, { tools = [], env = process.env, home = os.homedir() } = {}) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const eventName = event.isError ? "PostToolUseFailure" : "PostToolUse";
  const entries = safeLoad(eventName, { cwd, env });
  if (entries.length === 0) return undefined;

  // The call has run and wrote one file, so its hooks run once, on the path the call named. The
  // second path a write through a link and `..` could reach was judged before it ran, and a path
  // that can no longer be followed is no reason to skip the hooks for a write that happened.
  const mapped = mapToolCall(event.toolName, event.input, { tools, cwd, home, landed: false });
  if (!mapped || !Array.isArray(mapped.calls) || mapped.calls.length === 0) return undefined;

  const { sessionId, transcriptPath, sub } = sessionInfo(ctx, env);
  const responseText = summarizeContent(event.content);
  const contexts = [];

  for (const call of mapped.calls) {
    const chosen = dedupeHooks(entries, call.tool_name);
    if (chosen.length === 0) continue;
    const payload = {
      hook_event_name: eventName,
      tool_name: call.tool_name,
      tool_input: call.tool_input,
      tool_use_id: event.toolCallId,
      cwd,
      session_id: sessionId,
      transcript_path: transcriptPath,
    };
    if (event.isError) {
      payload.error = responseText || "Tool call failed";
      payload.is_interrupt = false;
    } else {
      payload.tool_response = responseText;
    }
    if (sub) {
      payload.agent_id = (ctx.agent && ctx.agent.id) || "subagent";
      payload.agent_type = (ctx.agent && ctx.agent.name) || "subagent";
    }
    const results = await Promise.all(chosen.map(entry => runRawHook(entry, payload, { cwd, env })));
    for (const raw of results) {
      const parsed = extractHookOutput(raw);
      const text = parsed.additionalContext || parsed.plainText;
      if (text && !contexts.includes(text)) contexts.push(text);
    }
  }
  return contexts.length > 0 ? { additionalContext: contexts.join("\n\n") } : undefined;
}

/** Run UserPromptSubmit hooks for a main-session prompt; returns combined context text or "". */
export async function handleUserPromptSubmit(promptText, ctx, { env = process.env } = {}) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const { sessionId, transcriptPath, sub } = sessionInfo(ctx, env);
  if (sub || !promptText || !String(promptText).trim()) return "";

  const entries = dedupeHooks(safeLoad("UserPromptSubmit", { cwd, env }));
  if (entries.length === 0) return "";

  const payload = {
    hook_event_name: "UserPromptSubmit",
    prompt: String(promptText),
    cwd,
    session_id: sessionId,
    transcript_path: transcriptPath,
  };
  const results = await Promise.all(entries.map(entry => runRawHook(entry, payload, { cwd, env })));
  const contexts = [];
  for (const raw of results) {
    const parsed = extractHookOutput(raw);
    const text = parsed.additionalContext || parsed.plainText;
    if (text && !contexts.includes(text)) contexts.push(text);
  }
  return contexts.join("\n\n");
}

/** Run SessionStart hooks (skipping Claude-only hooks); returns combined advisory text or "". */
export async function handleSessionStart(ctx, { env = process.env, source = "startup" } = {}) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const { sessionId, transcriptPath, sub } = sessionInfo(ctx, env);
  if (sub) return "";

  const entries = dedupeHooks(safeLoad("SessionStart", { cwd, env }), source).filter(entry => {
    const cmd = typeof entry.hook.command === "string" ? entry.hook.command : "";
    return !CLAUDE_ONLY_SESSION_START.test(cmd);
  });
  if (entries.length === 0) return "";

  const payload = {
    hook_event_name: "SessionStart",
    source,
    cwd,
    session_id: sessionId,
    transcript_path: transcriptPath,
  };
  const results = await Promise.all(entries.map(entry => runRawHook(entry, payload, { cwd, env })));
  const notes = [];
  for (const raw of results) {
    const parsed = extractHookOutput(raw);
    const text = parsed.additionalContext || parsed.plainText;
    if (text && !notes.includes(text)) notes.push(text);
  }
  return notes.join("\n\n");
}

/** Run PreCompact hooks during omp's session.compacting event; returns `{ context }` or undefined. */
export async function handleCompacting(event, ctx, { env = process.env } = {}) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const { sessionId, transcriptPath } = sessionInfo(ctx, env);
  const trigger = (event && event.trigger) || "auto";
  const entries = dedupeHooks(safeLoad("PreCompact", { cwd, env }), trigger);
  if (entries.length === 0) return undefined;

  const payload = {
    hook_event_name: "PreCompact",
    trigger,
    custom_instructions: (event && event.customInstructions) || "",
    cwd,
    session_id: (event && event.sessionId) || sessionId,
    transcript_path: transcriptPath,
  };
  const results = await Promise.all(entries.map(entry => runRawHook(entry, payload, { cwd, env })));
  const context = [];
  for (const raw of results) {
    const parsed = extractHookOutput(raw);
    const text = parsed.plainText || parsed.additionalContext;
    if (text && !context.includes(text)) context.push(text);
  }
  return context.length > 0 ? { context } : undefined;
}

/**
 * Run Stop hooks during omp's session_stop event.
 * Hooks with timeout <= 25 s run inline; longer hooks run detached, persist their outcome via
 * stop-verdict.ts, and call `onDetachedBlock(reason)` when a block verdict arrives.
 * Returns `{ result, detached }` where `result` goes back to omp and `detached` is a Promise
 * settling once all detached Stop hooks have written their verdicts.
 */
export async function handleSessionStop(
  ctx,
  { env = process.env, home = os.homedir(), stopHookActive = false, onDetachedBlock } = {},
) {
  const cwd = (ctx && ctx.cwd) || process.cwd();
  const { sessionId, transcriptPath, sub } = sessionInfo(ctx, env);
  if (sub) return { result: undefined, detached: Promise.resolve() };

  const registered = safeLoad("Stop", { cwd, env });
  const entries = dedupeHooks([...registered, ...verifyOnStopEntries(registered, env, home)]).filter(entry => {
    const cmd = typeof entry.hook.command === "string" ? entry.hook.command : "";
    return !SKIP_STOP_HOOKS.test(cmd);
  });
  if (entries.length === 0) return { result: undefined, detached: Promise.resolve() };

  const payload = {
    hook_event_name: "Stop",
    cwd,
    session_id: sessionId,
    transcript_path: transcriptPath,
    stop_hook_active: Boolean(stopHookActive),
  };

  const inlineEntries = [];
  const detachedEntries = [];
  for (const entry of entries) {
    const timeoutS = Number(entry.hook.timeout);
    if (timeoutS > INLINE_STOP_BUDGET_S) detachedEntries.push(entry);
    else inlineEntries.push(entry);
  }

  let inlineBlock;
  if (inlineEntries.length > 0) {
    const results = await Promise.all(
      inlineEntries.map(entry => {
        const timeoutS = Number(entry.hook.timeout) > 0
          ? Math.min(Number(entry.hook.timeout), INLINE_STOP_BUDGET_S)
          : INLINE_STOP_BUDGET_S;
        return runRawHook(entry, payload, { cwd, env, timeoutOverrideS: timeoutS });
      }),
    );
    for (const raw of results) {
      const parsed = extractHookOutput(raw);
      if (parsed.blocked) {
        inlineBlock = { decision: "block", reason: parsed.reason || "Stop hook blocked completion" };
        writeStopVerdict(sessionId, { decision: "block", reason: inlineBlock.reason, mode: "inline" }, env, home);
        break;
      }
    }
  }

  let detached = Promise.resolve();
  if (!inlineBlock && detachedEntries.length > 0) {
    const workerJob = JSON.stringify({
      entries: detachedEntries,
      payload,
      cwd,
      sessionId,
      home,
    });
    writeStopVerdict(sessionId, { decision: "pending", reason: "", mode: "detached", workerPid: null }, env, home);
    const workerArgs = process.execArgv.includes("--experimental-strip-types")
      ? ["--experimental-strip-types", "--no-warnings", DETACHED_STOP_WORKER]
      : [DETACHED_STOP_WORKER];
    let child;
    try {
      child = spawn(process.execPath, workerArgs, {
        cwd,
        env: { ...env, HOV_OMP_STOP_JOB_JSON: workerJob },
        detached: true,
        stdio: "ignore",
      });
    } catch {
      child = null;
    }
    if (child) {
      child.unref();
      detached = new Promise(resolve => {
        child.once("error", () => {
          writeStopVerdict(sessionId, { decision: "allow", reason: "", mode: "detached" }, env, home);
          resolve();
        });
        child.once("exit", () => {
          const saved = readStopVerdict(sessionId, env, home);
          if (saved && saved.decision === "block" && typeof onDetachedBlock === "function") {
            onDetachedBlock(saved.reason || "Stop hook blocked completion");
          }
          resolve();
        });
      });
    } else {
      writeStopVerdict(sessionId, { decision: "allow", reason: "", mode: "detached" }, env, home);
    }
  }

  return { result: inlineBlock, detached };
}

export default function hooks(pi) {
  let pendingPromptContext = "";
  let stopHookActive = false;
  let closed = false;

  pi.on("session_start", async (_event, ctx) => {
    const note = await handleSessionStart(ctx);
    if (note && !closed) {
      try {
        pi.sendMessage(
          { customType: "hov-session-start", content: note, display: true, attribution: "agent" },
          { deliverAs: "nextTurn" },
        );
      } catch {
        /* ignore if session is shutting down */
      }
    }
  });

  pi.on("session_shutdown", () => {
    closed = true;
  });

  pi.on("tool_result", async (event, ctx) =>
    handleToolResult(event, ctx, { tools: () => (typeof pi.getAllTools === "function" ? pi.getAllTools() : []) }),
  );

  pi.on("input", async (event, ctx) => {
    stopHookActive = false;
    pendingPromptContext = await handleUserPromptSubmit(event && event.text, ctx);
    return undefined;
  });

  pi.on("before_agent_start", async (event, ctx) => {
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return undefined;
    if (event && event.reason === "revive") return undefined;
    stopHookActive = false;
    if (!pendingPromptContext) return undefined;
    const content = pendingPromptContext;
    pendingPromptContext = "";
    return {
      message: {
        customType: "hov-user-prompt-hook",
        content,
        display: false,
        attribution: "agent",
      },
    };
  });

  pi.on("session.compacting", async (event, ctx) => handleCompacting(event, ctx));

  pi.on("session_stop", async (_event, ctx) => {
    const { result } = await handleSessionStop(ctx, {
      stopHookActive,
      onDetachedBlock: reason => {
        if (closed) return;
        stopHookActive = true;
        try {
          pi.sendMessage(
            {
              customType: "hov-stop-verdict",
              content: `Stop verification hook reported a blocking issue:\n\n${reason}`,
              display: true,
              attribution: "agent",
            },
            { deliverAs: "aside", triggerTurn: true },
          );
        } catch {
          /* session already disposed */
        }
      },
    });
    if (result && result.decision === "block") stopHookActive = true;
    return result;
  });
}
