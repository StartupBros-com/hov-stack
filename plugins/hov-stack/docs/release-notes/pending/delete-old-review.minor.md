## Highlights

- The `/review-adversarial-first` command is gone, with its workflow. Use `/ce-code-review`.

## Upgrade

`./setup --update` is enough. If `~/.claude/skills/review-adversarial-first` is left behind as a broken link, delete it (`skills-localize.sh apply` also does).

## Details

- The scripts only that command used (round records and pre-fix test runs) and the retired work dispatcher's run ledger and cost lookup are removed.
- `claude-loop.sh` no longer takes `--use-worktree` and `--run-id`. Run by hand without them, it behaves as before.
- omp's `/workflow` command stays. The stack no longer ships a workflow for it to run.
