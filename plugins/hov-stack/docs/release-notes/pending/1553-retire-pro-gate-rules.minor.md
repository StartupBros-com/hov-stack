## Highlights

- The Pro Gate rules are gone. Setup no longer tells Claude that a pull request needs a Gemini review before it lands.
- Full harness installs: the landing script merges on green CI and no longer looks for a Pro review.

## Upgrade

Update the `hov-stack` plugin, rerun `/hov-setup` so `~/.claude/rules/hov-stack-tools.md` drops the old rules, and restart Claude Code. Full harness installs can run `./setup --update`.

## Details

- The review ran through the Gemini web page, which sometimes returned a refusal instead of a review and left finished pull requests waiting. The rule is retired, and nothing replaces it.
- `/hov-setup` no longer writes the Pro Gate lines, or the line about landing with `pr-land.sh --pro`.
- `pr-land.sh` accepts `--pro`, `--pro-fixed` and `--review-team` and ignores them with a note, so a session that still holds the old rules can land its pull request. `--review-only`, the advisory review by a second model, is gone and prints the usage line.
- `pr-land.sh` never checked for the fresh `/ce-code-review` read, and it still doesn't. That read is a rule in `CLAUDE.md` for the session that writes the change.
