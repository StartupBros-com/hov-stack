# hov-stack rules for omp

~/.omp/agent/AGENTS.md links here (./setup). The rules below are the files Claude Code loads on
this host, imported in place, so omp and Claude Code read the same text. A file a host lacks
(the private overlay's rules, for one) stays an unexpanded import line.

@~/.claude/CLAUDE.md
@~/.claude/rules/hov-stack-overlay.md
@~/.claude/rules/hov-stack-tools.md

## Claude Code names in these rules

The rules name Claude Code tools. In omp they mean these:

| Claude Code | omp |
|---|---|
| Bash, Monitor | `bash` (a long-running service: `bash` with `name` and `ready`) |
| Read, LS, WebFetch | `read` (it reads files, directories and URLs) |
| Edit, MultiEdit, NotebookEdit | `edit` |
| Write | `write` |
| Glob, Grep | `glob`, `grep` |
| Agent, Task | `task` |
| WebSearch | `web_search` |
| TodoWrite | `todo` |
| AskUserQuestion | `ask` |
| Skill | the skill list in the system prompt; read the skill's `SKILL.md` |
| SendMessage, ListAgents | the hov MCP server (`send`, `inbox`, `ls`), or the `hov` command |
| EnterWorktree | `~/.claude/scripts/wt-new.sh <repo> <slug>`, then work in that folder |
| Workflow | not in omp yet; run the stages as `task` subagents |
| ScheduleWakeup, CronCreate | not in omp yet; say what you would schedule and when |

Every Claude Code PreToolUse hook on this host also runs on omp's matching tool calls
(omp/extension/modules/10-guards.ts). A block reason that names a Claude Code tool means the omp
tool in this table.

Non-blocking Claude Code hooks (PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart,
PreCompact, Stop) run through `omp/extension/modules/20-hooks.ts`.

## Shared project memory

Main sessions load Claude Code's per-project `MEMORY.md` index from
`~/.claude/projects/<project-slug>/memory/` (resolving git worktrees to the owning checkout) via
`omp/extension/modules/40-memory.ts`. When persisting a durable project memory from omp, write a
Markdown note with YAML frontmatter (`name`, `description`, `type`) in that same `memory/` folder
and add a one-line link in `MEMORY.md` so both Claude Code and omp sessions see it.
