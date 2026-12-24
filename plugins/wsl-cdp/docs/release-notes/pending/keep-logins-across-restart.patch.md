## Highlights

- Logins now survive a browser or Windows restart on sites that sign you in with a cookie that has no expiry date. Before, each restart signed the agent browser out of them.

## Upgrade

Nothing to do. The next `wsl-cdp up` that starts the browser uses the new launch switches; a browser that is already open keeps its logins through its next restart, as long as `up` is what starts it again.

## Details

- `up` now launches with `--restore-last-session`, and with Brave's `BraveCleanupSessionCookiesOnSessionRestore` feature off, because Brave deletes those cookies even when it reopens the last session.
- Chrome and Edge now reopen the last tabs after a restart, as Brave already did. Reopened tabs have no record, so `wsl-cdp` never closes them automatically; `wsl-cdp tabs --long` lists them.
