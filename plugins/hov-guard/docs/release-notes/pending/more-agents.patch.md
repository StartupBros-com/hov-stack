## Highlights

- hov-guard now works in Codex, Antigravity CLI (`agy`) and Oh My Pi (`omp`) too, on Linux and macOS. Each installs it with its own plugin command.
- It stops a deleted home folder in those agents whether the agent types the delete, writes it in Python or JavaScript, or runs a script that does it.

## Details

- **Codex:** `codex plugin marketplace add StartupBros-com/hov-stack`, then `codex plugin add hov-guard@hov`. Codex runs a plugin's hooks only after you approve them, so open `/hooks` once and approve hov-guard's.
- **Oh My Pi:** `omp plugin marketplace add StartupBros-com/hov-stack`, then `omp plugin install hov-guard@hov`.
- **Antigravity CLI:** `agy plugin install https://github.com/StartupBros-com/hov-stack/tree/main/plugins/hov-guard`.
- In Codex and `agy`, a command that starts a script gets one extra first line, so that `rm`, `git` and the cloud tools the script calls are checked as well. You see the line in the agent's output. If you wrote Codex `allow` rules, the README has the two lines that keep them working.
- Files that Codex deletes or overwrites with a patch are covered like those a command deletes: a small file git doesn't hold is copied first, and the agent is told how to restore it.
- In every agent, Claude Code included, a path joined in code is now read: `Path.home() / "projects"`, `os.path.join(...)` and Node's `path.join(...)`.
- Windows is not supported yet, and neither are Cursor, Copilot and Gemini CLI.
