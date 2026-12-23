## Highlights

- Tokens that follow an escaped newline, a percent escape or a colour code are now redacted, both when a failure is captured and when it is listed.
- A password or `Authorization` value followed by an escaped newline and another header now hides that header's value too. Before, it could stay readable.
- `papercut show` redacts stored text again before printing it, so a token saved by an earlier version no longer appears.

## Upgrade

Records saved before this release keep their original text on disk, under `~/.claude/papercuts/` unless you moved the store. If a token was printed, revoke it, then delete the lines that hold it.
