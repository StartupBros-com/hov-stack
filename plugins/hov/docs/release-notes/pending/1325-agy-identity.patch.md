## Highlights

- A Claude Code session that hov-router sends to Antigravity now gets its own hov address, not the shared shell one, so replies to its mail come back to it.

## Details

On the Antigravity route, the session's commands run inside Antigravity. hov-router's agy-adapter keeps one Antigravity process per project folder, shared by every session in that folder, so no Claude Code session id reaches those commands. Earlier versions answered `hov whoami` there with `shell (fallback)`, the same address for every routed session.

hov now reads the conversation ids Antigravity gives each command. It looks each one up in the adapter's `sessions.json`, which records the Claude Code session each conversation serves. A command run by an Antigravity subagent is matched through its root conversation.

- hov uses the adapter's records only when `HOV_AGY_ADAPTER=1` is set, and the adapter sets it for every process it starts.
- If the records name no session for the conversation, or more than one, or cannot be read, hov answers `shell (fallback)` as before. It never guesses.
- `CLAUDE_CODE_SESSION_ID` and `HOV_SESSION_ID` still come first when either is set.
- The records are read from `$XDG_STATE_HOME/hov-router/agy-adapter` (default `~/.local/state/hov-router/agy-adapter`). If you start the adapter with `--state-dir`, set `HOV_AGY_ADAPTER_STATE_DIR` to the same folder.
