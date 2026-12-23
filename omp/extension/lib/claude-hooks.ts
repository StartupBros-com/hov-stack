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
import { readFileSync, realpathSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";

const require = createRequire(import.meta.url);
const overlap = require("../../../hooks/lib/permission-rule-overlap.js");
const workspaceTrust = require("../../../hooks/lib/workspace-trust.js");

export const DEFAULT_TIMEOUT_S = 60;
const OUTPUT_CAP = 1024 * 1024;
const MAX_JSON_CACHE = 256;
const MAX_TRUST_CACHE = 32;
// Racy-mtime guard (mirrors git's racy-clean rule): bypass the stat cache for files modified
// within the last 50 ms so back-to-back writes on coarse-jiffy filesystems never read stale data.
const RACY_MTIME_MS = 50;

const jsonCache = new Map();
const trustCache = new Map();

class ConfigError extends Error {}

function statInfo(file) {
  try {
    const st = statSync(file, { bigint: true });
    return {
      sig: `${st.ino}:${st.size}:${st.mtimeNs}:${st.ctimeNs}`,
      mtimeMs: Number(st.mtimeNs / 1_000_000n),
    };
  } catch (err) {
    if (err && (err.code === "ENOENT" || err.code === "ENOTDIR")) return null;
    return undefined;
  }
}

function setBounded(map, key, val, limit) {
  if (map.size >= limit && !map.has(key)) {
    const first = map.keys().next().value;
    if (first !== undefined) map.delete(first);
  }
  map.set(key, val);
}

function readJson(file) {
  const st = statInfo(file);
  if (st === null) {
    jsonCache.delete(file);
    return null;
  }
  if (st !== undefined) {
    const hit = jsonCache.get(file);
    if (hit && hit.sig === st.sig && Date.now() - st.mtimeMs >= RACY_MTIME_MS) {
      return hit.value;
    }
  }
  let text;
  try {
    text = readFileSync(file, "utf8");
  } catch (err) {
    jsonCache.delete(file);
    if (err && (err.code === "ENOENT" || err.code === "ENOTDIR")) return null;
    throw new ConfigError(`cannot read ${file}: ${err && err.message}`);
  }
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (err) {
    jsonCache.delete(file);
    throw new ConfigError(`${file} is not valid JSON: ${err && err.message}`);
  }
  if (st !== undefined) {
    setBounded(jsonCache, file, { sig: st.sig, value: parsed }, MAX_JSON_CACHE);
  }
  return parsed;
}

function eventEntries(config, eventName, source, pluginRoot) {
  const hooks = config && typeof config === "object" ? (config.hooks ?? config) : null;
  const groups = hooks && typeof hooks === "object" ? hooks[eventName] : undefined;
  if (groups === undefined) return [];
  if (!Array.isArray(groups)) throw new ConfigError(`${source}: hooks.${eventName} is not a list`);
  const out = [];
  for (const group of groups) {
    if (!group || typeof group !== "object" || !Array.isArray(group.hooks)) {
      throw new ConfigError(`${source}: a ${eventName} entry has no hooks list`);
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

function canonicalDir(dir) {
  try {
    return realpathSync(dir);
  } catch {
    return path.resolve(dir);
  }
}

function loadTrustedProjects(file) {
  const st = statInfo(file);
  if (!st) {
    trustCache.delete(file);
    return null;
  }
  const hit = trustCache.get(file);
  if (hit && hit.sig === st.sig && Date.now() - st.mtimeMs >= RACY_MTIME_MS) {
    return hit.trusted;
  }
  let config;
  try {
    config = JSON.parse(readFileSync(file, "utf8"));
  } catch {
    trustCache.delete(file);
    return null;
  }
  const projects = config && typeof config === "object" && !Array.isArray(config) ? config.projects : null;
  if (!projects || typeof projects !== "object" || Array.isArray(projects)) {
    trustCache.delete(file);
    return null;
  }
  const trusted = new Set();
  for (const [key, entry] of Object.entries(projects)) {
    if (entry && typeof entry === "object" && entry.hasTrustDialogAccepted === true) {
      trusted.add(key);
    }
  }
  setBounded(trustCache, file, { sig: st.sig, trusted }, MAX_TRUST_CACHE);
  return trusted;
}

function isProjectDirInTrustedSet(projectDir, trusted) {
  if (!trusted || trusted.size === 0) return false;
  const resolved = path.resolve(projectDir);
  if (trusted.has(resolved)) return true;
  const candidates = new Set([resolved, canonicalDir(projectDir)]);
  // Linked worktree under <checkout>/.claude/worktrees/<slug>: inherit the owning checkout's trust.
  for (const d of [...candidates]) {
    const worktrees = path.dirname(d);
    const dotClaude = path.dirname(worktrees);
    if (path.basename(worktrees) === "worktrees" && path.basename(dotClaude) === ".claude") {
      const owner = path.dirname(dotClaude);
      candidates.add(owner);
      candidates.add(canonicalDir(owner));
    }
  }
  for (const key of candidates) {
    if (trusted.has(key)) return true;
  }
  return false;
}

/**
 * True only when Claude Code's trust store (`~/.claude.json`) explicitly marks `projectDir`
 * (or its resolved realpath / owning worktree checkout) as `hasTrustDialogAccepted: true`.
 * Fails closed (returns false) when the config is missing, unreadable, or lacks trust.
 */
export function isProjectDirTrusted(projectDir, { env = process.env, home = env.HOME || env.USERPROFILE || os.homedir() } = {}) {
  const file = workspaceTrust.configPath({ home, env });
  const trusted = loadTrustedProjects(file);
  return isProjectDirInTrustedSet(projectDir, trusted);
}

function isOperatorSettingsFile(file, env, home) {
  const resolved = path.resolve(file);
  const userDirs = [];
  if (env.CLAUDE_CONFIG_DIR) userDirs.push(path.resolve(env.CLAUDE_CONFIG_DIR));
  if (home) userDirs.push(path.resolve(home, ".claude"));
  for (const dir of userDirs) {
    if (resolved === path.join(dir, "settings.json")) return true;
  }
  const managedDirs = env.CLAUDE_HOOK_MANAGED_SETTINGS_DIR
    ? [path.resolve(env.CLAUDE_HOOK_MANAGED_SETTINGS_DIR)]
    : (process.platform === "darwin"
      ? ["/Library/Application Support/ClaudeCode"]
      : process.platform === "win32"
        ? ["C:\\Program Files\\ClaudeCode"]
        : ["/etc/claude-code"]);
  for (const dir of managedDirs) {
    if (resolved === path.join(dir, "managed-settings.json")) return true;
    if (resolved.startsWith(path.join(dir, "managed-settings.d") + path.sep)) return true;
  }
  return false;
}

/**
 * Every hook for `eventName` that applies in `cwd`: [{ matcher, hook, source, pluginRoot }].
 * When `requireProjectTrust` is true, repo-controlled `.claude/settings{,.local}.json` files
 * are skipped unless that project directory is explicitly trusted in Claude Code's trust store.
 * Throws an Error naming the file when one cannot be read.
 */
export function loadEventHooks(eventName, { cwd, env = process.env, requireProjectTrust = false }) {
  const home = env.HOME || env.USERPROFILE || os.homedir();
  const entries = [];
  let trustedProjects;
  for (const file of overlap.settingsFiles({ cwd, env })) {
    if (requireProjectTrust && !isOperatorSettingsFile(file, env, home)) {
      // Skip non-existent candidate settings files before consulting the ~900 KB trust store.
      if (statInfo(file) === null) continue;
      if (trustedProjects === undefined) {
        trustedProjects = loadTrustedProjects(workspaceTrust.configPath({ home, env }));
      }
      const projectDir = path.dirname(path.dirname(path.resolve(file)));
      if (!isProjectDirInTrustedSet(projectDir, trustedProjects)) continue;
    }
    const config = readJson(file);
    if (config !== null) entries.push(...eventEntries(config, eventName, file, undefined));
  }
  for (const dir of String(env.HOV_OMP_HOOK_DIRS || "").split(path.delimiter)) {
    if (!dir) continue;
    for (const { config, source } of pluginHookConfigs(dir)) entries.push(...eventEntries(config, eventName, source, dir));
  }
  return entries;
}

/**
 * Every PreToolUse hook that applies in `cwd`: [{ matcher, hook, source, pluginRoot }].
 * Throws an Error naming the file when one cannot be read.
 */
export function loadHooks(opts) {
  return loadEventHooks("PreToolUse", opts);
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

/**
 * Run one command hook with `payload` on stdin and return its raw process result.
 * Used directly by non-blocking lifecycle hooks (20-hooks.ts) and wrapped by runHook() for guards.
 */
export function runRawHook(entry, payload, { cwd, env = process.env, timeoutOverrideS } = {}) {
  const { hook } = entry;
  const configuredS = Number(hook.timeout) > 0 ? Number(hook.timeout) : DEFAULT_TIMEOUT_S;
  const timeoutS = Number(timeoutOverrideS) > 0 ? Number(timeoutOverrideS) : configuredS;
  if (hook.type !== undefined && hook.type !== "command") {
    return Promise.resolve({ unsupportedType: hook.type, timeoutS });
  }
  if (typeof hook.command !== "string" || !hook.command.trim()) {
    return Promise.resolve({ missingCommand: true, timeoutS });
  }
  const childEnv = { ...env, CLAUDE_PROJECT_DIR: env.CLAUDE_PROJECT_DIR || cwd };
  // omp's commands get omp's own PATH, so hov-guard may look for its rm stand-in there, but only
  // while omp's builtin rm, which its shell finds before PATH, is off. bin/hov-omp turns it off.
  if (/^(?!0$|false$)./i.test(env.PI_DISABLE_RM_BUILTIN || "")) childEnv.HOV_GUARD_SHELL = "inherit";
  else delete childEnv.HOV_GUARD_SHELL;
  if (entry.pluginRoot) childEnv.CLAUDE_PLUGIN_ROOT = entry.pluginRoot;
  const { promise, resolve } = Promise.withResolvers();
  let stdout = "";
  let stderr = "";
  let timedOut = false;
  let settled = false;
  let timer;
  const finish = result => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    resolve({ ...result, stdout, stderr, timedOut, timeoutS });
  };
  let child;
  try {
    child = spawn("sh", ["-c", hook.command], { cwd, env: childEnv, detached: true, stdio: ["pipe", "pipe", "pipe"] });
  } catch (err) {
    finish({ spawnError: err && err.message });
    return promise;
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
  return promise;
}

/** Parse raw hook output for non-blocking Claude Code lifecycle hooks. */
export function extractHookOutput(raw) {
  if (!raw || raw.spawnError || raw.timedOut || raw.unsupportedType || raw.missingCommand) {
    return { ok: false, blocked: false, reason: "", additionalContext: "", plainText: "" };
  }
  const stderrText = String(raw.stderr || "").trim();
  if (raw.code === 2) {
    return { ok: true, blocked: true, reason: stderrText || "Hook exited 2", additionalContext: "", plainText: "" };
  }
  if (raw.code !== 0) {
    return { ok: false, blocked: false, reason: "", additionalContext: "", plainText: "" };
  }
  const out = String(raw.stdout || "").trim();
  if (!out) return { ok: true, blocked: false, reason: "", additionalContext: "", plainText: "" };
  try {
    const json = JSON.parse(out);
    if (json && typeof json === "object" && !Array.isArray(json)) {
      const h = json.hookSpecificOutput && typeof json.hookSpecificOutput === "object" ? json.hookSpecificOutput : {};
      const decision = h.decision ?? json.decision;
      const blocked = decision === "block" || decision === "deny" || json.continue === false;
      const reason = String(h.reason ?? json.reason ?? json.stopReason ?? "").trim();
      const ctxParts = [h.additionalContext, json.additionalContext, json.systemMessage]
        .filter(v => typeof v === "string" && v.trim())
        .map(v => v.trim());
      return { ok: true, blocked, reason, additionalContext: [...new Set(ctxParts)].join("\n\n"), plainText: "" };
    }
  } catch {
    // Plain-text stdout (e.g. PreCompact/compact-preserve.js) is valid in Claude Code lifecycle hooks.
  }
  return { ok: true, blocked: false, reason: "", additionalContext: "", plainText: out };
}

/** Run one command hook with `payload` on stdin (PreToolUse guard contract). */
export async function runHook(entry, payload, opts) {
  const name = label(entry);
  const raw = await runRawHook(entry, payload, opts);
  if (raw.unsupportedType) {
    return { verdict: "error", reason: `${name} is a ${raw.unsupportedType} hook, which hov-stack's omp guard cannot run` };
  }
  if (raw.missingCommand) return { verdict: "error", reason: `${name} has no command` };
  return interpret(raw, name);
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
