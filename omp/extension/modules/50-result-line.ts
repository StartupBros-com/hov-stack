// Result-line enforcement for bounded HOV_JOB=1 runs under omp (plan U12).
// Plain JavaScript in a .ts file: node and bun load it.
//
// When HOV_JOB=1 is set on a main session:
//   - Tracks the latest finalized assistant text message.
//   - On session_stop: checks for a line starting with `result:`, `needs input:`, or `failed:`.
//   - If missing on the first stop, returns `{ continue: true, additionalContext }` once so the
//     model emits a proper outcome line before exiting.
//   - Writes the extracted outcome line (or `failed: missing result line` after the retry) to
//     HOV_JOB_OUTCOME_FILE when set, so `hov launch --harness omp` always receives a structured
//     outcome.

import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

export const OUTCOME_LINE_RE = /^\s*(result|needs input|failed):\s*(.+?)\s*$/im;

/** Extract the final `result:`, `needs input:`, or `failed:` line from text, or null. */
export function extractOutcomeLine(text) {
  if (typeof text !== "string" || !text.trim()) return null;
  const lines = text.split(/\r?\n/);
  let found = null;
  for (const line of lines) {
    const m = OUTCOME_LINE_RE.exec(line);
    if (m) found = `${m[1].toLowerCase()}: ${m[2].trim()}`;
  }
  return found;
}

/** Flatten text blocks from an omp message object. */
export function assistantMessageText(msg) {
  if (!msg || typeof msg !== "object") return "";
  if (typeof msg.content === "string") return msg.content;
  if (Array.isArray(msg.content)) {
    return msg.content
      .map(b => (b && typeof b === "object" && b.type === "text" && typeof b.text === "string" ? b.text : ""))
      .filter(Boolean)
      .join("\n");
  }
  return "";
}

function writeOutcomeFile(file, outcome) {
  if (!file) return;
  try {
    mkdirSync(path.dirname(file), { recursive: true });
    const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
    writeFileSync(tmp, `${outcome}\n`);
    renameSync(tmp, file);
  } catch {
    /* best effort */
  }
}

/** Build stateful result-line handlers; exported for unit tests and bound by default export. */
export function createResultLineGuard({ env = process.env } = {}) {
  let lastAssistantText = "";
  let retried = false;

  function onMessageEnd(event) {
    const msg = event && event.message;
    if (msg && msg.role === "assistant") {
      const text = assistantMessageText(msg);
      if (text.trim()) lastAssistantText = text;
    }
  }

  function onAgentEnd(event) {
    const messages = event && Array.isArray(event.messages) ? event.messages : [];
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const msg = messages[i];
      if (msg && msg.role === "assistant") {
        const text = assistantMessageText(msg);
        if (text.trim()) {
          lastAssistantText = text;
          break;
        }
      }
    }
  }

  function onSessionStop(_event, ctx) {
    if (env.HOV_JOB !== "1") return undefined;
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return undefined;

    const outcome = extractOutcomeLine(lastAssistantText);
    if (outcome) {
      writeOutcomeFile(env.HOV_JOB_OUTCOME_FILE, outcome);
      return undefined;
    }

    // In RPC mode, a turn ending without an outcome line means the session stays idle
    // waiting for mail wakes; do not force a premature retry or write a failure outcome.
    if (ctx && ctx.mode === "rpc") return undefined;

    if (!retried) {
      retried = true;
      return {
        continue: true,
        additionalContext:
          "This is a bounded background job (HOV_JOB=1). End your final reply with a literal line " +
          "starting with `result:`, `needs input:`, or `failed:`.",
      };
    }

    writeOutcomeFile(env.HOV_JOB_OUTCOME_FILE, "failed: missing result line");
    return undefined;
  }

  function reset() {
    lastAssistantText = "";
    retried = false;
  }

  return { onMessageEnd, onAgentEnd, onSessionStop, reset };
}

export default function resultLineMod(pi) {
  const guard = createResultLineGuard();
  pi.on("session_start", () => guard.reset());
  pi.on("session_switch", () => guard.reset());
  pi.on("message_end", event => guard.onMessageEnd(event));
  pi.on("agent_end", event => guard.onAgentEnd(event));
  pi.on("session_stop", (event, ctx) => guard.onSessionStop(event, ctx));
}
