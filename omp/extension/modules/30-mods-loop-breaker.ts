// loop-breaker mod on omp (plan U7). The keying, option parsing and wording come from
// mods/loop-breaker/hooks/core.ts, which Claude Code's mod (register.tsx) imports too, so both
// harnesses count and word loops the same way. This file holds only omp's event plumbing.
// Plain JavaScript in a .ts file (the core uses type annotations only): node and bun load it.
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

import {
  MAX_KEYS,
  RETRY_LATER_HEAD,
  allowOf,
  brokenToast,
  callKey,
  hintText,
  refusedText,
  retryLaterOf,
  thresholdOf,
} from "../../../mods/loop-breaker/hooks/core.ts";

export { DEFAULT_RETRY_LATER, DEFAULT_THRESHOLD, RETRY_LATER_HEAD, fnv1a, stable } from "../../../mods/loop-breaker/hooks/core.ts";

/** Identity of a call: agent id, omp tool name, and canonicalized arguments. */
export function keyOf(toolName, input, agentId = "main") {
  return callKey(agentId || "main", toolName, input && typeof input === "object" ? input : {});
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
  const threshold = thresholdOf(options.threshold);
  const allow = allowOf(options.allow);
  const isAllowed = name => allow.has(name) || (OMP_TO_CLAUDE_TOOL[name] !== undefined && allow.has(OMP_TO_CLAUDE_TOOL[name]));
  const retryLater = retryLaterOf(options.retryLater);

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
          ctx.ui.notify(brokenToast(toolName, seen), "warning");
        } catch {
          /* headless or shutting down */
        }
      }
      return { block: true, reason: refusedText(toolName, seen) };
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
      return { additionalContext: hintText(toolName, count, threshold) };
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
