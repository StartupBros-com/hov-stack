// loop-breaker mod ported to omp (plan U7, parity with mods/loop-breaker/hooks/register.tsx).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Tracks identical failing tool calls per agent within one user prompt (reset on agent_start,
// session_clear and session_switch):
//   - At (threshold - 1) consecutive failures (default 2): returns additionalContext hinting the
//     model to stop repeating the unchanged call.
//   - At threshold failures (default 3): blocks the next identical attempt in tool_call with an
//     actionable reason.
//   - Any success clears that key's count; "retry later" transient errors do not count.
// Reads pluginConfigs["loop-breaker"].options from ~/.claude/settings.json (+ settings.local.json).

import { readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const MAX_KEY = 8_000;
const MAX_KEYS = 500;
export const DEFAULT_THRESHOLD = 3;
export const DEFAULT_RETRY_LATER =
  "deferred|try again later|retry after|rate limit|too many requests|\\b429\\b|\\b503\\b|ECONNRESET|ETIMEDOUT|EAGAIN|temporarily unavailable|already running";
export const RETRY_LATER_HEAD = 400;

/** JSON with sorted keys and trimmed strings, so whitespace is not "different arguments". */
export function stable(value) {
  if (typeof value === "string") return JSON.stringify(value.trim());
  if (value === null || typeof value !== "object") return String(JSON.stringify(value));
  if (Array.isArray(value)) return "[" + value.map(stable).join(",") + "]";
  return (
    "{" +
    Object.keys(value)
      .sort()
      .map(key => JSON.stringify(key) + ":" + stable(value[key]))
      .join(",") +
    "}"
  );
}

/** FNV-1a over the whole string as two 32-bit lanes, so long calls never collide by truncation. */
export function fnv1a(text) {
  let a = 0x811c9dc5;
  let b = 0x01000193;
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i);
    a = Math.imul(a ^ c, 0x01000193) >>> 0;
    b = Math.imul(b ^ c, 0x811c9dc5) >>> 0;
  }
  return a.toString(16).padStart(8, "0") + b.toString(16).padStart(8, "0");
}

/** Identity of a call: agent id, tool name, and canonicalized arguments (hashed if > MAX_KEY). */
export function keyOf(toolName, input, agentId = "main") {
  const canonical = stable(input && typeof input === "object" ? input : {});
  const body = canonical.length <= MAX_KEY ? canonical : `${canonical.length}:${fnv1a(canonical)}`;
  return `${agentId || "main"}\u0000${toolName}\u0000${body}`;
}

/** Read pluginConfigs["loop-breaker"].options from Claude Code's user settings files. */
export function loadLoopBreakerOptions({ env = process.env, home = os.homedir() } = {}) {
  const cfgDir = env.CLAUDE_CONFIG_DIR || path.join(home, ".claude");
  const merged = {};
  for (const name of ["settings.json", "settings.local.json"]) {
    try {
      const parsed = JSON.parse(readFileSync(path.join(cfgDir, name), "utf8"));
      const opts = parsed && parsed.pluginConfigs && parsed.pluginConfigs["loop-breaker"] && parsed.pluginConfigs["loop-breaker"].options;
      if (opts && typeof opts === "object") Object.assign(merged, opts);
    } catch {
      /* absent or unreadable */
    }
  }
  return merged;
}

function failureTextOf(event) {
  if (!event) return "";
  if (typeof event.content === "string") return event.content;
  if (Array.isArray(event.content)) {
    return event.content
      .map(b => (b && typeof b === "object" && b.type === "text" && typeof b.text === "string" ? b.text : ""))
      .filter(Boolean)
      .join("\n");
  }
  try {
    return JSON.stringify(event.details ?? event.content ?? "") || "";
  } catch {
    return "";
  }
}
const OMP_TO_CLAUDE_TOOL = {
  bash: "Bash",
  read: "Read",
  write: "Write",
  edit: "Edit",
  grep: "Grep",
  glob: "Glob",
  find: "Glob",
  web_search: "WebSearch",
  task: "Agent",
  ask: "AskUserQuestion",
  todo: "TodoWrite",
};

/** Build stateful loop-breaker handlers; exported for unit tests and bound by default export. */
export function createLoopBreaker(options = {}) {
  const rawThreshold = Math.floor(Number(options.threshold));
  const threshold = Number.isFinite(rawThreshold) && rawThreshold >= 2 && rawThreshold <= 20
    ? rawThreshold
    : DEFAULT_THRESHOLD;
  const allowList = Array.isArray(options.allow) ? options.allow : String(options.allow ?? "").split(",");
  const allow = new Set(allowList.map(s => String(s).trim()).filter(Boolean));
  const isAllowed = name => allow.has(name) || (OMP_TO_CLAUDE_TOOL[name] !== undefined && allow.has(OMP_TO_CLAUDE_TOOL[name]));
  const rawRetry = options.retryLater === undefined ? DEFAULT_RETRY_LATER : options.retryLater;
  let retryLater = null;
  if (typeof rawRetry === "string" && rawRetry.trim() !== "") {
    try {
      retryLater = new RegExp(rawRetry.trim(), "i");
    } catch {
      retryLater = new RegExp(DEFAULT_RETRY_LATER, "i");
    }
  }

  const fails = new Map();
  const inFlight = new Map();

  function reset() {
    fails.clear();
    inFlight.clear();
  }

  function onToolCall(event, ctx) {
    const toolName = event && event.toolName;
    if (!toolName || isAllowed(toolName)) return undefined;
    const agentId = (ctx && ctx.agent && ctx.agent.id) || "main";
    const key = keyOf(toolName, event.input, agentId);
    const seen = fails.get(key) || 0;
    if (seen >= threshold) {
      if (ctx && ctx.ui && typeof ctx.ui.notify === "function") {
        try {
          ctx.ui.notify(`loop broken: ${toolName} failed ${seen}x with identical arguments`, "warning");
        } catch {
          /* headless or shutting down */
        }
      }
      return {
        block: true,
        reason:
          `loop-breaker refused this ${toolName} call: it has failed ${seen} times in a row ` +
          `with identical arguments. Do not retry it unchanged. State what you tried and what ` +
          `the error said, then take a different approach: different arguments, a different ` +
          `tool, or ask the user.`,
      };
    }
    if (event.toolCallId) {
      if (inFlight.size >= MAX_KEYS) {
        const oldest = inFlight.keys().next().value;
        if (oldest !== undefined) inFlight.delete(oldest);
      }
      inFlight.set(event.toolCallId, key);
    }
    return undefined;
  }

  function onToolResult(event, ctx) {
    const toolName = event && event.toolName;
    const recordedKey = event && event.toolCallId ? inFlight.get(event.toolCallId) : undefined;
    if (event && event.toolCallId) inFlight.delete(event.toolCallId);
    if (!toolName || isAllowed(toolName)) return undefined;

    const agentId = (ctx && ctx.agent && ctx.agent.id) || "main";
    const key = recordedKey || keyOf(toolName, event.input, agentId);
    if (!event.isError) {
      fails.delete(key);
      return undefined;
    }

    if (retryLater && retryLater.test(failureTextOf(event).slice(0, RETRY_LATER_HEAD))) {
      return undefined;
    }

    const count = (fails.get(key) || 0) + 1;
    if (fails.size >= MAX_KEYS && !fails.has(key)) {
      const oldest = fails.keys().next().value;
      if (oldest !== undefined) fails.delete(oldest);
    }
    fails.set(key, count);

    if (count === threshold - 1) {
      return {
        additionalContext:
          `loop-breaker: this exact ${toolName} call has now failed ${count} times with identical ` +
          `arguments. Do not retry it unchanged. Read the error and change the arguments or ` +
          `the approach. The next identical attempt after ${threshold} failures will be refused.`,
      };
    }
    return undefined;
  }

  return { reset, onToolCall, onToolResult };
}

export default function loopBreakerMod(pi) {
  const breaker = createLoopBreaker(loadLoopBreakerOptions());
  pi.on("agent_start", () => breaker.reset());
  pi.on("session_clear", () => breaker.reset());
  pi.on("session_switch", () => breaker.reset());
  pi.on("tool_call", (event, ctx) => breaker.onToolCall(event, ctx));
  pi.on("tool_result", (event, ctx) => breaker.onToolResult(event, ctx));
}
