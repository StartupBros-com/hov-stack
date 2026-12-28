## Highlights

- In Antigravity CLI, hov-guard can now approve the commands it has nothing against, so agy stops asking you about them.

## Details

It is off when you install the plugin by hand. To turn it on: `mkdir -p ~/.local/share/hov-guard && echo on > ~/.local/share/hov-guard/agy-approve`. `./setup` of the whole harness turns it on the first time it puts the plugin in agy, and says so.

It approves a command that it could read in full and doesn't refuse. That includes your tests and other programs, and it can't see everything those do: a test script can still overwrite a file. Where it couldn't read a command, or where the command runs code that isn't written in it, such as a download piped into a shell, or while its program is still being downloaded, agy asks as before. Your own permission rules in agy still count, and a `toolPermission` in agy's settings decides instead of hov-guard. When you turn the plugin off, agy asks again at once, since nothing in its settings was changed.

To turn it off: `echo off > ~/.local/share/hov-guard/agy-approve`.

In agy, hov-guard now also judges a command in the folder that agy runs it in, when that isn't the agent's own. And in every agent, a command inside more than six layers of `bash -c` counts as one it could not read, so it is refused if it holds something like `find -delete`.
