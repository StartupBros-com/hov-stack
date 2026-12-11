// Claude Code's permissions.deny list, applied to omp tool calls (plan U4, managed deny floor).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Claude Code enforces these rules itself; omp knows nothing of them, so the guard shim does.
// The rules come from every settings file that may apply (user, project, managed and drop-ins:
// hooks/lib/permission-rule-overlap.js settingsFiles), deny entries only; ask entries are not
// enforced. Matching:
//   - Bash(...) rules use permission-rule-overlap's over-inclusive test against the command,
//     every subcommand, wrapper and quoted shell text in it (`cd /tmp && dd ...` matches
//     Bash(dd:*)). A command it cannot scan in time counts as matching.
//   - a bare tool name refuses every call to that Claude Code tool (EnterPlanMode, WebFetch);
//     an MCP name refuses the tool (mcp__x__delete_users_bookmark), the server (mcp__x) or a
//     glob (mcp__x__delete_*).
//   - any other form, Tool(spec) for a tool other than Bash, cannot be checked here, so it
//     refuses every call to its tool until this file learns the form.
// A settings file that cannot be read refuses every call: the rule it holds might be the one.

import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const overlap = require("../../../hooks/lib/permission-rule-overlap.js");

/** The deny rules that apply in `cwd`: { rules, unreadable }. */
export function loadDenyFloor({ cwd, env = process.env }) {
  return overlap.loadDenyRules(overlap.settingsFiles({ cwd, env }));
}

function globMatch(glob, name) {
  const parts = glob.split("*");
  if (parts.length === 1) return glob === name;
  if (!name.startsWith(parts[0])) return false;
  let pos = parts[0].length;
  for (let i = 1; i < parts.length - 1; i += 1) {
    const at = name.indexOf(parts[i], pos);
    if (at < 0) return false;
    pos = at + parts[i].length;
  }
  const last = parts[parts.length - 1];
  return name.length - pos >= last.length && name.endsWith(last);
}

function mcpRuleMatches(rule, toolName) {
  if (!rule.startsWith("mcp__") || !toolName.startsWith("mcp__")) return false;
  if (rule.includes("*")) return globMatch(rule, toolName);
  if (rule === toolName) return true;
  return !rule.slice("mcp__".length).includes("__") && toolName.startsWith(`${rule}__`);
}

/**
 * Whether the shim checks rule `r` (a loadDenyFloor() rule) in its own form. A rule it cannot
 * check refuses every call to its tool; scripts/harness-doctor.sh lists such rules.
 */
export function denyRuleChecked(r) {
  if (r.tool === "Bash") return r.pattern !== null && r.pattern !== undefined;
  if (r.tool.startsWith("mcp__")) return r.spec === null;
  return r.spec === null || r.spec.trim() === "" || r.spec.trim() === "*";
}

function unchecked(r) {
  return `Claude Code's deny rule ${r.rule} (${r.file}) has a form hov-stack's omp guard cannot check yet, so every ${r.tool} call is refused`;
}

/**
 * The deny verdict for one mapped call ({ tool_name, command? }), or null.
 * `floor` is loadDenyFloor()'s result.
 */
export function denyFloorVerdict(call, floor) {
  if (floor.unreadable.length) {
    return `Claude Code's settings file ${floor.unreadable[0]} cannot be read, so its deny rules cannot be checked`;
  }
  const bashRules = [];
  for (const r of floor.rules) {
    const checked = denyRuleChecked(r);
    if (r.tool === "Bash") {
      if (checked) bashRules.push(r);
      else if (call.tool_name === "Bash") return unchecked(r);
      continue;
    }
    if (r.tool.startsWith("mcp__")) {
      if (!call.tool_name.startsWith("mcp__") || !mcpRuleMatches(r.tool, call.tool_name)) continue;
      return checked ? `Claude Code's deny rule ${r.rule} (${r.file}) refuses ${call.tool_name}` : unchecked(r);
    }
    if (r.tool !== call.tool_name) continue;
    return checked ? `Claude Code's deny rule ${r.rule} (${r.file}) refuses every ${r.tool} call` : unchecked(r);
  }
  if (call.tool_name === "Bash" && typeof call.command === "string") {
    const hit = overlap.bashRulesMayApply(call.command, bashRules);
    if (hit.applies) return `Claude Code's permission rules deny this command: ${hit.reason}`;
  }
  return null;
}
