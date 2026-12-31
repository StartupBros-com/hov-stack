# skill-freshness

A benchmark: when a skill changes on disk while a Claude Code chat is running, which method makes the chat follow the current text? `RULES.md` was written before the first scored run.

- `run.py` runs entrants on cases, one sealed session each (`bwrap`, `session.py`). `arms.py` lists the entrants, and `arms/notice.py` is the hook that plays most of them.
- `cases.py` makes the development cases. `check.py` checks written ones.
