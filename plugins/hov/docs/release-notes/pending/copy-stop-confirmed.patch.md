## Highlights

- If restarting a session starts a second copy, hov says the copy was stopped only when Claude Code confirms it, and otherwise tells you how to stop it yourself.

## Details

`hov send` restarts a finished session. If Claude Code starts a copy under a new id instead, hov stops that copy. It used to report the copy as stopped even when `claude stop` refused, timed out or could not be run, which left a second session running unseen. The `restart-copy` line in `hov.log` now carries `stopped=yes` or `stopped=no`.
