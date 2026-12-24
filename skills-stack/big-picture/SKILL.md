---
name: big-picture
description: "Operator-invoked: one designed page that reads in two minutes, showing where something stands and what needs deciding. Built from open-deliverable's page parts (big numbers, charts, flows, verdicts, a decision card) instead of hand-written HTML."
argument-hint: "[what to show; default: where this session's work stands]"
disable-model-invocation: true
---

# Big picture: one page, read in two minutes

The reader is the operator, away from this terminal and outside this session. They have two
minutes and have not seen your working. The page is built from ready-made parts written as
Markdown, so the effort goes into what the page says and not into HTML and CSS.

## 1. Say it in one line first

Write the one sentence the operator should leave with. It becomes the title. If you cannot
write it yet, the work is not ready for a page: answer in the reply and say what is missing.

Then choose what supports it: at most five points, each one a number, a comparison, a
sequence or a verdict. Everything else you found is evidence. It goes behind a fold or stays
out.

## 2. Read the parts list

```bash
"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/bin/open-deliverable --kit
```

It prints every part with an example. Write the page as one `.md` file from those parts, with
no HTML page and no CSS of your own: the opener turns that file into a designed HTML page.
Measured on fresh sessions given the same notes, three each way: a page from the parts took
about half the output tokens of one written by hand and kept every fact.

## 3. Build the page

- **Title:** the sentence from step 1, with at most one short line under it.
- **A picture next:** the part that carries the main point comes before any paragraph.
- **One card for each point:** a `##` heading that states the finding ("Three stages are
  flat"), then the part that shows it. A heading that only names a topic ("Results") wastes
  the line.
- **Numbers go in parts, not sentences:** a headline number in `stats`, sizes to compare in
  `bars`, change over time in `trend`, steps in `flow`, several things that lead to one in
  `fanin`, two things side by side in `compare`, a call in `verdict`. The parts list is the
  reference for how each one is written.
- **A drawing of your own** goes in an `svg` block when no part fits the idea.
- **Evidence** goes in a `fold`: commands, logs, method, every caveat after the first.
- **A decision you need** goes last, in an `ask` block: the question, and what happens on a
  yes. When you need no decision, the page has no `ask`.
- **Name things in full.** The page has no session shorthand, no "the fix" or "it" without
  its noun, and no pull request number without what that pull request changes.

Save it as `.claude/deliverables/big-picture/<YYYY-MM-DD-HHMM>-<slug>.md` in the repo you are
working in, or under `~/.claude/deliverables/big-picture/` when the session has no repo
worktree.

## 4. Check it, measure it, open it once

Before the page opens, check every number and name on it against where it came from. Each
open is a new tab in the operator's browser, so a correction made after opening costs them a
second one.

```bash
"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/bin/open-deliverable --measure <page.md>
```

`--measure` opens nothing. It prints what the reader faces (words showing, pictures, words
before the first one) and a `fix:` line for each part that could not be drawn as written. Fix
what it names and measure again.

```bash
"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/bin/open-deliverable <page.md>
```

Open the page once, when it is checked and no part needs a fix.

## 5. Put the answer in the reply too

The reply stands on its own: the title sentence, the decision you need if there is one, and
the page's path. The operator learns what you found without opening anything.
