// The tool map against omp 19.4.11: every tool that release can register has a decision, and each
// decision has the Claude Code shape the hooks read. The pin (omp/OMP_VERSION) is 19.5.1, which
// registers the same set: tools/builtin-names.ts is unchanged between the two tags (#1294). Rebuild
// the list below from the pinned release's source when that file changes.

import assert from "node:assert/strict";
import { chmodSync, mkdirSync, mkdtempSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { evalMagic, landedPath, mapToolCall, PASS_THROUGH, REFUSED, targetPath } from "../lib/tool-map.ts";
import { test } from "./harness.ts";

// packages/coding-agent/src at v19.4.11: tools/builtin-names.ts BUILTIN_TOOL_NAMES, the special
// tools (tools/special-tools.ts), and the tools registered outside that list (think, goal,
// yield, advise, vibe_*, generate_image, tts).
const OMP_19_4_11_TOOLS = [
  "read", "bash", "edit", "ast_grep", "ast_edit", "ask", "debug", "eval", "github", "gitlab", "glob", "grep",
  "find", "lsp", "checkpoint", "rewind", "context_notes", "new_context", "security_scan", "task", "wait", "todo",
  "web_search", "write", "memory_edit", "retain", "recall", "reflect", "learn", "manage_skill",
  "resolve", "reject", "propose", "report_issue",
  "think", "goal", "yield", "advise",
  "vibe_spawn", "vibe_send", "vibe_wait", "vibe_list", "vibe_kill", "generate_image", "tts",
];
const MAPPED = ["bash", "eval", "write", "edit", "read", "grep", "glob", "task", "lsp"];

test("every tool omp 19.4.11 registers has a decision", () => {
  for (const name of OMP_19_4_11_TOOLS) {
    const known = MAPPED.includes(name) || PASS_THROUGH.has(name) || REFUSED.has(name);
    assert.ok(known, `omp tool ${name} has no entry in tool-map.ts`);
  }
});

test("no tool is both passed through and refused", () => {
  for (const name of PASS_THROUGH.keys()) assert.ok(!REFUSED.has(name), name);
});

test("bash, write and read take Claude Code's shapes", () => {
  const cwd = "/work";
  assert.deepEqual(mapToolCall("bash", { command: "ls", timeout: 3 }, { cwd }), {
    calls: [{ tool_name: "Bash", tool_input: { command: "ls", timeout: 3 }, command: "ls" }],
  });
  const w = mapToolCall("write", { path: "a/b.txt", content: "x" }, { cwd });
  assert.equal(w.calls[0].tool_name, "Write");
  assert.deepEqual(w.calls[0].tool_input, { file_path: "/work/a/b.txt", content: "x" });
  assert.equal(mapToolCall("read", { path: "https://example.com/x" }, { cwd }).calls[0].tool_name, "WebFetch");
  assert.equal(mapToolCall("read", { path: "src/x.ts", offset: 2 }, { cwd }).calls[0].tool_input.file_path, "/work/src/x.ts");
  blocked(mapToolCall("bash", {}, { cwd }));
});

test("a hashline header, ~ and file:// all name the real file", () => {
  assert.equal(targetPath("[src/a.ts#1A2B]", "/work", "/home/u"), "/work/src/a.ts");
  assert.equal(targetPath("[src/a.ts]", "/work", "/home/u"), "/work/src/a.ts");
  assert.equal(targetPath("~/.claude/settings.json", "/work", "/home/u"), "/home/u/.claude/settings.json");
  assert.equal(targetPath("file:///etc/hosts", "/work", "/home/u"), "/etc/hosts");
  assert.deepEqual(targetPath("memory://x", "/work", "/home/u"), { scheme: "memory://x" });
  assert.equal(targetPath("", "/work", "/home/u"), null);
});

test("an edit is judged on every file its fields or patch headers name", () => {
  const files = r => r.calls.map(c => c.tool_input.file_path);
  assert.deepEqual(files(mapToolCall("edit", { input: "[src/a.ts#1A2B]\n+x\n[\"b c.ts\"]\n¶d.ts#FFFF\n" }, { cwd: "/w" })), [
    "/w/src/a.ts",
    "/w/b c.ts",
    "/w/d.ts",
  ]);
  // omp skips the headers when path is set; the guard does not.
  assert.deepEqual(files(mapToolCall("edit", { path: "a.ts", input: "[b.ts#0000]\n" }, { cwd: "/w" })), ["/w/a.ts", "/w/b.ts"]);
  assert.deepEqual(files(mapToolCall("edit", { path: "a.ts", paths: ["a.ts"] }, { cwd: "/w" })), ["/w/a.ts"]);
  assert.ok(mapToolCall("edit", { input: "no header here" }, { cwd: "/w" }).block);
});

test("an MCP tool takes its Claude Code name from omp's record of it", () => {
  const tools = [{ name: "mcp__hov_send", mcpServerName: "hov", mcpToolName: "send" }];
  assert.equal(mapToolCall("mcp__hov_send", { to: "x" }, { tools }).calls[0].tool_name, "mcp__hov__send");
  assert.equal(mapToolCall("mcp__hov_send", {}, { tools: () => tools }).calls[0].tool_name, "mcp__hov__send");
  blocked(mapToolCall("mcp__hov_send", {}, { tools: [] }));
  // omp 19.4.11 records a plugin's server as <plugin>:<server> (seen live: "hov-omp:hov").
  const plugin = [{ name: "mcp__hov_omp_hov_inbox", mcpServerName: "hov-omp:hov", mcpToolName: "inbox" }];
  assert.equal(mapToolCall("mcp__hov_omp_hov_inbox", { keep: true }, { tools: plugin }).calls[0].tool_name, "mcp__plugin_hov-omp_hov__inbox");
});

test("claude names for the read-only tools that have one", () => {
  assert.equal(mapToolCall("ask", {}).calls[0].tool_name, "AskUserQuestion");
  assert.equal(mapToolCall("todo", {}).calls[0].tool_name, "TodoWrite");
  assert.equal(mapToolCall("web_search", { query: "x" }).calls[0].tool_name, "WebSearch");
  assert.equal(mapToolCall("task", { tasks: [] }).calls[0].tool_name, "Agent");
});

test("an eval cell becomes the cell plus each sh() command it runs", () => {
  const r = mapToolCall("eval", { language: "py", code: 'sh("ls -la")\nsh("git status")' }, { cwd: "/w" });
  assert.equal(r.calls.length, 3);
  assert.match(r.calls[0].tool_input.command, /^python3 -c '/);
  assert.deepEqual(r.calls.slice(1).map(c => c.command), ["ls -la", "git status"]);
  assert.ok(r.calls.every(c => c.synthetic));
  assert.match(mapToolCall("eval", { code: "1 + 1" }, { cwd: "/w" }).calls[0].tool_input.command, /^node -e '/);
});

test("eval magic lines: %bun is a command, %load reads its script", () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "omp-map-"));
  writeFileSync(path.join(dir, "s.js"), "await sh('make test')\n");
  assert.deepEqual(evalMagic("%load s.js", "js", dir).code, "await sh('make test')\n");
  const viaMap = mapToolCall("eval", { language: "js", code: "%load s.js" }, { cwd: dir });
  assert.deepEqual(viaMap.calls.slice(1).map(c => c.command), ["make test"]);
  assert.equal(evalMagic("%bun add left-pad", "js", dir).calls[0].command, "bun add left-pad");
  blocked(evalMagic("%load skill://x/y.js", "js", dir));
  blocked(evalMagic("%load a.js b.js", "js", dir));
  // Python cells read only %load as magic; anything else is Python source.
  assert.equal(evalMagic("%bun add x", "py", dir).code, "%bun add x");
});

test("lsp writes are Edit calls on the file they name", () => {
  const r = mapToolCall("lsp", { action: "rename", file: "src/a.ts", line: 1, symbol: "x", new_name: "y" }, { cwd: "/w" });
  assert.deepEqual(r.calls.map(c => [c.tool_name, c.tool_input.file_path]), [["Edit", "/w/src/a.ts"]]);
  const preview = mapToolCall("lsp", { action: "rename", file: "src/a.ts", new_name: "y", apply: false }, { cwd: "/w" });
  assert.equal(preview.calls[0].tool_name, "lsp");
  const moved = mapToolCall("lsp", { action: "rename_file", file: "a.ts", new_name: "b.ts" }, { cwd: "/w" });
  assert.deepEqual(moved.calls.map(c => c.tool_input.file_path), ["/w/a.ts", "/w/b.ts"]);
  blocked(mapToolCall("lsp", { action: "code_actions", apply: true }, { cwd: "/w" }));
  blocked(mapToolCall("lsp", { action: "request", payload: "{}" }, { cwd: "/w" }));
});

function blocked(r) {
  assert.ok(r && typeof r.block === "string", `expected a block, got ${JSON.stringify(r)}`);
}

test("a write through a link and then .. is mapped to both files it could reach", () => {
  const root = realpathSync(mkdtempSync(path.join(os.tmpdir(), "omp-landed-")));
  const cwd = path.join(root, "work");
  mkdirSync(path.join(root, "other", "deep"), { recursive: true });
  mkdirSync(cwd);
  symlinkSync(path.join(root, "other", "deep"), path.join(cwd, "l"));
  // Flattened, l/../x.txt is a file in the work folder; opened, it is a file under other/.
  assert.equal(targetPath("l/../x.txt", cwd, root), path.join(cwd, "x.txt"));
  assert.equal(landedPath("l/../x.txt", cwd, root), path.join(root, "other", "x.txt"));
  // No link before the `..`, or no `..` after the link: one file, so nothing to add.
  assert.equal(landedPath("a/../x.txt", cwd, root), null);
  assert.equal(landedPath("l/x.txt", cwd, root), null);
  assert.equal(landedPath("memory://x", cwd, root), null);

  const write = mapToolCall("write", { path: "l/../x.txt", content: "x" }, { cwd, home: root });
  assert.deepEqual(
    write.calls.map(c => [c.tool_name, c.tool_input.file_path, c.path, Boolean(c.synthetic), Boolean(c.landed)]),
    [
      ["Write", path.join(cwd, "x.txt"), path.join(cwd, "x.txt"), false, false],
      ["Write", path.join(root, "other", "x.txt"), path.join(root, "other", "x.txt"), true, true],
    ],
  );
  // The absolute spelling, which omp hands to the system as typed, maps the same way.
  const absolute = mapToolCall("write", { path: `${cwd}/l/../x.txt`, content: "x" }, { cwd, home: root });
  assert.deepEqual(absolute.calls.map(c => c.tool_input.file_path), [path.join(cwd, "x.txt"), path.join(root, "other", "x.txt")]);
  const edit = mapToolCall("edit", { path: "l/../x.txt", edits: [] }, { cwd, home: root });
  assert.deepEqual(
    edit.calls.map(c => c.tool_input.file_path),
    [path.join(cwd, "x.txt"), path.join(root, "other", "x.txt")],
  );
  const plain = mapToolCall("write", { path: "notes.md", content: "x" }, { cwd, home: root });
  assert.equal(plain.calls.length, 1);
  // ~ is expanded as written, so a `..` after a link under the home folder is walked too.
  symlinkSync(path.join(root, "other", "deep"), path.join(root, "hl"));
  assert.equal(targetPath("~/hl/../x.txt", cwd, root), path.join(root, "x.txt"));
  assert.equal(landedPath("~/hl/../x.txt", cwd, root), path.join(root, "other", "x.txt"));
  const tilde = mapToolCall("write", { path: "~/hl/../x.txt", content: "x" }, { cwd, home: root });
  assert.deepEqual(tilde.calls.map(c => c.tool_input.file_path), [path.join(root, "x.txt"), path.join(root, "other", "x.txt")]);
});

test("a target the guard cannot follow to its end is refused", () => {
  const root = realpathSync(mkdtempSync(path.join(os.tmpdir(), "omp-unfollowed-")));
  const cwd = path.join(root, "work");
  mkdirSync(cwd);
  symlinkSync("loop-b", path.join(cwd, "loop-a"));
  symlinkSync("loop-a", path.join(cwd, "loop-b"));
  assert.deepEqual(landedPath("loop-a/x.txt", cwd, root), { unfollowed: true });
  for (const [tool, input] of [
    ["write", { path: "loop-a/x.txt", content: "x" }],
    ["edit", { path: "loop-a/x.txt", edits: [] }],
    ["edit", { paths: ["ok.txt", "loop-a/x.txt"], edits: [] }],
    ["lsp", { action: "rename", file: "loop-a/x.ts", line: 1, symbol: "x", new_name: "y" }],
  ]) {
    const r = mapToolCall(tool, input, { cwd, home: root });
    blocked(r);
    assert.match(r.block, /cannot follow/, tool);
  }
  const load = evalMagic("%load loop-a/s.py", "py", cwd, root);
  blocked(load);
  assert.match(load.block, /cannot follow/);

  // After a call has run, its hooks are given the call as named: nothing is followed or refused.
  const after = mapToolCall("write", { path: "loop-a/x.txt", content: "x" }, { cwd, home: root, landed: false });
  assert.deepEqual(after.calls.map(c => c.tool_input.file_path), [path.join(cwd, "loop-a", "x.txt")]);
  const afterEdit = mapToolCall("edit", { paths: ["ok.txt", "loop-a/x.txt"], edits: [] }, { cwd, home: root, landed: false });
  assert.deepEqual(afterEdit.calls.map(c => c.tool_input.file_path), [path.join(cwd, "ok.txt"), path.join(cwd, "loop-a", "x.txt")]);

  // A folder nobody may search stops the system where it stops the guard, so a path into it is
  // one file and is not refused, unless the working folder itself sits behind that folder.
  if (!(process.getuid && process.getuid() === 0)) {
    const shut = path.join(root, "shut");
    mkdirSync(path.join(shut, "in"), { recursive: true });
    chmodSync(shut, 0o000);
    try {
      assert.equal(landedPath(path.join(shut, "in", "x.txt"), cwd, root), null);
      assert.equal(mapToolCall("write", { path: "../shut/in/x.txt", content: "x" }, { cwd, home: root }).calls.length, 1);
      assert.deepEqual(landedPath("x.txt", path.join(shut, "in"), root), { unfollowed: true });
      blocked(mapToolCall("write", { path: path.join(shut, "in", "x.txt"), content: "x" }, { cwd: path.join(shut, "in"), home: root }));
      // The flattened path is judged from the same working folder: this one leads into the
      // shut folder only once its `..` are dropped.
      mkdirSync(path.join(root, "far", "a", "b"), { recursive: true });
      symlinkSync(path.join(root, "far", "a", "b"), path.join(cwd, "behind"));
      const flattensInside = `${cwd}/behind/../../shut/in/x.txt`;
      assert.deepEqual(landedPath(flattensInside, path.join(shut, "in"), root), { unfollowed: true });
      assert.notDeepEqual(landedPath(flattensInside, cwd, root), { unfollowed: true });
    } finally {
      chmodSync(shut, 0o755);
    }
  }
});

test("eval %load through a link and then .. is refused: the guard cannot tell which script would run", () => {
  const root = realpathSync(mkdtempSync(path.join(os.tmpdir(), "omp-load-")));
  const cwd = path.join(root, "work");
  mkdirSync(path.join(root, "other", "deep"), { recursive: true });
  mkdirSync(cwd);
  symlinkSync(path.join(root, "other", "deep"), path.join(cwd, "l"));
  writeFileSync(path.join(cwd, "s.py"), "print(1)\n");
  writeFileSync(path.join(root, "other", "s.py"), "sh('make test')\n");
  for (const spelling of ["l/../s.py", `${cwd}/l/../s.py`]) {
    const r = evalMagic(`%load ${spelling}`, "py", cwd, root);
    blocked(r);
    assert.match(r.block, /which file would run/, spelling);
  }
  // Named directly, each script is read and judged as before.
  assert.equal(evalMagic("%load s.py", "py", cwd, root).code, "print(1)\n");
  assert.equal(evalMagic(`%load ${path.join(root, "other", "s.py")}`, "py", cwd, root).code, "sh('make test')\n");
  // A link straight to a script is one file: the guard reads the script the link leads to.
  symlinkSync(path.join(root, "other", "s.py"), path.join(cwd, "linked.py"));
  assert.equal(evalMagic("%load linked.py", "py", cwd, root).code, "sh('make test')\n");
});
