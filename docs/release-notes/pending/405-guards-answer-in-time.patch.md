## Highlights

- Shell commands clear their safety checks 2 to 10 ms sooner, and short odd ones no longer hold the git and CI-runner checks for over 5 seconds.

## Details

git-guard and runner-guard searched a command again from every place in it. Each search now goes through it once. whatsapp-guard got the same change for its wacli and discord-cli searches. `bash-all` now loads git-guard and whatsapp-guard only for a command they could have something to say about. A check that runs past its 30 seconds gets the command refused, whatever it is; before Claude Code 2.1.295 the command ran unchecked. What the three block, ask about and let through is the same: old and new were compared on more than 500,000 commands.
