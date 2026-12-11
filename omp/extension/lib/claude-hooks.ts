// Run Claude Code's PreToolUse hooks for an omp tool call (plan KTD5, U4). Plain JavaScript in a
// .ts file: node and bun load it.
//
// Sources, read on every call so an edit applies at once:
//   - hooks.PreToolUse in every Claude Code settings file that may apply to the working
//     directory (hooks/lib/permission-rule-overlap.js settingsFiles: CLAUDE_CONFIG_DIR, the
//     user's ~/.claude, project .claude/settings{,.local}.json up to the git root and the owning
//     checkout of a worktree, managed settings and their drop-ins);
//   - hooks.PreToolUse in each plugin folder listed in HOV_OMP_HOOK_DIRS (bin/hov-omp sets it):
//     the manifest's `hooks` (a path, a list of paths or the config itself), else
//     hooks/hooks.json. Those commands run with CLAUDE_PLUGIN_ROOT set to the folder.
//
// As in Claude Code, every hook whose matcher takes the tool name runs, all at once, each with
// the payload on stdin, and an identical command runs once. The verdicts, strictest first:
//   deny   exit 2 (reason: stderr), or stdout JSON with hookSpecificOutput.permissionDecision
//          "deny", decision "block"/"deny", or continue: false;
//   error  the hook could not run, ran past its timeout (default 60 s), exited non-zero other
//          than 2, or printed something that is not JSON. Claude Code lets the call through
//          there; this shim refuses it, since an unseen verdict may have been a deny;
//   ask    permissionDecision "ask";
//   allow  empty stdout, or JSON with no decision. An updatedInput rides along.
// A hook of a type other than "command" is an error verdict for every tool its matcher takes.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";

const require = createRequire(import.meta.url);
const overlap = require("../../../hooks/lib/permission-rule-overlap.js");

export const DEFAULT_TIMEOUT_S = 60;
const OUTPUT_CAP = 1024 * 1024;

class ConfigError extends Error {}

function readJson(file) {
  let text;
  try {
    text = readFileSync(file, "utf8");
  } catch (err) {
    if (err && (err.code === "ENOENT" || err.code === "ENOTDIR")) return null;
    throw new ConfigError(`cannot read ${file}: ${err && err.message}`);
  }
  try {
    return JSON.parse(text);
  } catch (err) {
    throw new ConfigError(`${file} is not valid JSON: ${err && err.message}`);
  }
}

function preToolUse(config, source, pluginRoot) {
  const hooks = config && typeof config === "object" ? (config.hooks ?? config) : null;
  const groups = hooks && typeof hooks === "object" ? hooks.PreToolUse : undefined;
  if (groups === undefined) return [];
  if (!Array.isArray(groups)) throw new ConfigError(`${source}: hooks.PreToolUse is not a list`);
  const out = [];
  for (const group of groups) {
    if (!group || typeof group !== "object" || !Array.isArray(group.hooks)) {
      throw new ConfigError(`${source}: a PreToolUse entry has no hooks list`);
    }
    for (const hook of group.hooks) {
      out.push({ matcher: group.matcher, hook, source, pluginRoot });
    }
  }
  return out;
}

function pluginHookConfigs(dir) {
  const configs = [];
  const manifestFile = path.join(dir, ".claude-plugin", "plugin.json");
  const manifest = readJson(manifestFile);
  const declared = manifest && manifest.hooks;
  const files = new Set();
  if (typeof declared === "string") files.add(path.resolve(dir, declared));
  else if (Array.isArray(declared)) {
    for (const p of declared) if (typeof p === "string") files.add(path.resolve(dir, p));
  } else if (declared && typeof declared === "object") configs.push({ config: declared, source: manifestFile });
  files.add(path.join(dir, "hooks", "hooks.json"));
  for (const file of files) {
    const config = readJson(file);
    if (config !== null) configs.push({ config, source: file });
  }
  return configs;
}

/**
 * Every PreToolUse hook that applies in `cwd`: [{ matcher, hook, source, pluginRoot }].
 * Throws an Error naming the file when one cannot be read.
 */
export function loadHooks({ cwd, env = process.env }) {
  const entries = [];
  for (const file of overlap.settingsFiles({ cwd, env })) {
    const config = readJson(file);
    if (config !== null) entries.push(...preToolUse(config, file, undefined));
  }
  for (const dir of String(env.HOV_OMP_HOOK_DIRS || "").split(path.delimiter)) {
    if (!dir) continue;
    for (const { config, source } of pluginHookConfigs(dir)) entries.push(...preToolUse(config, source, dir));
  }
  return entries;
}

/** Claude Code's matcher test: empty or "*" takes every tool, a plain list is exact names, anything else a regex. */
export function matcherMatches(matcher, toolName) {
  if (matcher === undefined || matcher === null || matcher === "" || matcher === "*") return true;
  if (typeof matcher !== "string") return true;
  if (/^[A-Za-z0-9_|-]+$/.test(matcher)) return matcher.split("|").includes(toolName);
  try {
    return new RegExp(matcher).test(toolName);
  } catch {
    return true;
  }
}

function label(entry) {
  const cmd = typeof entry.hook.command === "string" ? entry.hook.command : JSON.stringify(entry.hook);
  return `hook \`${cmd.length > 120 ? `${cmd.slice(0, 117)}...` : cmd}\` (${entry.source})`;
}

/** Read one hook run's outcome as a verdict. */
export function interpret({ code, signal, stdout, stderr, timedOut, spawnError, timeoutS }, name) {
  const tail = text => String(text || "").trim().slice(-400);
  if (spawnError) return { verdict: "error", reason: `${name} could not start: ${spawnError}` };
  if (timedOut) return { verdict: "error", reason: `${name} gave no answer within ${timeoutS} s` };
  if (code === 2) return { verdict: "deny", reason: tail(stderr) || `${name} exited 2` };
  if (code !== 0) {
    const how = code === null ? `was stopped by ${signal}` : `exited ${code}`;
    return { verdict: "error", reason: `${name} ${how}${tail(stderr) ? `: ${tail(stderr)}` : ""}` };
  }
  const out = String(stdout || "").trim();
  if (!out) return { verdict: "allow" };
  let json;
  try {
    json = JSON.parse(out);
  } catch {
    return { verdict: "error", reason: `${name} printed output that is not JSON: ${out.slice(0, 200)}` };
  }
  if (!json || typeof json !== "object" || Array.isArray(json)) {
    return { verdict: "error", reason: `${name} printed JSON that is not an object` };
  }
  if (json.continue === false) return { verdict: "deny", reason: json.stopReason || `${name} stopped the call` };
  const h = json.hookSpecificOutput && typeof json.hookSpecificOutput === "object" ? json.hookSpecificOutput : {};
  const decision = h.permissionDecision ?? json.decision;
  const reason = h.permissionDecisionReason ?? json.reason;
  if (decision === "deny" || decision === "block") return { verdict: "deny", reason: reason || `${name} denied the call` };
  if (decision === "ask") return { verdict: "ask", reason: reason || `${name} asks for confirmation` };
  const updatedInput = h.updatedInput && typeof h.updatedInput === "object" ? h.updatedInput : undefined;
  return updatedInput ? { verdict: "allow", updatedInput } : { verdict: "allow" };
}

/** Run one command hook with `payload` on stdin. */
export function runHook(entry, payload, { cwd, env = process.env }) {
  const name = label(entry);
  const { hook } = entry;
  if (hook.type !== undefined && hook.type !== "command") {
    return Promise.resolve({ verdict: "error", reason: `${name} is a ${hook.type} hook, which hov-stack's omp guard cannot run` });
  }
  if (typeof hook.command !== "string" || !hook.command.trim()) {
    return Promise.resolve({ verdict: "error", reason: `${name} has no command` });
  }
  const timeoutS = Number(hook.timeout) > 0 ? Number(hook.timeout) : DEFAULT_TIMEOUT_S;
  const childEnv = { ...env, CLAUDE_PROJECT_DIR: env.CLAUDE_PROJECT_DIR || cwd };
  if (entry.pluginRoot) childEnv.CLAUDE_PLUGIN_ROOT = entry.pluginRoot;
  return new Promise(resolve => {
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    let settled = false;
    let timer;
    const finish = result => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(interpret({ ...result, stdout, stderr, timedOut, timeoutS }, name));
    };
    let child;
    try {
      child = spawn("sh", ["-c", hook.command], { cwd, env: childEnv, detached: true, stdio: ["pipe", "pipe", "pipe"] });
    } catch (err) {
      finish({ spawnError: err && err.message });
      return;
    }
    timer = setTimeout(() => {
      timedOut = true;
      try {
        process.kill(-child.pid, "SIGKILL");
      } catch {
        try {
          child.kill("SIGKILL");
        } catch {
          /* already gone */
        }
      }
      finish({ code: null, signal: "SIGKILL" });
    }, timeoutS * 1000);
    child.stdout.on("data", d => {
      if (stdout.length < OUTPUT_CAP) stdout += d;
    });
    child.stderr.on("data", d => {
      if (stderr.length < OUTPUT_CAP) stderr += d;
    });
    child.on("error", err => finish({ spawnError: err && err.message }));
    child.on("close", (code, signal) => finish({ code, signal }));
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(payload));
  });
}

/**
 * Run every hook that matches payload.tool_name. Returns
 * { verdict: "allow"|"ask"|"deny"|"error", reason?, updatedInputs: object[], ran: number }.
 */
export async function runMatchingHooks(entries, payload, opts) {
  const seen = new Set();
  const chosen = [];
  for (const entry of entries) {
    if (!matcherMatches(entry.matcher, payload.tool_name)) continue;
    const key = `${entry.pluginRoot || ""}\0${typeof entry.hook.command === "string" ? entry.hook.command : JSON.stringify(entry.hook)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    chosen.push(entry);
  }
  const results = await Promise.all(chosen.map(entry => runHook(entry, payload, opts)));
  const updatedInputs = results.filter(r => r.updatedInput).map(r => r.updatedInput);
  for (const verdict of ["deny", "error", "ask"]) {
    const hit = results.find(r => r.verdict === verdict);
    if (hit) return { verdict, reason: hit.reason, updatedInputs, ran: chosen.length };
  }
  return { verdict: "allow", updatedInputs, ran: chosen.length };
}

export { ConfigError };
