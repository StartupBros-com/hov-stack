## Highlights

- In Antigravity CLI, hov-guard can now approve the commands it has checked, so agy stops asking you about them.

## Details

It is off when you install the plugin by hand. To turn it on: `mkdir -p ~/.local/share/hov-guard && echo on > ~/.local/share/hov-guard/agy-approve`. `./setup` of the whole harness turns it on the first time it puts the plugin in agy, and says so.

Only a command that hov-guard's program has checked and lets through is approved. While that program is still being downloaded, agy asks as before. Your own permission rules in agy still count, and a `toolPermission` in agy's settings decides instead of hov-guard. When you turn the plugin off, agy asks again at once, since nothing in its settings was changed.

To turn it off: `echo off > ~/.local/share/hov-guard/agy-approve`.
