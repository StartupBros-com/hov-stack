## Highlights

- token-eater now merges a pull request itself only if your instructions, or the repo's, say Claude merges its own. Otherwise it leaves the pull request open for you.

## Details

The skill told the session to follow the repo's merge rules, but not what to do when there are none. In test runs with no such rule, some sessions merged anyway. To let token-eater keep merging its own green pull requests, say so in your `CLAUDE.md` or the repo's, for example: "Merge your own pull requests once CI is green."

The README now also says that `preview` spends credit, because the scouts have already run when it stops.
