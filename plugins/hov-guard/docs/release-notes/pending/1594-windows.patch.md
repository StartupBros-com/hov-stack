## Highlights

- It now runs in Claude Code on Windows itself, not only in WSL. It checks the Bash tool and the PowerShell tool there, and needs Git for Windows.
- A cloud tool that an agent installs in the middle of a session is guarded from its next command on. Before, a script could call it unchecked until the next session.
- A terraform destroy in a folder that only a variable names is refused when it is typed.

## Details

- On Windows, deletes of a home folder, a project, a disk or a cloud resource are refused as they are on Linux and macOS, also when a script in Git Bash runs them. Small files Git does not hold are copied to `C:\ProgramData\hov-guard-<id>`, which only your account and the machine's administrators can open.
- We tried it there with the engine that Claude Desktop starts, version 2.1.286 of Claude Code. Codex, omp and Antigravity CLI were not tried on Windows. If you guard those with DCG there, keep it for them.
- PowerShell is read less closely than Bash: a delete whose folder is only a variable goes through, and so does one inside a `.ps1` script. The README lists the limits.
- Without Git for Windows the hooks cannot run and nothing is checked.
- The hook that starts a session writes its line only to that session's own file. When `CLAUDE_ENV_FILE` named a file that all sessions share, and something other than Claude Code started the hook, every session got that line.
