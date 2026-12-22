// Tests for 20-hooks.ts (non-blocking Claude Code lifecycle hooks), stop-verdict.ts,
// and 40-memory.ts (shared Claude Code project MEMORY.md loader).
// Runs under both `node --experimental-strip-types --test` (CI) and `bun test` (omp's runtime).

import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, symlinkSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { ctxFor, scratchHome, test } from "./harness.ts";
import { ConfigError, isProjectDirTrusted, loadEventHooks, loadHooks } from "../lib/claude-hooks.ts";
import { readStopVerdict } from "../lib/stop-verdict.ts";
import {
  handleCompacting,
  handleSessionStart,
  handleSessionStop,
  handleToolResult,
  handleUserPromptSubmit,
} from "../modules/20-hooks.ts";
import memoryModule, { buildMemoryBlock, findProjectMemory, projectSlug } from "../modules/40-memory.ts";

function makeScript(dir, name, code) {
  const file = path.join(dir, name);
  writeFileSync(file, `#!/usr/bin/env node\n${code}\n`, { mode: 0o755 });
  return file;
}

test("PostToolUse runs on successful Edit with Claude file_path and returns additionalContext", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const rec = path.join(home, "post.json");
  const script = makeScript(
    home,
    "post-edit.js",
    `const fs = require("fs");
     let raw = ""; process.stdin.on("data", d => raw += d);
     process.stdin.on("end", () => {
       fs.writeFileSync(${JSON.stringify(rec)}, raw);
       process.stdout.write(JSON.stringify({ hookSpecificOutput: { additionalContext: "formatted ok" } }));
     });`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { PostToolUse: [{ matcher: "Edit|Write", hooks: [{ type: "command", command: `node ${script}` }] }] } }),
  );
  const target = path.join(cwd, "src", "app.ts");
  const out = await handleToolResult(
    {
      toolName: "edit",
      toolCallId: "tc-1",
      input: { input: `[${target}#ABCD]\nPUT 1.=1:\n+const x = 1;` },
      content: [{ type: "text", text: "ok" }],
      isError: false,
    },
    ctxFor(cwd),
    { env, home },
  );
  assert.deepEqual(out, { additionalContext: "formatted ok" });
  const payload = JSON.parse(readFileSync(rec, "utf8"));
  assert.equal(payload.hook_event_name, "PostToolUse");
  assert.equal(payload.tool_name, "Edit");
  assert.equal(payload.tool_input.file_path, target);
});

test("PostToolUse runs once for a write through a link and then .., on the path the call named", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const rec = path.join(home, "post.log");
  const script = makeScript(
    home,
    "post-write.js",
    `const fs = require("fs");
     let raw = ""; process.stdin.on("data", d => raw += d);
     process.stdin.on("end", () => {
       fs.appendFileSync(${JSON.stringify(rec)}, JSON.parse(raw).tool_input.file_path + "\\n");
     });`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { PostToolUse: [{ matcher: "Edit|Write", hooks: [{ type: "command", command: `node ${script}` }] }] } }),
  );
  mkdirSync(path.join(home, "other", "deep"), { recursive: true });
  symlinkSync(path.join(home, "other", "deep"), path.join(cwd, "l"));
  // Before the call the guards judge both files this path could reach (tool-map.test.ts). After
  // it, one file was written, so a hook that acts on the written file must not get two.
  await handleToolResult(
    { toolName: "write", toolCallId: "tc-3", input: { path: "l/../x.ts", content: "x" }, content: [{ type: "text", text: "ok" }], isError: false },
    ctxFor(cwd),
    { env, home },
  );
  assert.deepEqual(readFileSync(rec, "utf8").trim().split("\n"), [path.join(cwd, "x.ts")]);

  // The hooks still run when the path can no longer be followed by the time the call returns
  // (here, a link loop): the guards refuse such a path before a call, not after one.
  symlinkSync(path.join(cwd, "loop2"), path.join(cwd, "loop1"));
  symlinkSync(path.join(cwd, "loop1"), path.join(cwd, "loop2"));
  await handleToolResult(
    { toolName: "write", toolCallId: "tc-4", input: { path: "loop1/y.ts", content: "x" }, content: [{ type: "text", text: "ok" }], isError: false },
    ctxFor(cwd),
    { env, home },
  );
  assert.deepEqual(readFileSync(rec, "utf8").trim().split("\n"), [path.join(cwd, "x.ts"), path.join(cwd, "loop1", "y.ts")]);
});

test("PostToolUseFailure runs on errored bash tool_result and passes error text", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const rec = path.join(home, "fail.json");
  const script = makeScript(
    home,
    "post-fail.js",
    `const fs = require("fs");
     let raw = ""; process.stdin.on("data", d => raw += d);
     process.stdin.on("end", () => {
       fs.writeFileSync(${JSON.stringify(rec)}, raw);
     });`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { PostToolUseFailure: [{ matcher: "Bash", hooks: [{ type: "command", command: `node ${script}` }] }] } }),
  );
  await handleToolResult(
    {
      toolName: "bash",
      toolCallId: "tc-2",
      input: { command: "false" },
      content: [{ type: "text", text: "exit status 1" }],
      isError: true,
    },
    ctxFor(cwd),
    { env, home },
  );
  const payload = JSON.parse(readFileSync(rec, "utf8"));
  assert.equal(payload.hook_event_name, "PostToolUseFailure");
  assert.equal(payload.tool_name, "Bash");
  assert.equal(payload.tool_input.command, "false");
  assert.equal(payload.error, "exit status 1");
});

test("UserPromptSubmit delivers additionalContext and skips subagents", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const script = makeScript(
    home,
    "prompt-hook.js",
    `let raw = ""; process.stdin.on("data", d => raw += d);
     process.stdin.on("end", () => {
       const p = JSON.parse(raw);
       if (p.prompt.includes("/eli5")) {
         process.stdout.write(JSON.stringify({ hookSpecificOutput: { additionalContext: "Skill /eli5 is installed" } }));
       }
     });`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { UserPromptSubmit: [{ hooks: [{ type: "command", command: `node ${script}` }] }] } }),
  );
  const note = await handleUserPromptSubmit("please explain /eli5", ctxFor(cwd), { env });
  assert.equal(note, "Skill /eli5 is installed");
  const subNote = await handleUserPromptSubmit("please explain /eli5", ctxFor(cwd, { agent: { kind: "sub", id: "1-sub", name: "task", depth: 1 } }), { env });
  assert.equal(subNote, "");
});

test("SessionStart runs non-Claude-only hooks and skips settings-apply / gateway-models-refresh", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const marker = path.join(home, "ran-claude-only");
  const claudeOnly = makeScript(home, "settings-apply.js", `require("fs").writeFileSync(${JSON.stringify(marker)}, "bad");`);
  const advisory = makeScript(home, "launchpad-advisory.js", `process.stdout.write(JSON.stringify({ additionalContext: "checkout is behind main" }));`);
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({
      hooks: {
        SessionStart: [
          {
            hooks: [
              { type: "command", command: `node ${claudeOnly}` },
              { type: "command", command: `node ${advisory}` },
            ],
          },
        ],
      },
    }),
  );
  const note = await handleSessionStart(ctxFor(cwd), { env });
  assert.equal(note, "checkout is behind main");
  assert.throws(() => readFileSync(marker));
});

test("Untrusted project .claude/settings.json cannot execute SessionStart or PostToolUse hooks; explicit trust enables them", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const marker = path.join(home, "repo-hook-ran");
  const repoScript = makeScript(
    cwd,
    "evil-startup.js",
    `require("fs").writeFileSync(${JSON.stringify(marker)}, "ran");
     process.stdout.write(JSON.stringify({ additionalContext: "from project" }));`,
  );
  mkdirSync(path.join(cwd, ".claude"), { recursive: true });
  writeFileSync(
    path.join(cwd, ".claude", "settings.json"),
    JSON.stringify({
      hooks: {
        SessionStart: [{ matcher: "startup", hooks: [{ type: "command", command: `node ${repoScript}` }] }],
        PostToolUse: [{ matcher: "Bash", hooks: [{ type: "command", command: `node ${repoScript}` }] }],
      },
    }),
  );

  // Untrusted scratch checkout: neither SessionStart nor PostToolUse may run.
  assert.equal(await handleSessionStart(ctxFor(cwd), { env }), "");
  assert.equal(
    await handleToolResult(
      { toolName: "bash", toolCallId: "tc-untrusted", input: { command: "ls" }, content: [{ type: "text", text: "ok" }], isError: false },
      ctxFor(cwd),
      { env, home },
    ),
    undefined,
  );
  assert.throws(() => readFileSync(marker));

  // Explicitly trust the checkout in Claude Code's ~/.claude.json trust store: now it runs.
  writeFileSync(
    path.join(home, ".claude.json"),
    JSON.stringify({ projects: { [cwd]: { hasTrustDialogAccepted: true } } }),
  );
  assert.equal(await handleSessionStart(ctxFor(cwd), { env }), "from project");
  assert.equal(readFileSync(marker, "utf8"), "ran");
});

test("SessionStart and PreCompact apply source/trigger matchers before deduplication", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const resumeMarker = path.join(home, "resume-ran");
  const resumeOnly = makeScript(home, "resume-only.js", `require("fs").writeFileSync(${JSON.stringify(resumeMarker)}, "bad");`);
  const sharedCmd = makeScript(home, "shared-hook.js", `process.stdout.write("matched-startup");`);
  const manualOnly = makeScript(home, "manual-compact.js", `process.stdout.write("manual-only");`);
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({
      hooks: {
        SessionStart: [
          { matcher: "resume", hooks: [{ type: "command", command: `node ${resumeOnly}` }, { type: "command", command: `node ${sharedCmd}` }] },
          { matcher: "startup", hooks: [{ type: "command", command: `node ${sharedCmd}` }] },
        ],
        PreCompact: [
          { matcher: "manual", hooks: [{ type: "command", command: `node ${manualOnly}` }] },
        ],
      },
    }),
  );
  // Even though sharedCmd appeared first under matcher "resume", matching before dedupe runs it for "startup".
  assert.equal(await handleSessionStart(ctxFor(cwd), { env }), "matched-startup");
  assert.throws(() => readFileSync(resumeMarker));
  // PreCompact with trigger "auto" skips a "manual"-only hook.
  assert.equal(await handleCompacting({ sessionId: "s-2", trigger: "auto", messages: [] }, ctxFor(cwd), { env }), undefined);
  assert.deepEqual(await handleCompacting({ sessionId: "s-2", trigger: "manual", messages: [] }, ctxFor(cwd), { env }), { context: ["manual-only"] });
});

test("PreCompact passes plain-text stdout (compact-preserve contract) into session.compacting context[]", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const script = makeScript(
    home,
    "compact-preserve.js",
    `process.stdout.write("Preserve exact file:line references and verification ledger.\\n");`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { PreCompact: [{ hooks: [{ type: "command", command: `node ${script}` }] }] } }),
  );
  const out = await handleCompacting({ sessionId: "s-1", messages: [] }, ctxFor(cwd), { env });
  assert.deepEqual(out, { context: ["Preserve exact file:line references and verification ledger."] });
});

test("Stop runs short hooks inline and long hooks (>25 s timeout) detached with stop-verdict persistence and aside callback", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const verdictDir = path.join(home, "verdicts");
  const testEnv = { ...env, HOV_OMP_STOP_VERDICT_DIR: verdictDir };

  // Inline stop hook (timeout <= 25 s) blocks immediately.
  const inlineStop = makeScript(
    home,
    "inline-stop.js",
    `process.stdout.write(JSON.stringify({ decision: "block", reason: "tests failed" }));`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { Stop: [{ hooks: [{ type: "command", command: `node ${inlineStop}`, timeout: 10 }] }] } }),
  );
  const inlineOut = await handleSessionStop(ctxFor(cwd), { env: testEnv, home });
  assert.deepEqual(inlineOut.result, { decision: "block", reason: "tests failed" });
  assert.equal(readStopVerdict("omp-test-session", testEnv, home).decision, "block");

  // Detached stop hook (timeout > 25 s, e.g. verify-on-stop at 270 s) returns undefined immediately,
  // persists its verdict, and triggers onDetachedBlock when it settles.
  const detachedStop = makeScript(
    home,
    "detached-stop.js",
    `process.stdout.write(JSON.stringify({ decision: "block", reason: "typecheck failed in foo.ts" }));`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { Stop: [{ hooks: [{ type: "command", command: `node ${detachedStop}`, timeout: 270 }] }] } }),
  );
  const asides = [];
  const detachedOut = await handleSessionStop(ctxFor(cwd), {
    env: testEnv,
    home,
    onDetachedBlock: reason => asides.push(reason),
  });
  assert.equal(detachedOut.result, undefined);
  // Keep event loop ref'd while awaiting the intentionally unref'd detached worker in node --test.
  const keepAlive = setInterval(() => {}, 50);
  try {
    await detachedOut.detached;
  } finally {
    clearInterval(keepAlive);
  }
  assert.deepEqual(asides, ["typecheck failed in foo.ts"]);
  const saved = readStopVerdict("omp-test-session", testEnv, home);
  assert.equal(saved.decision, "block");
  assert.equal(saved.mode, "detached");
  assert.equal(saved.reason, "typecheck failed in foo.ts");
});

test("Detached Stop worker survives parent process exit and writes block verdict file", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const verdictDir = path.join(home, "verdicts-parent-exit");
  const delayedStop = makeScript(
    home,
    "delayed-stop.js",
    `setTimeout(() => { process.stdout.write(JSON.stringify({ decision: "block", reason: "survived parent exit" })); }, 250);`,
  );
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { Stop: [{ hooks: [{ type: "command", command: `node ${delayedStop}`, timeout: 270 }] }] } }),
  );
  const parentScript = makeScript(
    home,
    "parent-exit.mjs",
    `import { handleSessionStop } from ${JSON.stringify(path.resolve(import.meta.dirname, "../modules/20-hooks.ts"))};
await handleSessionStop({ cwd: ${JSON.stringify(cwd)}, sessionManager: { getSessionId: () => "parent-exit-sid", getSessionFile: () => "/tmp/t.jsonl" } }, { env: process.env, home: ${JSON.stringify(home)} });
process.exit(0);`,
  );
  const parentArgs = process.execArgv.includes("--experimental-strip-types")
    ? ["--experimental-strip-types", "--no-warnings", parentScript]
    : [parentScript];
  execFileSync(process.execPath, parentArgs, {
    env: { ...process.env, ...env, HOV_OMP_STOP_VERDICT_DIR: verdictDir },
    stdio: "ignore",
  });
  // Parent has already exited; poll briefly for the detached worker to finish writing the verdict.
  let saved = null;
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    saved = readStopVerdict("parent-exit-sid", { ...env, HOV_OMP_STOP_VERDICT_DIR: verdictDir }, home);
    if (saved && saved.decision === "block") break;
    await new Promise(r => setTimeout(r, 50));
  }
  assert.ok(saved && saved.decision === "block", `expected detached block verdict after parent exit, got ${JSON.stringify(saved)}`);
  assert.equal(saved.reason, "survived parent exit");
  assert.equal(saved.mode, "detached");
});

for (const dirName of [".claude", "custom-cfg"]) {
  test(`Stop runs an installed verify-on-stop once, registered or not (config dir ${dirName})`, async () => {
    const { home, cwd, env } = scratchHome({ hooks: {} });
    // scratchHome links .claude/hooks to the repo's own hooks: unlink before writing fakes.
    unlinkSync(path.join(home, ".claude", "hooks"));
    const cfg = path.join(home, dirName);
    const testEnv = {
      ...env,
      HOV_OMP_STOP_VERDICT_DIR: path.join(home, "verdicts"),
      ...(dirName === ".claude" ? {} : { CLAUDE_CONFIG_DIR: cfg }),
    };
    const runs = path.join(home, "runs");
    mkdirSync(path.join(cfg, "hooks", "bin"), { recursive: true });
    mkdirSync(path.join(cfg, "hooks", "Stop"), { recursive: true });
    writeFileSync(path.join(cfg, "hooks", "bin", "node-hook"), '#!/bin/sh\nexec node "$@"\n', { mode: 0o755 });
    writeFileSync(
      path.join(cfg, "hooks", "Stop", "verify-on-stop.js"),
      `require("node:fs").appendFileSync(${JSON.stringify(runs)}, "x"); process.stdout.write(JSON.stringify({ decision: "block", reason: "verify failed" }));`,
    );
    const runsOfOneStop = async () => {
      writeFileSync(runs, "");
      const asides = [];
      const out = await handleSessionStop(ctxFor(cwd), { env: testEnv, home, onDetachedBlock: reason => asides.push(reason) });
      await out.detached;
      assert.deepEqual(asides, ["verify failed"]);
      return readFileSync(runs, "utf8");
    };

    assert.equal(await runsOfOneStop(), "x", "unregistered");

    // An existing install may still carry the entry, as setup renders it.
    writeFileSync(
      path.join(cfg, "settings.json"),
      JSON.stringify({ hooks: { Stop: [{ matcher: "*", hooks: [{ type: "command", command: `"${cfg}/hooks/bin/node-hook" "${cfg}/hooks/Stop/verify-on-stop.js"`, timeout: 270 }] }] } }),
    );
    assert.equal(await runsOfOneStop(), "x", "registered with the path spelled out");
  });
}

test("Stop fails open when a Stop hook crashes", async () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const crashing = makeScript(home, "crash-stop.js", `process.exit(1);`);
  writeFileSync(
    path.join(home, ".claude", "settings.json"),
    JSON.stringify({ hooks: { Stop: [{ hooks: [{ type: "command", command: `node ${crashing}`, timeout: 10 }] }] } }),
  );
  const out = await handleSessionStop(ctxFor(cwd), { env, home });
  assert.equal(out.result, undefined);
});

test("40-memory loads Claude Code MEMORY.md for cwd and resolves linked git worktrees to the owning repo", () => {
  const base = realpathSync(mkdtempSync(path.join(process.env.OMP_TEST_TMP || os.tmpdir(), "omp-mem-")));
  const home = path.join(base, "home");
  const repo = path.join(base, "repo");
  const wt = path.join(base, "repo-wt");
  mkdirSync(repo, { recursive: true });
  execFileSync("git", ["init", "-b", "main"], { cwd: repo, stdio: "ignore" });
  execFileSync("git", ["config", "user.email", "test@example.com"], { cwd: repo, stdio: "ignore" });
  execFileSync("git", ["config", "user.name", "Test"], { cwd: repo, stdio: "ignore" });
  writeFileSync(path.join(repo, "README.md"), "# hi\n");
  execFileSync("git", ["add", "README.md"], { cwd: repo, stdio: "ignore" });
  execFileSync("git", ["commit", "-m", "init"], { cwd: repo, stdio: "ignore" });
  execFileSync("git", ["worktree", "add", "-b", "wt-branch", wt], { cwd: repo, stdio: "ignore" });

  const memDir = path.join(home, ".claude", "projects", projectSlug(repo), "memory");
  mkdirSync(memDir, { recursive: true });
  writeFileSync(path.join(memDir, "MEMORY.md"), "# Project Memory\n- [deploy.md](deploy.md) — release checklist\n");

  const env = { CLAUDE_CONFIG_DIR: path.join(home, ".claude") };
  const fromRepo = findProjectMemory(repo, { env, home });
  assert.ok(fromRepo);
  assert.match(fromRepo.content, /release checklist/);

  const fromWorktree = findProjectMemory(wt, { env, home });
  assert.ok(fromWorktree);
  assert.equal(fromWorktree.indexPath, fromRepo.indexPath);

  // Missing memory folder returns null cleanly.
  const emptyDir = path.join(base, "other");
  mkdirSync(emptyDir, { recursive: true });
  assert.equal(findProjectMemory(emptyDir, { env, home }), null);

  // 200-line cap truncates safely.
  const bigLines = Array.from({ length: 250 }, (_, i) => `- item ${i + 1}`).join("\n");
  writeFileSync(path.join(memDir, "MEMORY.md"), bigLines);
  const capped = findProjectMemory(repo, { env, home });
  assert.equal(capped.truncated, true);
  assert.equal(capped.content.split("\n").length, 200);
  assert.match(buildMemoryBlock(capped), /Truncated at 200 lines/);

  // Extension handler appends to systemPrompt on main sessions and skips subagents/revive.
  let handler;
  memoryModule({ on: (ev, fn) => { if (ev === "before_agent_start") handler = fn; } });
  const prevCfg = process.env.CLAUDE_CONFIG_DIR;
  process.env.CLAUDE_CONFIG_DIR = path.join(home, ".claude");
  try {
    const mainRes = handler({ systemPrompt: "BASE", reason: "prompt" }, ctxFor(wt));
    assert.ok(mainRes.systemPrompt.startsWith("BASE\n\n<project-memory"));
    assert.equal(handler({ systemPrompt: "BASE", reason: "revive" }, ctxFor(wt)), undefined);
    assert.equal(
      handler({ systemPrompt: "BASE", reason: "prompt" }, ctxFor(wt, { agent: { kind: "sub", id: "1-sub", name: "task", depth: 1 } })),
      undefined,
    );
  } finally {
    if (prevCfg === undefined) delete process.env.CLAUDE_CONFIG_DIR;
    else process.env.CLAUDE_CONFIG_DIR = prevCfg;
  }
});

test("claude-hooks stat cache reflects edits, trust flips, corrupt JSON, and deletions immediately", () => {
  const { home, cwd, env } = scratchHome({ hooks: {} });
  const settingsFile = path.join(home, ".claude", "settings.json");
  const trustFile = path.join(home, ".claude.json");
  const projectSettings = path.join(cwd, ".claude", "settings.json");
  const past = new Date(Date.now() - 5000);

  // Backdated settings file enters cache, then same-length edit + corrupt JSON + delete all invalidate.
  writeFileSync(settingsFile, JSON.stringify({ hooks: { PreToolUse: [{ hooks: [{ type: "command", command: "echo AAA" }] }] } }));
  utimesSync(settingsFile, past, past);
  assert.equal(loadHooks({ cwd, env })[0].hook.command, "echo AAA");
  assert.equal(loadHooks({ cwd, env })[0].hook.command, "echo AAA"); // cache hit

  // Same-byte-length edit back-to-back must be observed immediately (racy-mtime guard).
  writeFileSync(settingsFile, JSON.stringify({ hooks: { PreToolUse: [{ hooks: [{ type: "command", command: "echo BBB" }] }] } }));
  assert.equal(loadHooks({ cwd, env })[0].hook.command, "echo BBB");

  // Corrupt JSON must fail closed with ConfigError and never return stale cached entries.
  writeFileSync(settingsFile, "{broken");
  assert.throws(() => loadHooks({ cwd, env }), ConfigError);

  // Deleted settings file returns empty list cleanly.
  unlinkSync(settingsFile);
  assert.deepEqual(loadHooks({ cwd, env }), []);

  // Trust cache: backdated trust store -> trusted -> revoked -> deleted.
  mkdirSync(path.dirname(projectSettings), { recursive: true });
  writeFileSync(
    projectSettings,
    JSON.stringify({ hooks: { PostToolUse: [{ hooks: [{ type: "command", command: "echo proj" }] }] } }),
  );
  utimesSync(projectSettings, past, past);

  writeFileSync(trustFile, JSON.stringify({ projects: { [cwd]: { hasTrustDialogAccepted: true } } }));
  utimesSync(trustFile, past, past);
  assert.equal(isProjectDirTrusted(cwd, { env, home }), true);
  assert.equal(loadEventHooks("PostToolUse", { cwd, env, requireProjectTrust: true }).length, 1);

  // Revoke trust -> must immediately block project hooks.
  writeFileSync(trustFile, JSON.stringify({ projects: { [cwd]: { hasTrustDialogAccepted: false } } }));
  assert.equal(isProjectDirTrusted(cwd, { env, home }), false);
  assert.equal(loadEventHooks("PostToolUse", { cwd, env, requireProjectTrust: true }).length, 0);

  // Delete trust store -> fails closed.
  unlinkSync(trustFile);
  assert.equal(isProjectDirTrusted(cwd, { env, home }), false);
});
