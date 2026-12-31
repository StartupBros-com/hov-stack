## Highlights

- A long-running chat now learns when a skill it loaded earlier has changed. Claude Code does not say so when a skill changes while a chat is using it, and after a compaction it can replay the text that the chat first loaded, days old or not. New hooks give the chat the lines that have changed: at its next step, at your next prompt, or with the old text.

## Details

`hooks/PostToolUse/skill-watch.js` runs after each tool call and `hooks/UserPromptSubmit/skill-watch-prompt.js` at each prompt; both cost about 5 ms unless a loaded skill's file is newer than the last look. `hooks/PostToolUse/skill-refresh.js` runs on each Skill call, and `hooks/SessionStart/compact-skills.js` after each compaction. They say nothing when the text is current. When much has changed they give the path of the current file instead of the lines. `./setup` registers them.

`tools/skill-freshness` is the benchmark that this was chosen by: sealed Claude Code sessions in which a skill changes at four different moments, and twelve ways of telling the chat, most of them after other tools.
