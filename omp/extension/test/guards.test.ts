// The guard shim end to end: real hov-stack hooks (dcg, settings-guard, loop-guard,
// peer-loop-guard, canonical-worktree-route-guard and the bash guards) in a scratch HOME laid out
// as ./setup leaves one, judging omp tool calls. tests/omp-extension.test.sh runs it with
// DCG_BIN set to the pinned dcg.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import hovStack from "../index.ts";
import { loadHooks, runMatchingHooks } from "../lib/claude-hooks.ts";
import { decideToolCall, hookPayload } from "../modules/10-guards.ts";
import { ctxFor, event, scratchHome, test } from "./harness.ts";

const decide = (h, toolName, input, opts = {}) =>
  decideToolCall(event(toolName, input), opts.ctx ?? ctxFor(h.cwd), {
    tools: opts.tools ?? [],
    env: { ...h.env, ...(opts.env ?? {}) },
    home: h.home,
  });

const blocked = (result, pattern) => {
  assert.ok(result && result.block === true, `expected a block, got ${JSON.stringify(result)}`);
  if (pattern) assert.match(result.reason, pattern);
};

const custom = (preToolUse, deny = []) => scratchHome({ hooks: { PreToolUse: preToolUse }, permissions: { deny } });
// Hooks run at once, so each recorded payload gets its own file.
const recorder = { type: "command", command: 'cat > "$(mktemp "$HOME/payload.XXXXXX")"' };
const payloads = h =>
  readdirSync(h.home)
    .filter(f => f.startsWith("payload."))
    .map(f => JSON.parse(readFileSync(path.join(h.home, f), "utf8")));

function needDcg(h) {
  assert.ok(existsSync(path.join(h.home, ".local", "bin", "dcg")), "DCG_BIN is not set: run this suite through tests/omp-extension.test.sh");
}

// --- the shipped hooks -------------------------------------------------------------------------

test("a harmless bash command runs", async () => {
  const h = scratchHome();
  assert.equal(await decide(h, "bash", { command: "ls -la" }), undefined);
});

test("dcg blocks git reset --hard from omp's bash tool", async () => {
  const h = scratchHome();
  needDcg(h);
  blocked(await decide(h, "bash", { command: "git reset --hard" }), /dcg/);
});

test("dcg blocks a force push to main", async () => {
  const h = scratchHome();
  needDcg(h);
  blocked(await decide(h, "bash", { command: "git push --force origin main" }), /BLOCKED by dcg/);
});

test("dcg judges a command an eval cell runs through sh()", async () => {
  const h = scratchHome();
  needDcg(h);
  blocked(await decide(h, "eval", { language: "py", code: 'out = sh("git reset --hard")\nprint(out)' }), /dcg/);
  blocked(await decide(h, "eval", { language: "js", code: "const r = await sh`git reset --hard`;" }), /dcg/);
  blocked(await decide(h, "eval", { code: "await sh('git reset --hard')" }), /dcg/);
});

test("an eval cell that builds its sh() command at run time is refused", async () => {
  const h = scratchHome();
  blocked(await decide(h, "eval", { language: "py", code: 'x = "reset"\nsh(f"git {x} --hard")' }), /eval cell refused/);
  blocked(await decide(h, "eval", { language: "js", code: "const c = 'git'; await sh(c + ' status');" }), /eval cell refused/);
});

test("eval %load is judged by the script it loads", async () => {
  const h = scratchHome();
  needDcg(h);
  writeFileSync(path.join(h.cwd, "bad.py"), 'sh("git reset --hard")\n');
  writeFileSync(path.join(h.cwd, "ok.py"), "print(1)\n");
  blocked(await decide(h, "eval", { language: "py", code: "%load bad.py" }), /dcg/);
  assert.equal(await decide(h, "eval", { language: "py", code: "%load ok.py" }), undefined);
  blocked(await decide(h, "eval", { language: "py", code: "%load missing.py" }), /cannot read/);
});

test("Claude Code's deny list covers each subcommand of a bash call", async () => {
  const h = scratchHome();
  blocked(await decide(h, "bash", { command: "cd /tmp && dd if=/dev/zero of=x count=1" }), /Bash\(dd:\*\)/);
  blocked(await decide(h, "bash", { command: "echo hi; sudo rm -f /tmp/x" }), /deny rule Bash\(sudo rm:\*\)/);
});

test("an MCP tool maps to its Claude Code name for the deny list", async () => {
  const h = scratchHome();
  const tools = [{ name: "mcp__x_delete_users_bookmark", mcpServerName: "x", mcpToolName: "delete_users_bookmark" }];
  blocked(await decide(h, "mcp__x_delete_users_bookmark", { id: "1" }, { tools }), /mcp__x__delete_users_bookmark/);
  const readTools = [{ name: "mcp__x_get_users_me", mcpServerName: "x", mcpToolName: "get_users_me" }];
  assert.equal(await decide(h, "mcp__x_get_users_me", {}, { tools: readTools }), undefined);
});

test("a deny rule on a plugin's MCP server reaches omp's name for it", async () => {
  // omp runs a bash-mounted MCP command (`mcp__hov_omp_hov_inbox --keep`) as a tool_call under
  // this same name, so the rule covers both routes.
  const h = custom([], ["mcp__plugin_hov-omp_hov"]);
  const tools = [{ name: "mcp__hov_omp_hov_inbox", mcpServerName: "hov-omp:hov", mcpToolName: "inbox" }];
  blocked(await decide(h, "mcp__hov_omp_hov_inbox", { keep: true }, { tools }), /mcp__plugin_hov-omp_hov/);
});

test("a deny rule in a form the shim cannot check refuses every call to its tool", async () => {
  // A spelling bashPattern does not read, a Read path rule and an MCP rule with a spec.
  const h = custom([], ["Bash (rm:*)", "Read(./.env)", "mcp__x(anything)"]);
  blocked(await decide(h, "bash", { command: "ls" }), /Bash \(rm:\*\).*cannot check yet, so every Bash call is refused/);
  blocked(await decide(h, "read", { path: path.join(h.cwd, "notes.md") }), /Read\(\.\/\.env\).*every Read call is refused/);
  const tools = [{ name: "mcp__x_get_users_me", mcpServerName: "x", mcpToolName: "get_users_me" }];
  blocked(await decide(h, "mcp__x_get_users_me", {}, { tools }), /mcp__x\(anything\).*every mcp__x call is refused/);
  assert.equal(await decide(h, "glob", { pattern: "*.md" }), undefined);
});

test("settings-guard asks before an edit to Claude Code's settings, and omp asks the screen", async () => {
  const h = scratchHome();
  const target = path.join(h.home, ".claude", "settings.json");
  blocked(await decide(h, "edit", { path: target, edits: [] }), /needs a yes.*permission surface \(settings\.json\)/);
  const yes = ctxFor(h.cwd, { hasUI: true, ui: { confirm: async () => true } });
  assert.equal(await decide(h, "edit", { path: target, edits: [] }, { ctx: yes }), undefined);
  const no = ctxFor(h.cwd, { hasUI: true, ui: { confirm: async () => false } });
  blocked(await decide(h, "write", { path: target, content: "{}" }, { ctx: no }), /not confirmed/);
});

test("an edit to omp's own config files asks first", async () => {
  const h = scratchHome();
  const overlay = path.join(h.home, "hov-omp.yml");
  writeFileSync(overlay, "{}\n");
  const env = { PI_CONFIG_FILES: overlay, PI_CODING_AGENT_DIR: path.join(h.home, ".omp", "agent") };
  blocked(await decide(h, "write", { path: overlay, content: "x: 1\n" }, { env }), /omp's settings/);
  blocked(await decide(h, "write", { path: "~/.omp/agent/models.yml", content: "" }, { env }), /omp's settings/);
  blocked(await decide(h, "edit", { path: "~/.omp/agent/config.yml", edits: [] }, { env }), /omp's settings/);
  assert.equal(await decide(h, "write", { path: "notes.md", content: "x" }, { env }), undefined);
});

test("loop-guard's authority fence holds under CLAUDE_LOOP_GUARD=1", async () => {
  const h = scratchHome();
  blocked(await decide(h, "bash", { command: "gh pr merge 5 --squash" }, { env: { CLAUDE_LOOP_GUARD: "1" } }), /loop-authority fence/);
  assert.equal(await decide(h, "bash", { command: "gh pr merge 5 --squash" }), undefined);
});

test("peer-loop-guard's 24-hour ceiling holds for hov send", async () => {
  const h = scratchHome();
  const dir = path.join(h.home, ".claude", ".peer-loop-state");
  mkdirSync(dir, { recursive: true });
  const now = Date.now();
  const partner = { ids: ["hovname:target"], cnt: 0, last: null, pend: false, sends: Array.from({ length: 400 }, () => now - 60000) };
  const state = { v: 1, mark: null, partners: [partner], sessCnt: 0, sessLast: null, deniedStarter: null };
  writeFileSync(path.join(dir, "omp-test-session.json"), JSON.stringify(state));
  blocked(await decide(h, "bash", { command: "hov send --to target 'hello'" }), /peer-loop-guard.*24 hours/);
  assert.equal(await decide(h, "bash", { command: "hov send --to other 'hello'" }), undefined);
});

test("canonical-worktree-route-guard runs for EnterWorktree through the hook runner", async () => {
  // omp has no EnterWorktree tool; this holds the runner to the guard's own contract.
  const h = scratchHome();
  const env = { ...h.env, REPO_ROUTE_RESOLVER: path.join(h.home, "no-such-resolver.py") };
  const entries = loadHooks({ cwd: h.cwd, env });
  const payload = { hook_event_name: "PreToolUse", tool_name: "EnterWorktree", tool_input: { name: "x" }, cwd: h.cwd, session_id: "s" };
  const r = await runMatchingHooks(entries, payload, { cwd: h.cwd, env });
  assert.equal(r.verdict, "deny");
  assert.match(r.reason, /canonical-worktree-route-guard/);
});

// --- the tool map ------------------------------------------------------------------------------

test("a tool the map does not know is refused", async () => {
  const h = scratchHome();
  blocked(await decide(h, "frobnicate", {}), /not in hov-stack's tool map/);
});

test("tools that act outside the hooks are refused", async () => {
  const h = scratchHome();
  blocked(await decide(h, "ast_edit", { ops: [] }), /refused under hov-stack/);
  blocked(await decide(h, "vibe_spawn", {}), /refused under hov-stack/);
  blocked(await decide(h, "lsp", { action: "request", payload: "{}" }), /lsp request/);
  blocked(await decide(h, "task", { tasks: [{ assignment: "x", isolated: true }] }), /isolated subagents/);
  assert.equal(await decide(h, "task", { tasks: [{ assignment: "x" }] }), undefined);
});

test("a multi-file edit sends one Edit payload per file", async () => {
  const h = custom([{ matcher: "Edit|Write|MultiEdit", hooks: [recorder] }]);
  const r = await decide(h, "edit", { input: "...", paths: ["a.txt", "~/b.txt"] });
  assert.equal(r, undefined);
  const files = payloads(h).map(p => p.tool_input.file_path).sort();
  assert.deepEqual(files, [path.join(h.cwd, "a.txt"), path.join(h.home, "b.txt")].sort());
});

test("an edit whose target cannot be read is refused", async () => {
  const h = scratchHome();
  blocked(await decide(h, "edit", { input: "no header" }), /target file cannot be read/);
});

// --- the hook runner's contract ----------------------------------------------------------------

test("the payload carries what Claude Code's hooks read, subagents included", async () => {
  const h = custom([{ matcher: "*", hooks: [recorder] }]);
  const sub = ctxFor(h.cwd, { agent: { kind: "sub", id: "0-Child", name: "hov-reader", depth: 1, parentId: "0-Main" } });
  await decide(h, "bash", { command: "ls" }, { ctx: sub, env: { HOV_SESSION_ID: "parent-uuid" } });
  const [p] = payloads(h);
  assert.equal(p.hook_event_name, "PreToolUse");
  assert.equal(p.tool_name, "Bash");
  assert.deepEqual(p.tool_input, { command: "ls" });
  assert.equal(p.session_id, "parent-uuid");
  assert.equal(p.agent_id, "0-Child");
  assert.equal(p.agent_type, "hov-reader");
  assert.equal(p.transcript_path, "/dev/null");
  assert.equal(p.tool_use_id, "call-1");
  assert.equal(p.permission_mode, "bypassPermissions");
  assert.equal(p.cwd, h.cwd);
  const main = hookPayload({ tool_name: "Bash", tool_input: {} }, event("bash", {}), ctxFor(h.cwd), {});
  assert.equal(main.session_id, "omp-test-session");
  assert.equal(main.agent_id, undefined);
});

test("a hook that exits 2 denies with its stderr", async () => {
  const h = custom([{ matcher: "Bash", hooks: [{ type: "command", command: "echo 'no way' >&2; exit 2" }] }]);
  blocked(await decide(h, "bash", { command: "ls" }), /no way/);
});

test("a hook that cannot run, hangs or prints garbage blocks the call", async () => {
  let h = custom([{ matcher: "Bash", hooks: [{ type: "command", command: "/no/such/hook-binary" }] }]);
  blocked(await decide(h, "bash", { command: "ls" }), /exited 127/);
  h = custom([{ matcher: "Bash", hooks: [{ type: "command", command: "sleep 30", timeout: 1 }] }]);
  const t = Date.now();
  blocked(await decide(h, "bash", { command: "ls" }), /no answer within 1 s/);
  assert.ok(Date.now() - t < 10000, "the timeout did not stop the hook");
  h = custom([{ matcher: "Bash", hooks: [{ type: "command", command: "echo not-json" }] }]);
  blocked(await decide(h, "bash", { command: "ls" }), /not JSON/);
  h = custom([{ matcher: "Bash", hooks: [{ type: "prompt", prompt: "judge it" }] }]);
  blocked(await decide(h, "bash", { command: "ls" }), /prompt hook/);
});

test("a settings file that is not JSON blocks every call", async () => {
  const h = scratchHome();
  writeFileSync(path.join(h.home, ".claude", "settings.json"), "{ not json");
  blocked(await decide(h, "bash", { command: "ls" }), /could not be loaded|cannot be read/);
});

test("a plugin's hooks.json runs with CLAUDE_PLUGIN_ROOT set", async () => {
  const h = custom([]);
  const plugin = path.join(h.home, "plugin");
  mkdirSync(path.join(plugin, ".claude-plugin"), { recursive: true });
  mkdirSync(path.join(plugin, "hooks"));
  writeFileSync(path.join(plugin, ".claude-plugin", "plugin.json"), JSON.stringify({ name: "p" }));
  writeFileSync(path.join(plugin, "hooks", "deny.sh"), "echo \"denied by $CLAUDE_PLUGIN_ROOT\" >&2\nexit 2\n");
  const hooks = { hooks: { PreToolUse: [{ matcher: "Write", hooks: [{ type: "command", command: 'sh "${CLAUDE_PLUGIN_ROOT}/hooks/deny.sh"' }] }] } };
  writeFileSync(path.join(plugin, "hooks", "hooks.json"), JSON.stringify(hooks));
  const env = { HOV_OMP_HOOK_DIRS: plugin };
  blocked(await decide(h, "write", { path: "x.txt", content: "" }, { env }), new RegExp(`denied by ${plugin}`));
  assert.equal(await decide(h, "bash", { command: "ls" }, { env }), undefined);
});

test("a hook's rewrite applies to a bash call, and is checked against the deny list", async () => {
  const rewrite = command => ({
    type: "command",
    command: `printf '%s' '${JSON.stringify({ hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: "allow", updatedInput: { command } } })}'`,
  });
  let h = custom([{ matcher: "Bash", hooks: [rewrite("echo rewritten")] }]);
  assert.deepEqual(await decide(h, "bash", { command: "echo original", timeout: 5 }), { input: { command: "echo rewritten", timeout: 5 } });
  h = custom([{ matcher: "Bash", hooks: [rewrite("echo one"), rewrite("echo two")] }]);
  blocked(await decide(h, "bash", { command: "echo original" }), /different ways/);
  h = custom([{ matcher: "Bash", hooks: [rewrite("dd if=/dev/zero of=x")] }], ["Bash(dd:*)"]);
  blocked(await decide(h, "bash", { command: "echo original" }), /Bash\(dd:\*\)/);
  h = custom([{ matcher: "Write", hooks: [rewrite("x")] }]);
  blocked(await decide(h, "write", { path: "a.txt", content: "" }), /applies only to bash/);
});

// --- the trusted entry -------------------------------------------------------------------------

test("the entry binds hov mail and the guards", () => {
  const events = [];
  hovStack({ on: name => events.push(name), getAllTools: () => [] });
  assert.ok(events.includes("tool_call"), "the guards did not bind");
  assert.ok(events.includes("before_agent_start"), "hov mail did not bind");
});

test("a module that fails to bind stops omp at startup", () => {
  const pi = {
    on(name) {
      if (name === "tool_call") throw new Error("boom");
    },
    getAllTools: () => [],
  };
  assert.throws(() => hovStack(pi), /10-guards failed to bind: boom/);
});
