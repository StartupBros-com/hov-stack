// Shared Claude Code per-project MEMORY.md loader for omp main sessions (plan U8, R14).
// Plain JavaScript in a .ts file: node and bun load it.
//
// Reads ~/.claude/projects/<project-slug>/memory/MEMORY.md (resolving git worktrees to their
// owning checkout when the worktree folder has no memory directory of its own) and appends it
// to event.systemPrompt in before_agent_start so omp and Claude Code share one project memory.
// Subagents skip this module (matching AGENTS.md / lean-reader's omitClaudeMd).

import { existsSync, readFileSync, realpathSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const MAX_LINES = 200;
const MAX_BYTES = 32 * 1024;

/** Claude Code's project folder slug: every non-alphanumeric character becomes `-`. */
export function projectSlug(dir) {
  let resolved;
  try {
    resolved = realpathSync(dir);
  } catch {
    resolved = path.resolve(dir);
  }
  return resolved.replace(/[^A-Za-z0-9]/g, "-");
}

/**
 * Walk upward from `cwd` to find the owning git repository root.
 * For linked worktrees (`.git` is a file pointing to `.../.git/worktrees/<name>`), resolves
 * through `commondir` back to the primary checkout so worktrees inherit the repo's MEMORY.md.
 */
export function resolveGitCommonRoot(cwd) {
  let dir;
  try {
    dir = realpathSync(cwd);
  } catch {
    dir = path.resolve(cwd);
  }
  while (true) {
    const dotGit = path.join(dir, ".git");
    if (existsSync(dotGit)) {
      try {
        const st = statSync(dotGit);
        if (st.isDirectory()) return dir;
        if (st.isFile()) {
          const text = readFileSync(dotGit, "utf8");
          const match = text.match(/^gitdir:\s*(.+)$/m);
          if (match) {
            const gitDir = path.resolve(dir, match[1].trim());
            const commonFile = path.join(gitDir, "commondir");
            if (existsSync(commonFile)) {
              const commonDir = path.resolve(gitDir, readFileSync(commonFile, "utf8").trim());
              return path.dirname(commonDir);
            }
            return dir;
          }
        }
      } catch {
        return dir;
      }
    }
    const parent = path.dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

/**
 * Locate and read Claude Code's MEMORY.md for `cwd` (capped at 200 lines / 32 KiB).
 * Returns `{ memoryDir, indexPath, content, truncated }` or null when absent/empty.
 */
export function findProjectMemory(cwd, { env = process.env, home = os.homedir() } = {}) {
  const claudeDir = env.CLAUDE_CONFIG_DIR || path.join(home, ".claude");
  const projectsRoot = path.join(claudeDir, "projects");
  const candidates = [cwd];
  const commonRoot = resolveGitCommonRoot(cwd);
  if (commonRoot && path.resolve(commonRoot) !== path.resolve(cwd)) candidates.push(commonRoot);

  for (const candidate of candidates) {
    const memoryDir = path.join(projectsRoot, projectSlug(candidate), "memory");
    const indexPath = path.join(memoryDir, "MEMORY.md");
    if (!existsSync(indexPath)) continue;
    let raw;
    try {
      raw = readFileSync(indexPath, "utf8");
    } catch {
      continue;
    }
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const lines = trimmed.split(/\r?\n/);
    let truncated = false;
    let body = trimmed;
    if (lines.length > MAX_LINES) {
      body = lines.slice(0, MAX_LINES).join("\n");
      truncated = true;
    }
    if (body.length > MAX_BYTES) {
      body = body.slice(0, MAX_BYTES);
      truncated = true;
    }
    return { memoryDir, indexPath, content: body, truncated };
  }
  return null;
}

/** Format the project-memory block appended to the main agent's system prompt. */
export function buildMemoryBlock(mem) {
  const note = mem.truncated ? "\n\n[Truncated at 200 lines / 32 KiB — read individual files in this directory for details.]" : "";
  return [
    `<project-memory dir="${mem.memoryDir}">`,
    `Shared Claude Code project memory index (${mem.indexPath}). Read linked topic files on demand when relevant:`,
    "",
    mem.content + note,
    "</project-memory>",
  ].join("\n");
}

export default function memory(pi) {
  pi.on("before_agent_start", (event, ctx) => {
    if (ctx && ctx.agent && ctx.agent.kind === "sub") return undefined;
    if (event && event.reason === "revive") return undefined;
    const cwd = (ctx && ctx.cwd) || process.cwd();
    const mem = findProjectMemory(cwd);
    if (!mem) return undefined;
    const base = typeof event.systemPrompt === "string" ? event.systemPrompt : "";
    const block = buildMemoryBlock(mem);
    return { systemPrompt: base ? `${base}\n\n${block}` : block };
  });
}
