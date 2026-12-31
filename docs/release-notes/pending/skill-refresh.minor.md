## Highlights

- A long-running chat now learns when a skill it loaded earlier has changed. After a compaction, Claude Code can replay the text a chat first loaded, days old or not; a new hook gives the chat the lines that have changed since.

## Details

`hooks/PostToolUse/skill-refresh.js` runs on each Skill call, and `hooks/SessionStart/compact-skills.js` after each compaction. They say nothing when the text is current. When much has changed, or a newer version of the skill's plugin is installed, they give the path of the current file instead of the lines. `./setup` registers both.
