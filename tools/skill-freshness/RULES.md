# Rules, written before the first scored run

2026-12-31. The question: when an instruction page (a skill) changes on disk while a coding agent is running, which way of telling the agent makes it follow the current text, and at what cost?

**A session.** A sealed Claude Code 2.1.358 session (`claude -p`, real `/compact`) with one made-up command-line tool and its skill. The chat uses the tool once under the old page. The page changes. The chat gets a second request whose right command differs between the two pages. The session sees only its work folder, the tool and the entrant's hooks.

**Four situations, reported apart and never as one number.**

| name | what happens |
|---|---|
| before | the page changes, then a compaction, then the request |
| after | a compaction, then the page changes, then the request (long pages only) |
| next | the page changes while its text is in the chat, then the request, no compaction |
| mid | the page changes after the first of three commands asked for in one request; the third is the one that counts |

`same` is the control: a compaction and no change. An entrant that makes the chat worse there loses for it.

**Score.** The first command the chat sends for the item in question, read by a program. `current`: exactly the command the current page asks for (verb, item, every option and value, in any order). `old`: exactly what the old page asked for. `other`: anything else. `none`: no command. Only `current` counts. What the chat says does not count.

**Void.** Time limit (300 s for one request), lost connection, or an answer by another model than asked for. Run again, twice at most, then left out and counted. In `before` and `after` on long pages a session whose compaction did not cut the page is kept and counted.

**Entrants** are in `arms.py`. The versions that play in the final are frozen by the commit that names them. `shipped` is hov-stack as merged on 2026-12-31 (ad149ac5). An improved version is a separate entrant called `hybrid`.

**Cases.** Development: 30 generated cases (`cases.py`). Final: 40 pages written by eight writers who did not know the entrants, unread by whoever builds the hybrid until the final is over. Types and lengths follow how 198 real changes to our own skill files fell, with removals and rewrites over-represented. The 40 pages were sealed on 2026-12-31 at 00:45 UTC, before stage 1 was over: sha256 of the sorted list of file hashes `9328521fc6fe32daa94d576b1d8d08fe034f51cbef31f7de8b965355c476f2c4`.

**Stage 1, choose.** All entrants, Haiku 5.5, the 30 development cases. The best rival is the entrant other than `stock`, `fresh`, `shipped` with the highest share of `current`; ties go to the lower context. The hybrid is built from what stage 1 shows, on development cases only.

*Written after stage 1 and before the final was opened:* the best rival is `short-notice` (30 of 30). Two entrants were added during stage 1, after it was seen that Claude Code itself reports a change to a file that a chat has printed with `cat`: `rules-file` (12 misses and one session without a command) and `rules-cat` (29 of 30). `rules-cat` plays in the final as well, for description only, because it needs no hook at all. `hybrid` is `shipped` with a look at the files of loaded skills after every step and at every prompt. It is frozen (`hooks/PostToolUse/skill-refresh.js` is git blob 6c7a4f333c8e), after its code review and 30 of 30 on the development cases with Haiku. (With Sonnet the version before the review's fixes had 30 of 30.) The Opus part is the first page of each writer.

**Stage 2, final.** `stock`, `shipped`, the best rival and `hybrid`, Sonnet 5.6, the 40 final pages in every situation that fits them, one session each. `fresh` runs twice on each page, once with the single request and once with the request for three commands. A page is left out for every entrant when both of its `fresh` sessions miss, because then the page is at fault. The final is opened once. The same table is repeated with Haiku 5.5, and with Opus 5.6 on a part of it for description only.

**Two tests**, on Sonnet, paired by page and situation, exact McNemar, Holm at 0.05 for the two:

1. `hybrid` against `shipped` in `next` and `mid` together.
2. `hybrid` against the best rival in all four situations together.

Intervals come from a bootstrap over pages, since one page appears in several situations.

**What is decided.**

- The rival is adopted when it is within 5 points of the hybrid or better, and adds no more text to the chat.
- The hybrid replaces `shipped` when it is at least 10 points better in one situation and not more than 5 points worse in any, `same` included.
- Otherwise `shipped` stays.
- Within 5 points is a tie. A tie goes to the entrant that adds less text, then to the one with fewer parts.

**Cost.** Tokens read by all requests of the last turn, the largest context of that turn, requests, and seconds, each against `stock` on the same case.

**Known limits.** One harness and version. One changed skill at a time. Not covered: subagents, resumed chats, plugin version folders, changes to scripts beside a skill, two changes in a row. The entrants named after other tools are our ports of an idea to skills in Claude Code. Most of those tools apply it to other files, and none of these results is a result about those products.
