// hov-stack's trusted omp extension (plan KTD3, U4): bin/hov-omp passes this one file with
// --trusted-extension, which turns off omp's own extension discovery, so everything hov-stack
// adds to an omp session is a module listed here, bound in this order:
//   05-hov-mail            hov mail delivery (plugins/hov/omp/hov-mail.ts)
//   10-guards              Claude Code's PreToolUse hooks and deny list on every tool call
//   20-hooks               Claude Code's non-blocking lifecycle hooks (PostToolUse, UserPromptSubmit, SessionStart, PreCompact, Stop)
//   30-mods-loop-breaker   loop-breaker mod port (identical failing call hint + refusal)
//   31-mods-x-mcp-budget   x-mcp-budget mod port (shared UTC-day X MCP ledger + max_results cap)
//   40-memory              Claude Code's per-project MEMORY.md index loader
//   45-fleet               live omp fleet presence publisher (plugins/hov/omp/hov-fleet.ts)
//   50-result-line         HOV_JOB=1 result-line enforcement on session_stop
//   60-workflow            /workflow slash command backed by omp/workflow-shim.js
//   70-schedule            schedule_wakeup tool (omp equivalent of Claude Code's ScheduleWakeup)
// A module that fails to load or bind stops omp at startup (omp treats a trusted extension's
// failure as fatal), so a session never runs with a guard missing.
// Plain JavaScript in a .ts file: node and bun load it.

import hovMail from "./modules/05-hov-mail.ts";
import guards from "./modules/10-guards.ts";
import hooks from "./modules/20-hooks.ts";
import loopBreakerMod from "./modules/30-mods-loop-breaker.ts";
import xMcpBudgetMod from "./modules/31-mods-x-mcp-budget.ts";
import memory from "./modules/40-memory.ts";
import fleet from "./modules/45-fleet.ts";
import resultLine from "./modules/50-result-line.ts";
import workflowCommand from "./modules/60-workflow.ts";
import scheduleMod from "./modules/70-schedule.ts";

export const MODULES = [
  ["05-hov-mail", hovMail],
  ["10-guards", guards],
  ["20-hooks", hooks],
  ["30-mods-loop-breaker", loopBreakerMod],
  ["31-mods-x-mcp-budget", xMcpBudgetMod],
  ["40-memory", memory],
  ["45-fleet", fleet],
  ["50-result-line", resultLine],
  ["60-workflow", workflowCommand],
  ["70-schedule", scheduleMod],
];

export default function hovStack(pi) {
  for (const [name, bind] of MODULES) {
    if (typeof bind !== "function") throw new Error(`hov-stack omp module ${name} exports no function`);
    try {
      bind(pi);
    } catch (err) {
      throw new Error(`hov-stack omp module ${name} failed to bind: ${err && err.message}`);
    }
  }
}
