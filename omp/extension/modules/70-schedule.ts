// schedule_wakeup tool: omp equivalent of Claude Code's ScheduleWakeup primitive (plan U14).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Schedules a one-shot timer via omp's managed `ctx.setTimeout` that wakes an idle main session
// with an aside message after `delaySeconds`. Cancelled automatically on session_shutdown,
// session_switch, session_clear, or `{ cancel: true }`. Subagents cannot schedule wakeups.

const MIN_DELAY_S = 1;
const MAX_DELAY_S = 3600;

export const SCHEDULE_WAKEUP_SCHEMA = {
  type: "object",
  properties: {
    delaySeconds: {
      type: "number",
      description: "Seconds to wait before waking this session (1 to 3600).",
      minimum: MIN_DELAY_S,
      maximum: MAX_DELAY_S,
    },
    prompt: {
      type: "string",
      description: "Wakeup prompt or check-in instruction delivered to this session when the timer fires.",
    },
    reason: {
      type: "string",
      description: "Optional short explanation for why this wakeup was scheduled.",
    },
    cancel: {
      type: "boolean",
      description: "If true, cancel any currently scheduled wakeup without scheduling a new one.",
    },
  },
  required: [],
};

/** Build stateful schedule_wakeup handler; exported for deterministic tests and bound by default export. */
export function createScheduleWakeup(pi) {
  let pendingTimer = null;
  let clearPending = null;

  function cancelActive() {
    if (pendingTimer !== null && typeof clearPending === "function") {
      try {
        clearPending(pendingTimer);
      } catch {
        /* already cleared */
      }
    }
    pendingTimer = null;
    clearPending = null;
  }

  async function execute(_toolCallId, params, _signal, _onUpdate, ctx) {
    if (ctx && ctx.agent && ctx.agent.kind === "sub") {
      return {
        isError: true,
        content: [{ type: "text", text: "schedule_wakeup is only available in main sessions, not subagents." }],
      };
    }

    const input = params && typeof params === "object" ? params : {};
    if (input.cancel === true) {
      const had = pendingTimer !== null;
      cancelActive();
      return {
        content: [{ type: "text", text: had ? "Cancelled pending scheduled wakeup." : "No pending wakeup to cancel." }],
      };
    }

    const rawDelay = Number(input.delaySeconds);
    if (!Number.isFinite(rawDelay) || rawDelay < MIN_DELAY_S || rawDelay > MAX_DELAY_S) {
      return {
        isError: true,
        content: [{ type: "text", text: `delaySeconds must be a number between ${MIN_DELAY_S} and ${MAX_DELAY_S}.` }],
      };
    }

    const prompt = typeof input.prompt === "string" ? input.prompt.trim() : "";
    if (!prompt) {
      return {
        isError: true,
        content: [{ type: "text", text: "prompt is required when scheduling a wakeup." }],
      };
    }

    if (!ctx || typeof ctx.setTimeout !== "function") {
      return {
        isError: true,
        content: [{ type: "text", text: "schedule_wakeup requires host managed timers (ctx.setTimeout)." }],
      };
    }

    cancelActive();
    const delayMs = Math.round(rawDelay * 1000);
    const reason = typeof input.reason === "string" && input.reason.trim() ? input.reason.trim() : "";
    const content = reason ? `<scheduled-wakeup reason=${JSON.stringify(reason)}>\n${prompt}\n</scheduled-wakeup>` : prompt;

    const timer = ctx.setTimeout(() => {
      pendingTimer = null;
      clearPending = null;
      try {
        pi.sendMessage(
          { customType: "hov-wakeup", content, display: true, attribution: "agent" },
          { deliverAs: "aside" },
        );
      } catch {
        /* session shutting down */
      }
    }, delayMs);

    pendingTimer = timer;
    clearPending = typeof ctx.clearTimer === "function" ? t => ctx.clearTimer(t) : null;

    return {
      content: [
        {
          type: "text",
          text: `Scheduled wakeup in ${rawDelay}s${reason ? ` (${reason})` : ""}.`,
        },
      ],
      details: { delaySeconds: rawDelay, reason: reason || null },
    };
  }

  return { execute, cancelActive, hasPending: () => pendingTimer !== null };
}

export function buildScheduleParameters(pi) {
  const z = pi && pi.zod;
  if (z && typeof z.object === "function") {
    return z.object({
      delaySeconds: z.number().min(MIN_DELAY_S).max(MAX_DELAY_S).optional().describe("Seconds to wait before waking this session (1 to 3600)."),
      prompt: z.string().optional().describe("Wakeup prompt or check-in instruction delivered when the timer fires."),
      reason: z.string().optional().describe("Optional short explanation for why this wakeup was scheduled."),
      cancel: z.boolean().optional().describe("If true, cancel any currently scheduled wakeup without scheduling a new one."),
    });
  }
  return SCHEDULE_WAKEUP_SCHEMA;
}

export default function scheduleMod(pi) {
  if (typeof pi.registerTool !== "function") return;
  const scheduler = createScheduleWakeup(pi);
  pi.on("session_shutdown", () => scheduler.cancelActive());
  pi.on("session_switch", () => scheduler.cancelActive());
  pi.on("session_clear", () => scheduler.cancelActive());
  pi.registerTool({
    name: "schedule_wakeup",
    label: "Schedule Wakeup",
    description:
      "Schedule a one-shot wakeup timer (1–3600s) that delivers an aside prompt to wake this main session when idle (omp equivalent of Claude Code's ScheduleWakeup).",
    parameters: buildScheduleParameters(pi),
    hidden: false,
    defaultInactive: false,
    deferrable: false,
    execute: (...args) => scheduler.execute(...args),
  });
}
