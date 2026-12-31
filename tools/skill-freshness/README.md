# skill-freshness

A skill is a page of instructions that an agent loads into its chat. When the page changes on disk while the chat is running, the chat goes on with the old text. This benchmark asks which way of telling the chat makes it follow the current page, and at what cost.

Each session is a real, sealed Claude Code 2.1.358 chat with one made-up command-line tool and the skill for it. The chat uses the tool under the old page, the page changes, and the next request needs a different command than before. A program reads the first command that the chat sends. `RULES.md` was committed before the first scored run.

## Result, 2026-12-31

40 pages that nobody who built an entrant had read, Sonnet 5.6, one session for each page and situation. The numbers are chats that followed the current page.

| entrant | changed, then compaction | compaction, then changed | changed between requests | changed during one request | text added |
|---|---|---|---|---|---|
| stock Claude Code | 0/40 | 0/24 | 0/40 | 0/40 | |
| hov-stack before this work (`shipped`) | 40/40 | 23/24 | 0/40 | 0/40 | +627 |
| hov-stack now (`hybrid`) | 40/40 | 23/24 | 40/40 | 40/40 | -147 |
| `short-notice`, after opencode | 39/40 | 24/24 | 40/40 | 40/40 | +2,949 |
| `rules-cat`, no hook | 40/40 | 24/24 | 40/40 | 40/40 | +2,063 |

"Text added" is the mean difference in tokens between the largest context of the last turn and that of stock Claude Code on the same page.

- `hybrid` against `shipped`, page changed with no compaction between: 80 pairs, 80 won, 0 lost.
- `hybrid` against `short-notice`, all situations: 144 pairs, 1 won, 1 lost. A tie. By the rules a tie goes to the entrant that adds less text, so `hybrid` was adopted.
- Haiku 5.5 on the same pages gives the same picture (hybrid 143 of 144, short-notice 143, rules-cat 142, shipped 64, stock 0). So does a small run with Opus 5.6 on 8 of the pages (hybrid and short-notice 32 of 32, shipped 16, stock 0).
- In the control, where a compaction happens and the page does not change, stock and the three hooks got 40 of 40, and `hybrid` added 4 tokens.
- New chats got 80 of 80 (Sonnet) and 79 of 80 (Haiku), so the pages can be followed. No page was left out and no session was void.

## The very next command

Run after the final, on 12 of the generated pages with Haiku 5.5, and not part of the planned tests. The question was whether the note comes in time for the command right after the change.

| entrant | page changes while a command runs | page changes while the chat is writing its next command |
|---|---|---|
| `hybrid`, `short-notice`, `rules-cat` | 12/12 each | 0/12 each |
| stock | 0/12 | 0/12 |

So one command can still go out under the old rule. The note comes right after it. A hook could stop that only by refusing the command, and then each change to a skill would interrupt every chat that holds it, whatever that chat is doing. We left that out.

## What stage 1 showed

13 entrants on 30 generated pages, Haiku 5.5, and three more that were added on the way.

| entrant | right, of 30 | where it failed |
|---|---|---|
| `fresh`, a new chat for each request | 30 | |
| `short-notice` | 30 | |
| `hybrid` | 30 | |
| `rules-cat` | 29 | one chat asked back |
| `full-notice` | 27 | changed during one request |
| `every-turn` | 24 | changed during one request |
| `path-notice` | 21 | during one request, and some after a compaction |
| `dynamic` | 19 | after a compaction |
| `shipped`, `stub` | 18 | changed with no compaction |
| `rules-file` | 17 | changed with no compaction |
| `prime` | 15 | changed with no compaction, and some after one |
| `remind` | 14 | changed with no compaction, and some after one |
| `self-note` | 13 | in every situation |
| `reinject` | 12 | everything but a change before a compaction |
| `stock` | 0 | |

What worked was a check after every step and at every prompt that sends the changed lines. A check at each prompt misses a change in the middle of a long job. A reminder to read the file again helps only when it comes after the change.

**With no hook at all.** Claude Code tells a chat when a file changes that the chat has printed with `cat`: it did so in all 92 sessions of that kind that we looked at. It did not for a file that was read with the Read tool, in 12 of 12 sessions. So a skill can be a short pointer that tells the agent to `cat` the real rules beside it (`rules-cat`). These were `claude -p` sessions. In the interactive screen a quick check, not part of the runner, gave the notice and the right command in 6 of 6 chats with `cat`, and no notice with the Read tool or a plain skill.

## Where the ideas come from

The entrants are our ports of an idea to skills in Claude Code. Most of these tools use the idea for another kind of file, and none of the numbers above is a result about these products.

| entrant | after | what the port cannot copy, or changes |
|---|---|---|
| `short-notice` | [opencode](https://github.com/anomalyco/opencode/blob/83f72bb59a93b1645a97ec10059e51d55acc51b4/packages/core/src/instruction-discovery.ts), for AGENTS.md: a diff, or the page when that is shorter | it speaks as the system between model steps; a hook speaks after a tool call or at a prompt |
| `full-notice` | [OpenAI Codex](https://github.com/openai/codex/blob/cfbdbdcc4a6308425c91e70d30fca332f1bdd530/codex-rs/core/src/context/world_state/agents_md.rs), for AGENTS.md: the whole new text | Claude Code passes on 10,000 characters of one hook's text, so a long page arrives in parts |
| `reinject` | [superpowers](https://github.com/obra/superpowers/blob/522986dabe61efd8bee711a6ffe30df679cf6195/hooks/session-start), for its one bootstrap skill | it never does this for other skills |
| `prime` | [Beads](https://github.com/gastownhall/beads/blob/56f3431507ac18d9ffd90d69fa3ec5e217c5dd71/plugins/beads/skills/beads/adr/0001-bd-prime-as-source-of-truth.md): the tool prints its own rules | |
| `stub` | [agent-browser](https://github.com/vercel-labs/agent-browser/blob/e8d8cd2531f4b945c2d442b23cdadad7f80d3b80/skills/agent-browser/SKILL.md): the skill points to a command that prints the rules | its rules change with a new version of the tool, not in the middle of a chat |
| `every-turn` | [Aider](https://github.com/Aider-AI/aider/blob/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/coders/base_prompts.py), for files in the chat | it replaces the old copy; a hook can only add a new one |
| `path-notice` | [a personal hook](https://github.com/arssher/conf/blob/ab3f1825913e4d9eab602a6a8c09c28daa3a896f/private_dot_claude/hooks/instructions-changed.sh), in our own words | |
| `self-note` | a line in the skill itself, as in [tlc-spec-driven](https://github.com/tech-leads-club/agent-skills) and [oh-my-claudecode](https://github.com/Yeachan-Heo/oh-my-claudecode) | |
| `dynamic` | Claude Code's own `` !`command` `` in a skill | |
| `fresh` | a new chat for each task, as Geoffrey Huntley and Dex Horthy advise | |

## What this does not show

- One harness, one version, one changed skill at a time. Not tried: subagents, resumed chats, plugin updates, changes to a script beside a skill, two changes in a row.
- The chats are short. A chat that has worked for hours may treat a note differently.
- The changes are small, most of them one rule, like most edits to our own skills. After a very large change `hybrid` gives the path of the file instead of the lines, and that was not scored apart.
- The one page that Sonnet got wrong with a note in front of it had lost a rule. The note showed the rule as gone, and the chat followed it.
- The `hybrid` rows of stage 1 are its first version. The one that played in the final had 30 of 30 on the same pages.

## Run it

Needs Linux with `bwrap`, Python 3, `/usr/bin/node`, Claude Code and an API key or a gateway in the environment (`ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL`). At list price the scored runs came to about $70.

```bash
mkdir -p /tmp/skill-freshness/arms/hybrid /tmp/skill-freshness/arms/shipped && cd tools/skill-freshness
tar -xJf data.tar.xz -C /tmp/skill-freshness            # the 40 pages, and every scored session
cp arms/notice.py /tmp/skill-freshness/arms/
cp -r ../../hooks /tmp/skill-freshness/arms/hybrid/
git -C ../.. archive ad149ac5 hooks | tar -x -C /tmp/skill-freshness/arms/shipped
python3 run.py --set written --cases /tmp/skill-freshness/heldout --arms stock,hybrid --model haiku \
  --out /tmp/skill-freshness/mine.jsonl --work /tmp/skill-freshness/work --armdir /tmp/skill-freshness/arms
python3 report.py /tmp/skill-freshness/mine.jsonl --test hybrid,stock,next+mid
python3 report.py /tmp/skill-freshness/results/final-sonnet.jsonl      # the table above
```

- `run.py` runs entrants on cases, one session each. `session.py` is the sealed box. `arms.py` lists the entrants, and `arms/notice.py` is the hook that plays most of them.
- `cases.py` makes the 30 development cases. `check.py` checks written ones.
- `report.py` prints the tables and the paired tests.
