## Highlights

- Full harness installs: the global rules in `CLAUDE.md` go from 16 KB to 3 KB. They say what done means, when to stop and ask, how a change reaches main, and how not to lose work. The detail moved to `HARNESS.md`, which an agent opens when it needs it.
- On the same planted situations the short rules were followed as often as the long ones, and small tasks cost about a third less.

## Upgrade

Update the `hov-stack` plugin and restart Claude Code. Full harness installs run `./setup --update`. If you relied on a line that is gone, put it in your own overlay's `CLAUDE.md`, which every session loads after this one.

## Details

- Gone from the always-loaded text: the response-shape rules, the worktree command shapes, the model and fan-out tables, peer-message etiquette, and rules that current models follow without being told.
- The four `ALLOW_*` escapes of the git guard are no longer listed in the rules. Each refusal names the one that clears it, and a test holds that.
- One fresh `/ce-code-review` reader still takes the whole diff before a pull request that changes behaviour is pushed. Work with no pull request needs no reviewer.
- `HARNESS.md` now links the documents that only the old rules file pointed to.
