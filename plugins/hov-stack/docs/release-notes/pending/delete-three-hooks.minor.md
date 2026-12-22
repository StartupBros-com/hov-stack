## Highlights

- Full harness installs: shape-rewrite, grep-cost-guard and the turn-end verify are gone. An overlay entry that turns one back on now does nothing.

## Upgrade

Full harness installs can run `./setup --update`. If your overlay `settings.json` registers `shape-rewrite.js`, `grep-cost-guard.js` or `verify-on-stop.js`, you can delete those entries.

If you use Antigravity, run `./setup --update` or `agy/sync.sh install` after updating. Until then, Antigravity can log a failed Stop hook at the end of each turn.

## Details

- The three script paths stay as no-ops, so a `settings.json` that still names one runs without an error.
- The `shape-rewrite` and `grep-cost-guard` subcommands of `hov-hooks` now do nothing.
- Antigravity no longer registers a turn-end verify.
