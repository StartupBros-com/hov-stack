// x-mcp-budget mod ported to omp (plan U7, parity with mods/x-mcp-budget/hooks/register.ts).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Shares the exact same UTC-day ledger directory and JSON schema as Claude Code's x-mcp-budget mod:
//   $XDG_STATE_HOME/x-mcp-budget/<YYYY-MM-DD>/<sessionId>.json
//   (else ~/.local/state/x-mcp-budget/<YYYY-MM-DD>/<sessionId>.json)
//
// Before an X MCP call:
//   - Refuses the call when today's estimated spend across all sessions has reached dailyUsd.
//   - Lowers max_results > maxResults on any X MCP call, and sets max_results = maxResults when
//     absent on PAGED list/search/timeline tools.
// After a successful X MCP call:
//   - Prices returned posts ($0.005), users ($0.010), and includes.tweets ($0.005) once per UTC day.
//   - Appends spend/cap context via additionalContext when capped, >= 75% of budget, or over budget.
// Reads pluginConfigs["x-mcp-budget"].options from ~/.claude/settings.json (+ settings.local.json).

import { mkdirSync, readdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

export const DEFAULT_DAILY_USD = 1;
export const DEFAULT_MAX_RESULTS = 10;
export const MIN_MAX_RESULTS = 10;
export const POST_USD = 0.005;
export const USER_USD = 0.01;
export const WARN_SHARE = 0.75;

export const PAGED = new Set([
  "get_lists_followers",
  "get_lists_members",
  "get_lists_posts",
  "get_posts_liking_users",
  "get_posts_quoted_posts",
  "get_posts_reposted_by",
  "get_spaces_posts",
  "get_users_blocking",
  "get_users_bookmarks",
  "get_users_bookmarks_by_folder_id",
  "get_users_liked_posts",
  "get_users_me_followers",
  "get_users_me_following",
  "get_users_mentions",
  "get_users_posts",
  "get_users_timeline",
  "search_posts_all",
  "search_users",
]);

function formatUsd(n) {
  return `$${n.toFixed(2)}`;
}

/** UTC day YYYY-MM-DD for a millisecond timestamp. */
export function dayOf(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

/** Time remaining until next 00:00 UTC, as `5h 30m`. */
export function untilReset(ms) {
  const t = new Date(ms);
  const next = Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate() + 1);
  const minutes = Math.max(1, Math.ceil((next - ms) / 60_000));
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

/** Extract the bare X MCP tool name when `toolName` targets server `x`, else null. */
export function extractXToolName(toolName, tools) {
  if (typeof toolName !== "string" || !toolName) return null;
  const list = typeof tools === "function" ? tools() : tools;
  const info = (list || []).find(t => t && t.name === toolName);
  if (info && info.mcpServerName) {
    return info.mcpServerName === "x" && info.mcpToolName ? String(info.mcpToolName) : null;
  }
  if (toolName.startsWith("mcp__x__")) return toolName.slice("mcp__x__".length) || null;
  if (toolName.startsWith("mcp__x_")) return toolName.slice("mcp__x_".length) || null;
  return null;
}

function priceOf(item) {
  if (typeof item !== "object" || item === null) return null;
  if (typeof item.id !== "string" || item.id === "") return null;
  if (typeof item.username === "string" && typeof item.text !== "string") {
    return { key: `user:${item.id}`, usd: USER_USD };
  }
  if (typeof item.text === "string") return { key: `post:${item.id}`, usd: POST_USD };
  return { key: `item:${item.id}`, usd: POST_USD };
}

/** Billed resources in an X MCP JSON response (`data` + `includes.tweets`), or null if not JSON object. */
export function pricedIn(text) {
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof body !== "object" || body === null || Array.isArray(body)) return null;
  const data = Array.isArray(body.data) ? body.data : body.data === undefined ? [] : [body.data];
  const tweets = body.includes && Array.isArray(body.includes.tweets) ? body.includes.tweets : [];
  const out = [];
  for (const item of data) {
    const p = priceOf(item);
    if (p) out.push(p);
  }
  for (const item of tweets) {
    const p = priceOf(item);
    if (p) out.push({ key: p.key, usd: POST_USD });
  }
  return out;
}

/** Text content from an omp tool_result event. */
export function resultTextOf(event) {
  if (!event) return null;
  if (typeof event.content === "string") return event.content;
  if (Array.isArray(event.content)) {
    const parts = event.content
      .map(b => (b && typeof b === "object" && b.type === "text" && typeof b.text === "string" ? b.text : null))
      .filter(t => t !== null);
    return parts.length > 0 ? parts.join("") : null;
  }
  return null;
}

/** Ledger directory for a UTC day, shared with Claude Code's mods/x-mcp-budget. */
export function ledgerDirFor(day, env = process.env, home = os.homedir()) {
  const xdg = env.XDG_STATE_HOME;
  if (typeof xdg === "string" && xdg.startsWith("/")) return path.join(xdg, "x-mcp-budget", day);
  const resolvedHome = env.HOME || env.USERPROFILE || home;
  if (!resolvedHome) return null;
  return path.join(resolvedHome.replace(/[\\/]+$/, ""), ".local", "state", "x-mcp-budget", day);
}

function readLedger(file) {
  try {
    const parsed = JSON.parse(readFileSync(file, "utf8"));
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return {};
    const out = {};
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "number" && Number.isFinite(v) && v > 0) out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

/** Total spend across every session ledger file in `dir`, deduplicated per resource. */
export function spentIn(dir) {
  let entries;
  try {
    entries = readdirSync(dir, { withFileTypes: true });
  } catch {
    return 0;
  }
  const seen = new Map();
  for (const entry of entries) {
    if (!entry.isFile() || !entry.name.endsWith(".json")) continue;
    for (const [k, v] of Object.entries(readLedger(path.join(dir, entry.name)))) {
      seen.set(k, Math.max(seen.get(k) || 0, v));
    }
  }
  let micro = 0;
  for (const v of seen.values()) micro += Math.round(v * 1e6);
  return micro / 1e6;
}

function recordSpend(dir, sessionId, priced) {
  mkdirSync(dir, { recursive: true });
  const safeSid = String(sessionId || "session").replace(/[^A-Za-z0-9_-]/g, "_") || "session";
  const file = path.join(dir, `${safeSid}.json`);
  const mine = readLedger(file);
  let changed = false;
  for (const { key, usd } of priced) {
    if (key in mine) continue;
    mine[key] = usd;
    changed = true;
  }
  if (changed) {
    const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
    writeFileSync(tmp, JSON.stringify(mine));
    renameSync(tmp, file);
  }
  return spentIn(dir);
}

export function denyText(spent, budget, day, now) {
  const why = budget === 0
    ? "the X MCP daily budget is $0, so this X MCP call was not sent"
    : `today's X MCP reads come to about ${formatUsd(spent)}, the ${formatUsd(budget)} daily budget (UTC day ${day}), so this X MCP call was not sent`;
  return (
    `x-mcp-budget: ${why}. The budget resets at 00:00 UTC, in ${untilReset(now)}. ` +
    `Without the X MCP, one post's text and author are free from reading ` +
    `https://publish.x.com/oembed?url=<the post's x.com URL>. Raising the budget is the operator's call: ` +
    `pluginConfigs["x-mcp-budget"].options.dailyUsd in ~/.claude/settings.json.`
  );
}

/** Read pluginConfigs["x-mcp-budget"].options from Claude Code's user settings files. */
export function loadXMcpBudgetOptions({ env = process.env, home = os.homedir() } = {}) {
  const cfgDir = env.CLAUDE_CONFIG_DIR || path.join(home, ".claude");
  const merged = {};
  for (const name of ["settings.json", "settings.local.json"]) {
    try {
      const parsed = JSON.parse(readFileSync(path.join(cfgDir, name), "utf8"));
      const opts = parsed && parsed.pluginConfigs && parsed.pluginConfigs["x-mcp-budget"] && parsed.pluginConfigs["x-mcp-budget"].options;
      if (opts && typeof opts === "object") Object.assign(merged, opts);
    } catch {
      /* absent or unreadable */
    }
  }
  return merged;
}

/** Build stateful x-mcp-budget handlers; exported for unit tests and bound by default export. */
export function createXMcpBudget(options = {}, { env = process.env, home = os.homedir(), clock = () => Date.now() } = {}) {
  const rawBudget = Number(options.dailyUsd);
  const budget = options.dailyUsd !== undefined && options.dailyUsd !== "" && Number.isFinite(rawBudget) && rawBudget >= 0
    ? rawBudget
    : DEFAULT_DAILY_USD;
  const rawCap = Math.floor(Number(options.maxResults));
  const cap = options.maxResults !== undefined && options.maxResults !== "" && Number.isFinite(rawCap)
    ? Math.max(MIN_MAX_RESULTS, rawCap)
    : DEFAULT_MAX_RESULTS;

  const pendingPaged = new Map();

  function sessionIdOf(ctx) {
    try {
      const id = ctx && ctx.sessionManager && ctx.sessionManager.getSessionId && ctx.sessionManager.getSessionId();
      if (id) return id;
    } catch {
      /* ignore */
    }
    return env.HOV_SESSION_ID || `omp-${process.pid}`;
  }

  function onToolCall(event, _ctx, { tools = [] } = {}) {
    try {
      const xTool = extractXToolName(event && event.toolName, tools);
      if (!xTool) return undefined;

      const now = clock();
      const day = dayOf(now);
      const dir = ledgerDirFor(day, env, home);
      const before = dir === null ? 0 : spentIn(dir);
      if (before >= budget) return { block: true, reason: denyText(before, budget, day, now) };

      const input = event.input && typeof event.input === "object" ? event.input : {};
      const asked = input.max_results;
      let nextInput;
      let paged = "";
      if (asked !== undefined && asked !== null) {
        const n = Number(asked);
        if (Number.isFinite(n) && n > cap) {
          nextInput = { ...input, max_results: cap };
          paged = `max_results ${n} was lowered to ${cap}`;
        }
      } else if (PAGED.has(xTool)) {
        nextInput = { ...input, max_results: cap };
        paged = `max_results was set to ${cap} (none was given, and X's default page can be 100)`;
      }
      if (paged && event.toolCallId) {
        if (pendingPaged.size >= 200) {
          const oldest = pendingPaged.keys().next().value;
          if (oldest !== undefined) pendingPaged.delete(oldest);
        }
        pendingPaged.set(event.toolCallId, paged);
      }
      return nextInput ? { input: nextInput } : undefined;
    } catch {
      return undefined; // fail open, matching Claude Code mod
    }
  }

  function onToolResult(event, ctx, { tools = [] } = {}) {
    const paged = event && event.toolCallId ? pendingPaged.get(event.toolCallId) || "" : "";
    if (event && event.toolCallId) pendingPaged.delete(event.toolCallId);

    try {
      const xTool = extractXToolName(event && event.toolName, tools);
      if (!xTool || (event && event.isError)) return undefined;

      const now = clock();
      const day = dayOf(now);
      const dir = ledgerDirFor(day, env, home);
      const before = dir === null ? 0 : spentIn(dir);
      const text = resultTextOf(event);
      const priced = text === null ? null : pricedIn(text);

      let after = before;
      let unrecorded = false;
      if (priced !== null && priced.length > 0 && dir !== null) {
        try {
          after = recordSpend(dir, sessionIdOf(ctx), priced);
        } catch {
          unrecorded = true;
        }
      }

      const lines = [];
      if (paged) {
        lines.push(
          `x-mcp-budget: ${paged}. X bills $${POST_USD} for every post and $${USER_USD.toFixed(3)} for every user a page returns; ` +
            `page on with the next_token in meta only when the next page is worth it.`,
        );
      }
      if (priced === null && text !== null && text.trim() !== "") {
        lines.push("x-mcp-budget: this result is not the JSON the X API returns, so what it cost was not counted.");
      }
      if (unrecorded || (dir === null && priced !== null && priced.length > 0)) {
        lines.push("x-mcp-budget: the spend ledger could not be written, so what this call cost was not counted.");
      }
      if (after >= budget) {
        lines.push(
          `x-mcp-budget: today's X MCP reads now come to about ${formatUsd(after)}, past the ${formatUsd(budget)} daily budget; ` +
            `further X MCP calls are refused until 00:00 UTC (in ${untilReset(now)}).`,
        );
      } else if (paged || after >= budget * WARN_SHARE) {
        lines.push(`x-mcp-budget: today's X MCP reads come to about ${formatUsd(after)} of the ${formatUsd(budget)} daily budget (UTC day).`);
      }
      return lines.length > 0 ? { additionalContext: lines.join("\n") } : undefined;
    } catch {
      return undefined; // fail open
    }
  }

  return { onToolCall, onToolResult, clearPending: () => pendingPaged.clear() };
}

export default function xMcpBudgetMod(pi) {
  const mod = createXMcpBudget(loadXMcpBudgetOptions());
  const tools = () => (typeof pi.getAllTools === "function" ? pi.getAllTools() : []);
  pi.on("agent_start", () => mod.clearPending());
  pi.on("tool_call", (event, ctx) => mod.onToolCall(event, ctx, { tools }));
  pi.on("tool_result", (event, ctx) => mod.onToolResult(event, ctx, { tools }));
}
