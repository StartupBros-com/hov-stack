// hov-guard in omp, which has extensions where Claude Code has hooks. This one hands run.sh
// each command as Claude Code would, before it runs and after, and applies the answer.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("run.sh", import.meta.url));
const data = join(process.env.XDG_DATA_HOME || join(homedir(), ".local/share"), "hov-guard");
const processor = { x64: "amd64", arm64: "arm64" }[process.arch];
// What a script calls is checked too: rm, git, terraform and the like are looked up here first.
const standIns = join(data, "sessions", `shared-${process.platform}-${processor}`, "bin");

function ask(mode, event) {
  return new Promise(done => {
    const env = { ...process.env, CLAUDE_PLUGIN_DATA: data, HOV_GUARD_AGENT: "omp" };
    delete env.PLUGIN_DATA;
    const child = spawn("sh", [script, mode], { env });
    let out = "";
    let err = "";
    child.stdout.on("data", text => (out += text));
    child.stderr.on("data", text => (err += text));
    child.stdin.on("error", () => {});
    child.on("error", error => done({ failed: String(error) }));
    child.on("close", code => {
      if (code !== 0) return done({ failed: err.trim() || `its check ended with status ${code}` });
      try {
        done(out.trim() ? JSON.parse(out) : {});
      } catch {
        done({ failed: "its answer could not be read" });
      }
    });
    child.stdin.end(JSON.stringify({ ...event, harness: "omp" }));
  });
}

// A cell of Python or JavaScript is read as the command that would run it. A cell can also be
// one line for omp itself: %load <file> runs that file, and %bun <words> runs bun.
function asCommand({ language, code }, cwd) {
  let text = String(code ?? "");
  const [, magic, rest] = /^%(load|bun)[ \t]+([^\r\n]+)$/.exec(text.trim()) ?? [];
  if (magic === "bun" && language !== "py") return `bun ${rest}`;
  if (magic === "load") {
    const path = rest.trim().replace(/^(["'])(.*)\1$/, "$2").replace(/^file:\/\//, "").replace(/^~(?=\/)/, homedir());
    try {
      text = readFileSync(resolve(cwd, path), "utf8");
    } catch {
      // omp cannot read it either, or fetches it
    }
  }
  return `${language === "py" ? "python3 -c" : "node -e"} '${text.replaceAll("'", `'\\''`)}'`;
}

// The files an edit names: its path, or the [path#tag] lines of its patch.
function edited({ input, details }) {
  const patch = [input.input, input._input].filter(text => typeof text === "string").join("\n");
  const named = [...patch.matchAll(/^\[([^\]\n]+?)(?:#[0-9A-Fa-f]{4})?\]\s*$/gm)].map(line => line[1]);
  return [...new Set([details?.resolvedPath, input.path, ...named].filter(path => typeof path === "string"))];
}

export default function (pi) {
  if (process.env.HOV_GUARD_RM !== "off" && processor) {
    process.env.PATH = [standIns, ...(process.env.PATH || "").split(delimiter).filter(dir => dir !== standIns)].join(delimiter);
    process.env.PI_DISABLE_RM_BUILTIN = "1"; // omp's shell has an rm of its own, ahead of PATH
  }

  const about = ctx => ({
    session_id: ctx.sessionManager.getSessionId(),
    agent_id: ctx.agent?.kind === "sub" ? ctx.agent.id : undefined,
    cwd: ctx.cwd,
  });
  const command = (event, ctx) =>
    event.toolName === "bash"
      ? { command: event.input.command, run_in_background: Boolean(event.input.name) }
      : { command: asCommand(event.input, ctx.cwd) };
  const runs = event => event.toolName === "bash" || event.toolName === "eval";

  pi.on("session_start", (event, ctx) => {
    // Not waited for: the first session after an install downloads the program.
    ask("--session-start", { hook_event_name: "SessionStart", ...about(ctx) }).then(({ failed, systemMessage }) => {
      if (failed || systemMessage) ctx.ui?.notify?.(systemMessage || `hov-guard: ${failed}`, "warning");
    });
  });

  pi.on("tool_call", async (event, ctx) => {
    if (!runs(event)) return;
    const answer = await ask("--hook", { hook_event_name: "PreToolUse", tool_name: "Bash", tool_input: command(event, ctx), ...about(ctx) });
    if (answer.failed) return { block: true, reason: `hov-guard could not check this command: ${answer.failed}` };
    const said = answer.hookSpecificOutput ?? {};
    if (said.permissionDecision === "deny") return { block: true, reason: said.permissionDecisionReason };
    if (said.updatedInput && event.toolName === "bash") return { input: { ...event.input, ...said.updatedInput } };
    if (said.additionalContext) return { additionalContext: said.additionalContext };
  });

  pi.on("tool_result", async (event, ctx) => {
    const after = { hook_event_name: "PostToolUse", ...about(ctx) };
    if (runs(event)) {
      const text = (event.content ?? []).map(part => part.text ?? "").join("\n");
      const answer = await ask("--after", { ...after, tool_name: "Bash", tool_input: command(event, ctx), tool_response: text });
      const told = answer.hookSpecificOutput?.additionalContext;
      return told ? { additionalContext: told } : undefined;
    }
    if (event.isError || (event.toolName !== "write" && event.toolName !== "edit")) return;
    for (const path of edited(event)) {
      await ask("--after", { ...after, tool_name: "Write", tool_input: { file_path: resolve(ctx.cwd, path) } });
    }
  });
}
