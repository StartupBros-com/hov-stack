## Highlights

- git-guard no longer stalls on odd shell commands. Some git commands under 200 characters took over 5 seconds to check.

## Details

The guard searched a command again from every place in it, and tried every way to read its options. Each search now goes through it once. A check that runs past its 15 seconds gets the command refused, whatever it is; before Claude Code 2.1.295 the command ran unchecked. What the guard blocks and lets through is the same: old and new were compared on more than 400,000 commands.
