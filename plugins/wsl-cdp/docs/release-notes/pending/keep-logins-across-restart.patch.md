## Highlights

- Logins now survive a browser or Windows restart on sites that sign you in with a cookie that has no expiry date. Before, each restart signed the agent browser out of them.

## Upgrade

Nothing to do. The next `wsl-cdp up` that starts the browser uses the new launch switches; a browser that is already open keeps its logins through its next restart, as long as `up` is what starts it again.

## Details

- `up` now launches with `--restore-last-session`, and with Brave's `BraveCleanupSessionCookiesOnSessionRestore` feature off, because Brave deletes those cookies even when it reopens the last session.
- Chrome and Edge now reopen the last tabs after a restart, as Brave already did. A reopened tab that loads has no record, so `wsl-cdp` never closes it automatically. One the browser leaves unloaded can keep the record of the tab it was, and then closes under the usual rules.
