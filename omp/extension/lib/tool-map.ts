// omp tool calls as the Claude Code tool calls hov-stack's hooks are written for (plan U4).
// Plain JavaScript in a .ts file: node and bun load it.
//
// mapToolCall(name, input, { tools, cwd, home, landed }) returns either { block: reason } or
// { calls: [{ tool_name, tool_input, command?, synthetic? }] }: one Claude-shaped call per thing
// the hooks should judge. `command` is the shell text the deny floor checks; `synthetic` marks
// a call that stands for something omp runs another way (an eval cell, its sh() commands, the
// file a write lands on when a link and `..` take it elsewhere), where a hook's updatedInput
// cannot be applied. `landed` marks that last kind. It is judged before the call only: after the
// call one file has been written, so the PostToolUse mapping passes landed: false and gets a
// write, edit or lsp call as named, whatever its path leads to by then.
//
// Every tool omp 19.4.11 registers is mapped below or sits in one of the lists
// (omp/extension/test/tool-map.test.ts checks a list of them copied from that release's source).
// 19.5.1 registers the same set: tools/builtin-names.ts and extensibility/tool-event-input.ts are
// unchanged between the v19.4.11 and v19.5.1 tags, and its one new file under tools/ (git-rev.ts)
// is a helper, not a tool (#1294).
// A tool in none of them, such as one a later omp release, an extension or a plugin adds, is
// refused with a reason naming this file.

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { cellAsCommand, shellCommands } from "./eval-sh.ts";

const require = createRequire(import.meta.url);
const { resolveReal } = require("../../../hooks/agy/agy-guard.js");

/** Tools that change nothing outside omp's own state: their hooks are the "*" ones (loop-guard). */
export const PASS_THROUGH = new Map([
  ["ask", "AskUserQuestion"],
  ["todo", "TodoWrite"],
  ["web_search", "WebSearch"],
  ["wait", "wait"],
  ["find", "find"],
  ["ast_grep", "ast_grep"],
  ["checkpoint", "checkpoint"],
  ["rewind", "rewind"],
  ["context_notes", "context_notes"],
  ["new_context", "new_context"],
  ["retain", "retain"],
  ["recall", "recall"],
  ["reflect", "reflect"],
  ["memory_edit", "memory_edit"],
  ["learn", "learn"],
  ["think", "think"],
  ["goal", "goal"],
  ["yield", "yield"],
  ["advise", "advise"],
  ["resolve", "resolve"],
  ["reject", "reject"],
  ["propose", "propose"],
  ["report_issue", "report_issue"],
  ["schedule_wakeup", "ScheduleWakeup"],
]);

/**
 * Tools that act on files, processes or remote services in ways no Claude Code hook is written
 * for. omp/hov-omp.yml turns most of them off; this refuses them if one is turned back on.
 */
export const REFUSED = new Map([
  ["ast_edit", "it rewrites files without naming them the way the edit hooks need; use edit"],
  ["debug", "it starts and drives processes outside the shell hooks; run the debugger through bash"],
  ["github", "it acts on GitHub outside the git and gh guards; use gh through bash"],
  ["gitlab", "it acts on GitLab outside the shell guards; use glab through bash"],
  ["manage_skill", "it writes skill files outside the edit hooks; edit the SKILL.md with edit or write"],
  ["security_scan", "it runs scanners outside the shell hooks; run the scanner through bash"],
  ["generate_image", "it spends on an image model with no hook to judge it"],
  ["tts", "it spends on a speech model with no hook to judge it"],
  ["vibe_spawn", "it starts agent sessions outside the hooks; use task"],
  ["vibe_send", "it messages agent sessions outside the hooks; use hov send"],
  ["vibe_wait", "it belongs to vibe sessions, which hov-stack does not start"],
  ["vibe_list", "it belongs to vibe sessions, which hov-stack does not start"],
  ["vibe_kill", "it belongs to vibe sessions, which hov-stack does not start"],
]);

const HASHLINE_HEADER = /^\[(?:([\s\S]+)#[0-9A-Fa-f]{4}|([^#]+))\]$/;

/** A write or edit target as typed, before `..` is dropped: hashline [path#TAG] unwrapped, file:// decoded, ~ expanded. */
function typedPath(raw, home) {
  if (typeof raw !== "string" || !raw.trim()) return null;
  let p = raw.trim();
  const m = HASHLINE_HEADER.exec(p);
  if (m) p = m[1] ?? m[2];
  if (/^file:\/\//i.test(p)) {
    try {
      p = decodeURIComponent(p.replace(/^file:\/\/[^/]*/i, ""));
    } catch {
      return null;
    }
  }
  // Plain concatenation: path.join would drop a `..` here, before landedPath() can follow it.
  if (p === "~" || p.startsWith("~/")) p = home + p.slice(1);
  if (p.includes("\0")) return null;
  if (/^[a-z][a-z0-9+.-]*:/i.test(p) && !/^[a-z]:[\\/]/i.test(p)) return { scheme: p };
  return p;
}

/** The filesystem path a write or edit target names: hashline [path#TAG] unwrapped, ~ expanded, absolute. */
export function targetPath(raw, cwd, home = os.homedir()) {
  const p = typedPath(raw, home);
  return typeof p === "string" ? path.resolve(cwd, p) : p;
}

/**
 * The file the operating system reaches for a write or edit target when the path is walked as
 * typed, if that is a different file from the one targetPath() leads to; otherwise null.
 * targetPath() drops `..` before any link is followed, so for `link/../x` the two differ. omp
 * hands an absolute path to the system as typed and flattens a relative one, so the guards judge
 * both. A link with no `..` around it is one file either way and gets no second path: the hooks
 * see the name the call gave, as they do under Claude Code.
 *
 * Returns { unfollowed: true } when the guard cannot follow either reading to its end (a link
 * loop, too many links, a folder it cannot read).
 */
export function landedPath(raw, cwd, home = os.homedir()) {
  const p = typedPath(raw, home);
  if (typeof p !== "string") return null;
  const landed = resolveReal(p, cwd);
  const flattened = resolveReal(path.resolve(cwd, p), cwd);
  if (landed === null || flattened === null) return { unfollowed: true };
  return landed === flattened ? null : landed;
}

const UNFOLLOWED =
  "names a path the guard cannot follow to the file it lands on (a link loop, too many links, or a folder it cannot read), so its hooks cannot judge it";

/**
 * { calls }: each [call, raw target] pair's call, followed by a second call for the file the write
 * lands on when landedPath() names another one. { block } when a target cannot be followed.
 * With follow false, the calls as named.
 */
function withLanded(pairs, cwd, home, follow) {
  if (!follow) return { calls: pairs.map(([call]) => call) };
  const calls = [];
  for (const [call, raw] of pairs) {
    const landed = landedPath(raw, cwd, home);
    if (landed !== null && typeof landed === "object") return { block: `${call.tool_name.toLowerCase()} call ${UNFOLLOWED}` };
    calls.push(call);
    if (landed !== null) {
      calls.push({ ...call, tool_input: { ...call.tool_input, file_path: landed }, path: landed, synthetic: true, landed: true });
    }
  }
  return { calls };
}

/**
 * The Claude Code name of an MCP tool, from what omp recorded about it: mcp__<server>__<tool>.
 * omp names a plugin's server <plugin>:<server> (discovery/claude-plugins.ts); Claude Code names
 * the same server plugin_<plugin>_<server>, as in mcp__plugin_playwright_playwright__browser_click.
 * The omp-side tool name (mcp__hov_omp_hov_inbox) is the same whether the model calls the tool
 * directly or runs it as a bash-mounted command: both fire tool_call under that name.
 */
export function mcpClaudeName(name, tools) {
  const list = typeof tools === "function" ? tools() : tools;
  const info = (list || []).find(t => t && t.name === name);
  if (!info || !info.mcpServerName || !info.mcpToolName) return null;
  const server = String(info.mcpServerName);
  const colon = server.indexOf(":");
  const claudeServer = colon > 0 ? `plugin_${server.slice(0, colon)}_${server.slice(colon + 1)}` : server;
  return `mcp__${claudeServer}__${info.mcpToolName}`;
}

/**
 * The file headers of a hashline patch: lines `[PATH#TAG]` or `[PATH]`, or the legacy `¶PATH#TAG`,
 * read as omp 19.4.11 reads them (extensibility/tool-event-input.ts extractHashlinePaths).
 */
export function hashlinePaths(input) {
  if (typeof input !== "string" || !input) return [];
  const text = input.startsWith("﻿") ? input.slice(1) : input;
  const out = [];
  for (const rawLine of text.split("\n")) {
    const line = rawLine.replace(/\p{White_Space}+$/u, "");
    let body;
    if (line.startsWith("[") && line.endsWith("]")) body = line.slice(1, -1);
    else if (line.trimStart().startsWith("¶")) body = line.trimStart().replace(/^¶+/, "");
    else continue;
    const trimmed = body.trim();
    if (!trimmed) continue;
    const tag = /#[0-9a-fA-F]{4}$/u.exec(trimmed);
    let p = tag ? trimmed.slice(0, tag.index) : trimmed;
    if (p.length >= 2 && (p[0] === '"' || p[0] === "'") && p[0] === p[p.length - 1]) p = p.slice(1, -1);
    if (p) out.push(p);
  }
  return out;
}

const EVAL_MAGIC =/^%(load|pip|bun|environment)(?:[ \t]+([\s\S]*))?$/;

function magicArgs(raw) {
  const text = raw.trim();
  const m = /^(["'])([\s\S]*)\1$/.exec(text);
  if (m) return [m[2]];
  return text ? text.split(/[ \t]+/) : [];
}

/**
 * omp's eval magic lines (eval/input.ts prepareEvalSource): `%load <file>` runs that file as the
 * cell, `%bun add <packages>` installs packages, `%environment` picks the dependency set. Returns
 * { code } (the code the cell will run), { calls } or { block }.
 */
export function evalMagic(code, lang, cwd, home = os.homedir()) {
  const m = EVAL_MAGIC.exec(code.trim());
  if (!m || (lang === "py" && m[1] !== "load")) return { code };
  const rest = m[2] ?? "";
  if (/[\r\n]/.test(rest)) return { code };
  if (m[1] === "environment" || m[1] === "pip") return { calls: [{ tool_name: "Bash", tool_input: { command: `: omp eval ${code.trim()}` }, synthetic: true }] };
  if (m[1] === "bun") {
    const command = `bun ${rest.trim()}`;
    return { calls: [{ tool_name: "Bash", tool_input: { command, description: "%bun in an omp eval cell" }, command, synthetic: true }] };
  }
  const args = magicArgs(rest);
  if (args.length !== 1) return { block: "eval %load needs exactly one script path" };
  const [file] = args;
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(file) && !/^file:\/\//i.test(file)) {
    return { block: `eval %load ${file} names a script the guard cannot read; load a local file path` };
  }
  const p = targetPath(file, cwd, home);
  if (typeof p !== "string") return { block: `eval %load ${file} names a script the guard cannot read` };
  // The guard reads the script to judge it, so it has to read the file that will run.
  const landed = landedPath(file, cwd, home);
  if (landed !== null && typeof landed === "object") return { block: `eval %load ${file} ${UNFOLLOWED}` };
  if (landed !== null) {
    return { block: `eval %load ${file} reaches its script through a link and "..", so the guard cannot tell which file would run; name the script's own path` };
  }
  try {
    return { code: readFileSync(p, "utf8") };
  } catch (err) {
    return { block: `eval %load ${file}: the guard cannot read ${p} (${err && err.code}), so it cannot judge the script` };
  }
}

function isolatedTask(input) {
  if (!input || typeof input !== "object") return false;
  if (input.isolated === true) return true;
  return Array.isArray(input.tasks) && input.tasks.some(t => t && t.isolated === true);
}

/**
 * Map one omp tool call. `tools` is pi.getAllTools() or a function returning it (read only for
 * a name no list here holds, to find MCP tools), `cwd` the session's working directory.
 */
export function mapToolCall(name, input, { tools, cwd, home, landed = true } = {}) {
  const args = input && typeof input === "object" ? input : {};
  const where = cwd || process.cwd();
  switch (name) {
    case "bash": {
      if (typeof args.command !== "string") return { block: "bash call with no command string" };
      return { calls: [{ tool_name: "Bash", tool_input: { ...args }, command: args.command }] };
    }
    case "eval": {
      const lang = args.language === undefined ? "js" : args.language;
      const magic = evalMagic(typeof args.code === "string" ? args.code : "", lang, where, home);
      if (magic.block) return { block: magic.block };
      if (magic.calls) return { calls: magic.calls };
      const { code } = magic;
      const found = shellCommands(code, lang);
      if (found.refuse) return { block: `eval cell refused: ${found.refuse}` };
      const cell = cellAsCommand(code, lang);
      const calls = [{ tool_name: "Bash", tool_input: { command: cell, description: "omp eval cell" }, synthetic: true }];
      for (const command of found.commands) {
        calls.push({ tool_name: "Bash", tool_input: { command, description: "sh() in an omp eval cell" }, command, synthetic: true });
      }
      return { calls };
    }
    case "write": {
      const p = targetPath(args.path, where, home);
      if (p === null) return { block: "write call whose target path cannot be read" };
      const file = typeof p === "string" ? p : p.scheme;
      return withLanded([[{ tool_name: "Write", tool_input: { file_path: file, content: args.content }, path: p }, args.path]], where, home, landed);
    }
    case "edit": {
      // Every file any field names: path, paths, and each [PATH#TAG] header in a hashline patch
      // (omp skips the headers when path is set, extensibility/tool-event-input.ts).
      const raw = [...new Set([args.path, ...(Array.isArray(args.paths) ? args.paths : []), ...hashlinePaths(args.input), ...hashlinePaths(args._input)])].filter(
        r => r !== undefined,
      );
      const paths = raw.map(r => targetPath(r, where, home));
      if (!paths.length || paths.some(p => p === null)) {
        return { block: "edit call whose target file cannot be read from its input, so its hooks cannot judge it" };
      }
      return withLanded(
        paths.map((p, i) => [{ tool_name: "Edit", tool_input: { ...args, file_path: typeof p === "string" ? p : p.scheme }, path: p }, raw[i]]),
        where,
        home,
        landed,
      );
    }
    case "read": {
      const raw = typeof args.path === "string" ? args.path : "";
      if (/^https?:\/\//i.test(raw)) return { calls: [{ tool_name: "WebFetch", tool_input: { url: raw, prompt: "" } }] };
      const p = targetPath(raw, where, home);
      const file = p === null ? raw : typeof p === "string" ? p : p.scheme;
      return { calls: [{ tool_name: "Read", tool_input: { ...args, file_path: file } }] };
    }
    case "grep":
      return { calls: [{ tool_name: "Grep", tool_input: { ...args } }] };
    case "glob":
      return { calls: [{ tool_name: "Glob", tool_input: { ...args } }] };
    case "lsp": {
      // lsp/types.ts lspSchema. rename (applied unless apply: false), rename_file and an applied
      // code action write files the language server picks; the hooks see an Edit of the file the
      // call names. request sends any method to the server, which may answer with edits.
      const action = args.action;
      const writes =
        (action === "rename" && args.apply !== false) || action === "rename_file" || (action === "code_actions" && args.apply === true);
      if (action === "request") {
        return { block: "lsp request sends any method to the language server, and its edits reach no hook; use the named lsp actions" };
      }
      if (!writes) return { calls: [{ tool_name: "lsp", tool_input: { ...args } }] };
      const targets = [args.file];
      if (action === "rename_file") targets.push(args.new_name);
      const paths = targets.map(t => targetPath(t, where, home));
      if (paths.some(p => typeof p !== "string")) {
        return { block: `lsp ${action} names no file the guard can read, so its edit hooks cannot judge it` };
      }
      return withLanded(
        paths.map((p, i) => [{ tool_name: "Edit", tool_input: { ...args, file_path: p }, path: p }, targets[i]]),
        where,
        home,
        landed,
      );
    }
    case "task": {
      if (isolatedTask(args)) {
        return {
          block: "isolated subagents start without hov-stack's guard extension, so their tool calls would reach no hook; run the task without isolated: true",
        };
      }
      return { calls: [{ tool_name: "Agent", tool_input: { ...args } }] };
    }
    default:
      break;
  }
  if (REFUSED.has(name)) return { block: `omp's ${name} tool is refused under hov-stack: ${REFUSED.get(name)}` };
  if (name.startsWith("vibe_")) return { block: `omp's ${name} tool is refused under hov-stack: it belongs to vibe sessions, which hov-stack does not start` };
  if (PASS_THROUGH.has(name)) return { calls: [{ tool_name: PASS_THROUGH.get(name), tool_input: { ...args } }] };
  const mcp = mcpClaudeName(name, tools);
  if (mcp) return { calls: [{ tool_name: mcp, tool_input: { ...args } }] };
  return {
    block: `omp tool ${name} is not in hov-stack's tool map (omp/extension/lib/tool-map.ts), so no hook can judge it; add it there with the Claude Code tool it acts like`,
  };
}
