## Highlights

- The gsc command now warns when its row limit cut the results. Before, a query stopped at 100 rows and looked complete.

## Upgrade

Update the `hov-stack` plugin and restart Claude Code. Full harness installs run `./setup --update`. The warning goes to stderr, so `--json` output is unchanged.

## Details

- The warning appears only when Google had at least one more row than `--limit`. At Google's maximum of 25,000 rows, a full page warns that there may be more.
