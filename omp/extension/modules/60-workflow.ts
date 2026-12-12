// /workflow slash command for running hov-stack workflow scripts on omp's JS eval kernel (plan U13).
// Plain JavaScript in a .ts file: node and bun load it.

import { existsSync, realpathSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { buildEvalSnippet } from "../../workflow-shim.js";

const SHIM_PATH = fileURLToPath(new URL("../../workflow-shim.js", import.meta.url));
const STACK_WORKFLOWS = fileURLToPath(new URL("../../../workflows", import.meta.url));

/** Parse `/workflow <name> [target] [key=value ...]` command arguments. */
export function parseWorkflowCommandArgs(rawArgs) {
  const tokens = String(rawArgs || "").trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return { name: "", args: {} };
  const [name, ...rest] = tokens;
  const args = {};
  for (const token of rest) {
    const eq = token.indexOf("=");
    if (eq > 0) {
      args[token.slice(0, eq)] = token.slice(eq + 1);
    } else if (!("target" in args)) {
      args.target = token;
    }
  }
  return { name, args };
}

/** Resolve a bare shipped workflow name strictly inside hov-stack's trusted `workflows/` root. */
export function resolveWorkflowPath(name, stackWorkflows = STACK_WORKFLOWS) {
  if (typeof name !== "string") return null;
  const trimmed = name.trim();
  if (!trimmed || trimmed.includes("/") || trimmed.includes("\\") || trimmed.includes("..")) return null;
  const stem = trimmed.endsWith(".js") ? trimmed.slice(0, -3) : trimmed;
  if (!/^[A-Za-z0-9._-]+$/.test(stem) || stem === "." || stem === "..") return null;
  let trustedRoot;
  try {
    trustedRoot = realpathSync(stackWorkflows);
  } catch {
    return null;
  }
  const candidate = path.join(trustedRoot, `${stem}.js`);
  if (!existsSync(candidate)) return null;
  try {
    const realCandidate = realpathSync(candidate);
    const prefix = trustedRoot.endsWith(path.sep) ? trustedRoot : trustedRoot + path.sep;
    if (!realCandidate.startsWith(prefix)) return null;
    if (!statSync(realCandidate).isFile()) return null;
    return realCandidate;
  } catch {
    return null;
  }
}

export default function workflowCommand(pi) {
  if (typeof pi.registerCommand !== "function") return;
  pi.registerCommand("workflow", {
    description: "Run a hov-stack workflow script through omp's JS eval kernel (omp/workflow-shim.js)",
    handler: async (rawArgs, ctx) => {
      const { name, args } = parseWorkflowCommandArgs(rawArgs);
      if (!name) {
        ctx && ctx.ui && ctx.ui.notify && ctx.ui.notify("Usage: /workflow <name> [target] [key=value ...]", "warning");
        return;
      }
      const wfPath = resolveWorkflowPath(name);
      if (!wfPath) {
        ctx && ctx.ui && ctx.ui.notify && ctx.ui.notify(`Workflow not found: ${name}`, "error");
        return;
      }
      const snippet = buildEvalSnippet(SHIM_PATH, wfPath, args);
      const prompt = [
        `Run hov-stack workflow \`${path.basename(wfPath)}\` using the \`eval\` tool (\`language: "js"\`) with:`,
        "```js",
        snippet,
        "```",
        "Report the workflow's returned phases, logs, and final result.",
      ].join("\n");
      pi.sendUserMessage(prompt);
    },
  });
}
