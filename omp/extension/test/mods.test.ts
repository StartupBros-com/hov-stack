// Tests for U7 mods: 30-mods-loop-breaker.ts and 31-mods-x-mcp-budget.ts.
// Runs under both node --test and bun test via harness.ts.

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, realpathSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "./harness.ts";
import { createLoopBreaker, loadLoopBreakerOptions } from "../modules/30-mods-loop-breaker.ts";
import {
  createXMcpBudget,
  dayOf,
  extractXToolName,
  ledgerDirFor,
  loadXMcpBudgetOptions,
  spentIn,
} from "../modules/31-mods-x-mcp-budget.ts";

function makeTempDir(prefix) {
  return realpathSync(mkdtempSync(path.join(process.env.OMP_TEST_TMP || os.tmpdir(), prefix)));
}

test("30-mods-loop-breaker hints on 2nd identical failure, blocks 4th attempt, ignores retry-later, and resets on success or agent_start", () => {
  const breaker = createLoopBreaker({ threshold: 3 });
  const notifications = [];
  const mainCtx = {
    agent: { kind: "main", id: "main" },
    ui: { notify: (msg, level) => notifications.push({ msg, level }) },
  };
  const call = (id, command = "false") => ({ toolName: "bash", toolCallId: id, input: { command } });
  const failRes = (id, text = "exit 1", command = "false") => ({
    toolName: "bash",
    toolCallId: id,
    input: { command },
    isError: true,
    content: [{ type: "text", text }],
  });

  // 1st identical failure: allowed and silent.
  assert.equal(breaker.onToolCall(call("c1"), mainCtx), undefined);
  assert.equal(breaker.onToolResult(failRes("c1"), mainCtx), undefined);

  // 2nd identical failure: allowed, result carries hint additionalContext.
  assert.equal(breaker.onToolCall(call("c2"), mainCtx), undefined);
  const hint = breaker.onToolResult(failRes("c2"), mainCtx);
  assert.ok(hint && typeof hint.additionalContext === "string");
  assert.match(hint.additionalContext, /loop-breaker: this exact bash call has now failed 2 times/);

  // Transient retry-later failure does not advance the count.
  assert.equal(breaker.onToolCall(call("c2b"), mainCtx), undefined);
  assert.equal(breaker.onToolResult(failRes("c2b", "HTTP 429 Too Many Requests"), mainCtx), undefined);

  // 3rd identical failure reaches threshold.
  assert.equal(breaker.onToolCall(call("c3"), mainCtx), undefined);
  assert.equal(breaker.onToolResult(failRes("c3"), mainCtx), undefined);

  // 4th attempt is blocked in tool_call (whitespace trimming still matches identical args).
  const blocked = breaker.onToolCall(call("c4", "  false  "), mainCtx);
  assert.ok(blocked && blocked.block === true);
  assert.match(blocked.reason, /loop-breaker refused this bash call: it has failed 3 times/);
  assert.equal(notifications.length, 1);

  // Subagent with a different agent id is tracked independently.
  const subCtx = { agent: { kind: "sub", id: "sub-1" } };
  assert.equal(breaker.onToolCall(call("s1"), subCtx), undefined);

  // Reset on agent_start clears the refusal.
  breaker.reset();
  assert.equal(breaker.onToolCall(call("c5"), mainCtx), undefined);

  // A success clears a key's failure streak.
  assert.equal(breaker.onToolResult(failRes("c5"), mainCtx), undefined);
  assert.equal(breaker.onToolCall(call("c6"), mainCtx), undefined);
  assert.equal(
    breaker.onToolResult({ toolName: "bash", toolCallId: "c6", input: { command: "false" }, isError: false, content: [] }, mainCtx),
    undefined,
  );
  assert.equal(breaker.onToolCall(call("c7"), mainCtx), undefined);
  assert.equal(breaker.onToolResult(failRes("c7"), mainCtx), undefined); // back to 1st fail, no hint
});

test("30-mods-loop-breaker reads pluginConfigs options from ~/.claude/settings.json and honors allow list", () => {
  const home = makeTempDir("omp-lb-cfg-");
  const claudeDir = path.join(home, ".claude");
  mkdirSync(claudeDir, { recursive: true });
  writeFileSync(
    path.join(claudeDir, "settings.json"),
    JSON.stringify({ pluginConfigs: { "loop-breaker": { options: { threshold: 2, allow: "Bash,Read" } } } }),
  );
  const opts = loadLoopBreakerOptions({ env: { CLAUDE_CONFIG_DIR: claudeDir }, home });
  const breaker = createLoopBreaker(opts);
  const ctx = { agent: { kind: "main", id: "main" } };

  // Claude Code allowlist names ("Bash,Read") match omp's lowercase tool names ("bash", "read").
  for (const toolName of ["read", "bash"]) {
    for (let i = 0; i < 4; i += 1) {
      assert.equal(breaker.onToolCall({ toolName, toolCallId: `${toolName}${i}`, input: { path: "x" } }, ctx), undefined);
      assert.equal(
        breaker.onToolResult({ toolName, toolCallId: `${toolName}${i}`, input: { path: "x" }, isError: true, content: "err" }, ctx),
        undefined,
      );
    }
  }

  // Non-allowed tool with threshold=2 hints on 1st failure and blocks 3rd call.
  const h1 = breaker.onToolResult({ toolName: "write", toolCallId: "w1", input: { path: "x", content: "y" }, isError: true, content: "err" }, ctx);
  assert.match(h1.additionalContext, /failed 1 times/);
  breaker.onToolResult({ toolName: "write", toolCallId: "w2", input: { path: "x", content: "y" }, isError: true, content: "err" }, ctx);
  const blocked = breaker.onToolCall({ toolName: "write", toolCallId: "w3", input: { path: "x", content: "y" } }, ctx);
  assert.equal(blocked.block, true);
});

test("31-mods-x-mcp-budget caps max_results, shares UTC-day ledger with Claude Code, and blocks once budget is reached", () => {
  const home = makeTempDir("omp-xmb-");
  const stateHome = path.join(home, "state");
  const claudeDir = path.join(home, ".claude");
  mkdirSync(claudeDir, { recursive: true });
  writeFileSync(
    path.join(claudeDir, "settings.json"),
    JSON.stringify({ pluginConfigs: { "x-mcp-budget": { options: { dailyUsd: 0.03, maxResults: 10 } } } }),
  );

  const now = Date.UTC(2026, 11, 11, 18, 0, 0);
  const day = dayOf(now);
  const env = { HOME: home, XDG_STATE_HOME: stateHome, CLAUDE_CONFIG_DIR: claudeDir };
  const dir = ledgerDirFor(day, env, home);

  // Pre-seed a Claude Code session ledger file with $0.015 already spent today (1 user + 1 post).
  mkdirSync(dir, { recursive: true });
  writeFileSync(
    path.join(dir, "claude-session-1.json"),
    JSON.stringify({ "user:u1": 0.01, "post:p1": 0.005 }),
  );

  const tools = [
    { name: "mcp__x_search_posts_all", mcpServerName: "x", mcpToolName: "search_posts_all" },
    { name: "mcp__x_get_post", mcpServerName: "x", mcpToolName: "get_post" },
    { name: "mcp__x_other_search", mcpServerName: "x_other", mcpToolName: "search" },
  ];
  assert.equal(extractXToolName("mcp__x_search_posts_all", tools), "search_posts_all");
  assert.equal(extractXToolName("mcp__x_other_search", tools), null);
  assert.equal(extractXToolName("bash", tools), null);

  const opts = loadXMcpBudgetOptions({ env, home });
  const mod = createXMcpBudget(opts, { env, home, clock: () => now });
  const ctx = { sessionManager: { getSessionId: () => "omp-session-1" } };

  // Non-X MCP tool is untouched.
  assert.equal(mod.onToolCall({ toolName: "mcp__x_other_search", toolCallId: "o1", input: { max_results: 100 } }, ctx, { tools }), undefined);

  // Paged X MCP tool with no max_results gets max_results = 10 injected.
  const capped = mod.onToolCall({ toolName: "mcp__x_search_posts_all", toolCallId: "x1", input: { query: "omp" } }, ctx, { tools });
  assert.deepEqual(capped, { input: { query: "omp", max_results: 10 } });

  // Response returns post:p1 (already billed by Claude session -> $0) + post:p2 ($0.005) + user:u2 ($0.01) => total $0.030 (crosses $0.03 budget).
  const body = JSON.stringify({
    data: [
      { id: "p1", text: "duplicate post already read by Claude Code" },
      { id: "p2", text: "new post" },
      { id: "u2", username: "will" },
    ],
  });
  const res = mod.onToolResult(
    { toolName: "mcp__x_search_posts_all", toolCallId: "x1", isError: false, content: [{ type: "text", text: body }] },
    ctx,
    { tools },
  );
  assert.equal(spentIn(dir), 0.03);
  assert.ok(res && typeof res.additionalContext === "string");
  assert.match(res.additionalContext, /max_results was set to 10/);
  assert.match(res.additionalContext, /past the \$0\.03 daily budget/);

  // Next X MCP call is blocked with reset time and oEmbed hint.
  const blocked = mod.onToolCall({ toolName: "mcp__x_get_post", toolCallId: "x2", input: { id: "p3" } }, ctx, { tools });
  assert.ok(blocked && blocked.block === true);
  assert.match(blocked.reason, /x-mcp-budget:/);
  assert.match(blocked.reason, /6h 0m/);
  assert.match(blocked.reason, /publish\.x\.com\/oembed/);
});
