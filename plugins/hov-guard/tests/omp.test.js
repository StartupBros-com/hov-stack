// hooks/omp.js with a stand-in for run.sh, which writes down what it is handed.
import assert from "node:assert/strict";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, beforeEach, test } from "node:test";

const tmp = mkdtempSync(join(tmpdir(), "hov-guard-omp-"));
after(() => rmSync(tmp, { recursive: true }));
cpSync(new URL("../hooks/omp.js", import.meta.url), join(tmp, "omp.js"));
writeFileSync(join(tmp, "package.json"), '{"type": "module"}');
const script = join(tmp, "run.sh");
const log = join(tmp, "log");
const answers = (text, code = 0) =>
  writeFileSync(script, `printf '%s %s ' "$1" "$HOV_GUARD_AGENT" >>'${log}'\ncat >>'${log}'\necho >>'${log}'\ncat <<'END'\n${text}\nEND\nexit ${code}\n`);
const asked = () =>
  (existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : []).map(line => {
    const [mode, agent, ...event] = line.split(" ");
    return { mode, agent, ...JSON.parse(event.join(" ")) };
  });

process.env.XDG_DATA_HOME = join(tmp, "share");
delete process.env.HOV_GUARD_RM;
const before = process.env.PATH;
const on = {};
(await import(join(tmp, "omp.js"))).default({ on: (name, run) => (on[name] = run) });
const notices = [];
const ctx = { cwd: "/work", sessionManager: { getSessionId: () => "s-1" }, agent: { kind: "sub", id: "a-2" }, ui: { notify: text => notices.push(text) } };
const bash = { toolName: "bash", input: { command: "ls", timeout: 5 } };

beforeEach(() => {
  rmSync(log, { force: true });
  notices.length = 0;
  answers("");
});

test("its shells find the stand-ins first", () => {
  const [first, ...rest] = process.env.PATH.split(":");
  assert.match(first, /share\/hov-guard\/sessions\/shared-(linux|darwin)-(amd64|arm64)\/bin$/);
  assert.equal(rest.join(":"), before);
  assert.equal(process.env.PI_DISABLE_RM_BUILTIN, "1");
});

test("a command is handed over as Claude Code would, and runs when nothing is said", async () => {
  assert.equal(await on.tool_call(bash, ctx), undefined);
  const [event] = asked();
  assert.deepEqual(
    [event.mode, event.agent, event.harness, event.hook_event_name, event.tool_name, event.tool_input.command, event.session_id, event.agent_id, event.cwd],
    ["--hook", "omp", "omp", "PreToolUse", "Bash", "ls", "s-1", "a-2", "/work"],
  );
});

test("a refusal stops it, with the reason", async () => {
  answers('{"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "no"}}');
  assert.deepEqual(await on.tool_call(bash, ctx), { block: true, reason: "no" });
});

test("a check that breaks stops it too", async () => {
  answers("", 1);
  assert.equal((await on.tool_call(bash, ctx)).block, true);
  answers("not JSON");
  assert.equal((await on.tool_call(bash, ctx)).block, true);
  rmSync(script);
  assert.equal((await on.tool_call(bash, ctx)).block, true);
});

test("a changed command keeps its other settings", async () => {
  answers('{"hookSpecificOutput": {"permissionDecision": "allow", "updatedInput": {"command": "new"}}}');
  assert.deepEqual(await on.tool_call(bash, ctx), { input: { command: "new", timeout: 5 } });
});

test("a cell of code is read as the command that would run it", async () => {
  await on.tool_call({ toolName: "eval", input: { language: "py", code: "print('a')" } }, ctx);
  await on.tool_call({ toolName: "eval", input: { language: "js", code: "1" } }, ctx);
  assert.deepEqual(asked().map(event => event.tool_input.command), ["python3 -c 'print('\\''a'\\'')'", "node -e '1'"]);
});

test("so is a file that a cell loads, and bun", async () => {
  writeFileSync(join(tmp, "a b.py"), "print(1)");
  const here = { ...ctx, cwd: tmp };
  await on.tool_call({ toolName: "eval", input: { language: "py", code: '%load "a b.py"\n' } }, here);
  await on.tool_call({ toolName: "eval", input: { language: "py", code: "%load gone.py" } }, here);
  await on.tool_call({ toolName: "eval", input: { language: "js", code: "%bun add left-pad" } }, here);
  assert.deepEqual(asked().map(event => event.tool_input.command), ["python3 -c 'print(1)'", "python3 -c '%load gone.py'", "bun add left-pad"]);
});

test("no other tool is asked about", async () => {
  await on.tool_call({ toolName: "read", input: { path: "a" } }, ctx);
  await on.tool_result({ toolName: "read", input: { path: "a" }, content: [] }, ctx);
  await on.tool_result({ toolName: "write", input: { path: "a" }, content: [], isError: true }, ctx);
  assert.deepEqual(asked(), []);
});

test("what a command took is told with its result", async () => {
  answers('{"hookSpecificOutput": {"additionalContext": "gone"}}');
  assert.deepEqual(await on.tool_result({ ...bash, content: [{ type: "text", text: "out" }] }, ctx), { additionalContext: "gone" });
  const [event] = asked();
  assert.deepEqual([event.mode, event.hook_event_name, event.tool_response], ["--after", "PostToolUse", "out"]);
});

test("the files that its own tools write are named", async () => {
  await on.tool_result({ toolName: "write", input: { path: "a.txt" }, content: [] }, ctx);
  await on.tool_result({ toolName: "edit", input: { input: "[b.txt#1A2B]\nreplace 1\n[/else/c.txt]\n" }, content: [] }, ctx);
  assert.deepEqual(asked().map(event => event.tool_input.file_path), ["/work/a.txt", "/work/b.txt", "/else/c.txt"]);
});

test("a session that starts without the check is told so", async () => {
  answers('{"systemMessage": "not checking"}');
  on.session_start({}, ctx);
  for (let i = 0; i < 100 && !notices.length; i++) await new Promise(done => setTimeout(done, 20));
  assert.deepEqual(notices, ["not checking"]);
});
