## Highlights

- Published results can no longer lose their verdict. The command that rebuilt a report from its trials dropped it without a word, and it is gone.

## Upgrade

- `tune.py report` is removed. Each run already writes its own `report.json` and `report.md`, so read those. `tune.py verify <run-id>` still checks whether a run's inputs have changed.
