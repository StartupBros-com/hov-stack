// Test plumbing shared by the omp extension suites. They run under `node --test` (CI) and
// `bun test` (omp's own runtime); this picks the runner and gives both the same test().
// Plain JavaScript in a .ts file.

import { mkdirSync, mkdtempSync, readFileSync, realpathSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const runner = typeof Bun !== "undefined" ? await import("bun:test") : await import("node:test");

/** test(name, fn, timeoutMs): one case, on whichever runner loaded this file. */
export function test(name, fn, ms = 60000) {
  if (typeof Bun !== "undefined") return runner.test(name, fn, ms);
  return runner.test(name, { timeout: ms }, fn);
}

export const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

/** The PreToolUse hooks hov-stack ships in its settings.json template, as Claude Code gets them. */
export function shippedPreToolUse() {
  return JSON.parse(readFileSync(path.join(REPO, "settings.json"), "utf8")).hooks.PreToolUse;
}

/** The deny rules hov-stack ships in its settings.json template. */
export function shippedDeny() {
  return JSON.parse(readFileSync(path.join(REPO, "settings.json"), "utf8")).permissions.deny;
}

/**
 * A scratch HOME laid out as ./setup leaves one: ~/.claude/hooks is this checkout's hooks/,
 * ~/.claude/settings.json holds `settings` (default: the shipped PreToolUse hooks and deny
 * list), ~/.local/bin/dcg is DCG_BIN when set. Managed settings point at an empty folder so the
 * host's /etc/claude-code stays out. Returns { home, cwd, env }.
 */
export function scratchHome(settings) {
  const base = realpathSync(process.env.OMP_TEST_TMP || os.tmpdir());
  const home = mkdtempSync(path.join(base, "omp-guard-"));
  mkdirSync(path.join(home, ".claude"), { recursive: true });
  symlinkSync(path.join(REPO, "hooks"), path.join(home, ".claude", "hooks"));
  const body = settings ?? { hooks: { PreToolUse: shippedPreToolUse() }, permissions: { deny: shippedDeny() } };
  writeFileSync(path.join(home, ".claude", "settings.json"), JSON.stringify(body, null, 2));
  if (process.env.DCG_BIN) {
    mkdirSync(path.join(home, ".local", "bin"), { recursive: true });
    symlinkSync(process.env.DCG_BIN, path.join(home, ".local", "bin", "dcg"));
  }
  const managed = path.join(home, "managed");
  mkdirSync(managed);
  const cwd = path.join(home, "work");
  mkdirSync(cwd);
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    TMPDIR: process.env.TMPDIR || "/tmp",
    CLAUDE_HOOK_MANAGED_SETTINGS_DIR: managed,
    HOV_OMP_HOOK_DIRS: "",
  };
  return { home, cwd, env };
}

/** A tool_call event as omp's ExtensionRunner emits it. */
export function event(toolName, input, id = "call-1") {
  return { type: "tool_call", toolName, toolCallId: id, input };
}

/** A handler ctx for a main-agent turn with no screen. */
export function ctxFor(cwd, extra = {}) {
  return {
    cwd,
    hasUI: false,
    agent: { kind: "main", id: "0-Main", name: "main", depth: 0 },
    sessionManager: { getSessionId: () => "omp-test-session", getSessionFile: () => undefined },
    ...extra,
  };
}
