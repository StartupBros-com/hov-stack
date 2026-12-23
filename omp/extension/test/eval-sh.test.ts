// The eval sh() extractor: what it reads as a fixed command, and what it refuses.

import assert from "node:assert/strict";
import { cellAsCommand, PLACEHOLDER, shellCommands } from "../lib/eval-sh.ts";
import { test } from "./harness.ts";

const cmds = (code, lang) => {
  const r = shellCommands(code, lang);
  assert.ok(r.commands, `expected commands, got ${JSON.stringify(r)}`);
  return r.commands;
};
const refused = (code, lang, pattern) => {
  const r = shellCommands(code, lang);
  assert.ok(r.refuse, `expected a refusal for ${JSON.stringify(code)}, got ${JSON.stringify(r)}`);
  if (pattern) assert.match(r.refuse, pattern);
};

test("plain sh() calls in Python and JS", () => {
  assert.deepEqual(cmds('sh("git status")', "py"), ["git status"]);
  assert.deepEqual(cmds("out = sh('ls -la', timeout=5)\nprint(out)", "py"), ["ls -la"]);
  assert.deepEqual(cmds('sh(command="make test")', "py"), ["make test"]);
  assert.deepEqual(cmds('sh("""echo one\necho two""")', "py"), ["echo one\necho two"]);
  assert.deepEqual(cmds("await sh('git log -1')", "js"), ["git log -1"]);
  assert.deepEqual(cmds('const a = await sh("a"); const b = await sh("b", { timeout: 3 });', "js"), ["a", "b"]);
});

test("escapes decode as the language decodes them", () => {
  assert.deepEqual(cmds('sh("echo \\"hi\\"\\tthere")', "py"), ['echo "hi"\tthere']);
  assert.deepEqual(cmds('sh(r"grep \\d+ f")', "py"), ["grep \\d+ f"]);
  assert.deepEqual(cmds('sh(f"git {{literal}}")', "py"), ["git {literal}"]);
  assert.deepEqual(cmds("await sh('git\\x20reset')", "js"), ["git reset"]);
});

test("a JS tagged template keeps its raw text and quotes each value", () => {
  assert.deepEqual(cmds("await sh`git log ${ref} -1`", "js"), [`git log '${PLACEHOLDER}' -1`]);
  assert.deepEqual(cmds("await sh`echo \\x41`", "js"), ["echo \\x41"]);
  assert.deepEqual(cmds("await sh`echo ${await sh`pwd`}`", "js"), [`echo '${PLACEHOLDER}'`, "pwd"]);
});

test("comments and strings that merely mention sh are not calls", () => {
  assert.deepEqual(cmds("# sh('rm -rf /')\nprint('sh')", "py"), []);
  assert.deepEqual(cmds("// sh('x')\n/* sh('y') */\nconst shape = 1; const fish = 2;", "js"), []);
  assert.deepEqual(cmds("import subprocess\nsubprocess.run(['ls'])", "py"), []);
});

test("commands built at run time are refused", () => {
  refused('x = "reset"\nsh(f"git {x}")', "py", /interpolation/);
  refused("sh(cmd)", "py", /not a plain string literal/);
  refused('sh("git " + flag)', "py", /joined or computed/);
  refused('sh("git" "status")', "py", /joined or computed/);
  refused("await sh(`git ${x}`)", "js", /interpolation/);
  refused("await sh(['git', 'status'])", "js", /not a plain string literal/);
});

test("sh used other than by calling it is refused", () => {
  refused("run = sh\nrun('ls')", "py", /without calling it/);
  refused("const f = sh; await f('ls');", "js", /without calling it/);
  refused("await helpers.sh('ls')", "js", /property/);
  refused("[sh][0]('ls')", "js", /without calling it/);
});

test("code hidden in strings and the bridge names are refused", () => {
  refused("exec(\"sh('git reset --hard')\")", "py", /holds an sh call/);
  refused("eval(\"await sh('ls')\")", "js", /holds an sh call/);
  refused("await globalThis.__omp_call_tool__('__shell__', { command: 'ls' })", "js", /bridge/);
  refused("_bridge_call('__shell__', {'command': 'ls'})", "py", /bridge/);
});

test("only omp's two eval languages are read", () => {
  refused('sh("ls")', "python", /not one the guard reads/);
  refused('sh("ls")', undefined, /not one the guard reads/);
});

test("the whole cell becomes one inline-script command", () => {
  assert.equal(cellAsCommand("print('it''s')", "py"), "python3 -c 'print('\\''it'\\'''\\''s'\\'')'");
  assert.equal(cellAsCommand("1", "js"), "node -e '1'");
});
