## Highlights

- `set -e` now works in Claude Code's Bash tool. Claude Code runs each command inside a list where bash ignores it, so `set -euo pipefail; false; echo done` printed `done` and reported success. A command that asks for `set -e` now stops at the step that failed, returns that step's exit code and names the step.
- The working rules now tell an agent how to treat a stop rule that another agent wrote: measure again before obeying it, unless it quotes you or a host's rule, or protects money, accounts, security, shared machines or others' work.

## Details

The fix is at the end of `claude-env.sh`, which each Bash call already reads, background commands included. A command that does not ask for `set -e` runs as before. `HOV_STACK_ERREXIT=off` turns it off. It can go once anthropics/claude-code#90611 is fixed.

The rule is two sentences in `CLAUDE.md`. They were chosen by replaying the moment a contest chat quit on its launcher's "kill test": 0 of 4 runs went on with the old text. With the new text 2 of 4 did, and 7 of 8 when the chat also had a contest skill that says the same.
