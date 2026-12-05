# Deliverable locations

Where a skill puts a file the operator is meant to read (an HTML explainer, a report, a
prototype, a deck, a chart), and how the operator gets to see it. One rule for the whole
skill library, so nothing lands in `~`, in a repo root, or in a folder invented per skill.
Motivating defect (dotfiles #908, 2026-09-02): fourteen stray HTML files across `~`,
`~/discord-exports/`, `~/reports/`, and four untracked `docs/ideation/*.html` in live repos,
every one an agent defaulting to the working directory or `$HOME` because the skill named
no home; plus two skills that ended with `open <file>`, which under Claude Code exits 0 and
shows nothing (the session env carries `BROWSER=true`).

## The rule, as a skill states it

> Write the file under `.claude/deliverables/<skill>/<YYYY-MM-DD-HHMM>-<slug>.<ext>` in the
> repo you are working in, then run `open-deliverable <path>` and report the path.

That is the whole per-skill text. Everything below is the reasoning and the edge cases;
skills do not restate it.

A page for the operator can be written as Markdown from ready-made parts (big numbers, bars, a
trend line, steps, side-by-side panels, a fold): `open-deliverable --kit` lists them, and the
opener renders such a page to designed HTML ("Page blocks and the measured line" below).

## Tiers

| Tier | Path | Tracked | Deletion | Consumer |
|---|---|---|---|---|
| Ephemeral | `/tmp/<unique-dir>/`, or `$CLAUDE_JOB_DIR/tmp` in a background job | no | dies with the session or job | the agent itself |
| Reviewable | `<repo>/.claude/deliverables/<skill>/<date>-<slug>.<ext>` | no (`~/.gitignore_global`, beside `.claude/scratch/`) | the operator deletes it once read; a worktree's copies move to the main checkout's `.claude/deliverables/from-worktrees/<worktree>/` when `wt-sweep` or `wt-done` removes the worktree | the operator, this week |
| External workspace | `<project>__<skill>_workspace/` beside the repo: de-monolithize's `<project>__demonolith_workspace/`, and a campaign skill's workspace, whose sub-folders are git checkouts on `campaign/<name>` branches of the project's remote; a new skill that emits a sibling bundle uses the same shape | no, outside the repo (a campaign checkout's history is on its remote) | the skill that made it bundles it into an archive directory at the end of its run (a campaign workspace, when the campaign ends), records its original absolute path, and asks before deleting; `wt-sweep.sh` warns past 14 days as a backstop | the operator, until the skill archives it |
| Durable | `docs/<sub>/` (plans, solutions, reality-checks), `design/` (design-rails) | yes | normal repo governance | anyone reading the repo |

Ceremony Test answers for the one new tier, Reviewable: consumer = the operator in the
session that produced it; gate = the skill reports the path in the same turn and opens it;
defect = the fourteen strays above; deletion = the operator deleting a read file (removing a
worktree moves its files to `from-worktrees/`, it does not delete them). `~/reports/` is
retired as a target: nothing new goes there.

Outside any repo (a session started in `~`, or a skill like memory-dream that works on the
harness itself), the Reviewable tier is `~/.claude/deliverables/<skill>/`: the same shape, in
the config directory the harness already owns, never loose in `~`.

A background job in a repo's main checkout that has not entered a worktree writes there too.
Claude Code's background isolation refuses its Writes inside the checkout until it calls
EnterWorktree ("This background session hasn't isolated its changes yet"). In one private
app repo, twenty background sessions had a report write refused this way between 2026-09-30
and 2026-11-14: ten then wrote the report inside a worktree, five in
`~/.claude/deliverables/`, one in the main checkout after all, one only in its job's temp
directory, and three left no report file that their transcripts show. A worktree made only
to hold a report is a branch with neither an issue nor a PR, which `CLAUDE.md` calls
invisible work. A job already in a worktree writes in that worktree, as below.

Choosing a tier: if the file exists so the operator can look at it once, it is Reviewable.
If it exists so a future reader of the repo finds it, it is Durable and goes through a PR.
If only the agent reads it, it is Ephemeral. A skill that emits a whole sibling directory
of many files is the External workspace case. That skill must, at the end of its run, bundle the
workspace into an archive directory, record the workspace's original absolute path (tools may
hard-code it, so a restore must return there), and ask the user before deleting it. A workspace
whose sub-folders are git checkouts pushed to the project's remote is archived when its campaign
ends, not at the end of each run, and the archive keeps the files those checkouts leave out of
git, which exist nowhere else. Such checkouts push only to a remote confirmed private. `wt-sweep.sh`
warns past 14 days, the abandoned-worktree threshold, as a backstop only.

Under a worktree the Reviewable tier is per worktree, which is the point: two sessions never
write over each other. Before `wt-sweep` or `wt-done` removes a worktree, they copy its
ignored `.claude/deliverables/` files to the main checkout's
`.claude/deliverables/from-worktrees/<worktree>/`, check each copy byte for byte, and keep
the worktree if a copy fails (`scripts/lib/wt-preserve.sh`, hov-stack#384). Background jobs
write there normally (verified 2026-09-03 from a background session: a Write to
`<worktree>/.claude/deliverables/...` was allowed). Subagents and workflow agents inherit the
same rule through this doc. Codex has filesystem access to the same path (no restriction
found in `~/.codex/config.toml` or `~/.codex/AGENTS.md`). Codex does not read `CLAUDE.md`, so
it follows the rule only on a host whose global `AGENTS.md` states it. hov-stack ships no
`AGENTS.md`; the reference host's carries the format sentence and the folder since 2026-11-26.
Four Codex runs there that day: three report tasks chose HTML (two wrote the page under
`.claude/deliverables/` and opened it, one was stopped by the command guard before it saved),
and a handoff task wrote Markdown.

## Format

A page the operator reads (a report, an explainer, an audit) is designed HTML. A file an agent
reads next (a plan, a handoff, notes) is Markdown. `CLAUDE.md` says so in one sentence, and the
wording of that sentence is measured: change it only with a new run.

Before 2026-11-26 the sentence named the folder and the opener but no format, and reports for
the operator came out as Markdown (383 Markdown opens against 221 HTML between 2026-10-19 and
2026-11-25 on the reference host). Two runs compared wordings of that one line. Each run used
bare `claude -p` sessions on claude-opus-5-5, eight invented tasks (five reports for the
operator, three files for another agent), two runs per task and a 420-second limit.

| Run | Line 14 began | Operator reports written as HTML | Operator runs with no file | Agent files written as HTML |
|---|---|---|---|---|
| 2026-11-25 | `A file the operator reads (report, explainer) goes in` (then current) | 0 of 9 | 1 of 10 (timed out) | 0 of 5 |
| 2026-11-25 | `A file the operator reads (HTML explainer, report, deck) goes in` (the wording before 2026-10-18) | 1 of 8 | 2 of 10 (answered in chat) | 0 of 4 |
| 2026-11-25 | `... is Markdown, which the opener renders; hand-build HTML when layout carries the point. It goes in` | 0 of 10 | 0 of 10 | 0 of 4 |
| 2026-11-25 | `A page the operator reads (report, explainer, audit) is designed HTML; a file an agent reads next (plan, handoff, notes) is Markdown. Both go in` | 9 of 9 | 1 of 10 (timed out) | 0 of 4 |
| 2026-11-26 | the same sentence again, as the control | 9 of 9 | 1 of 10 (timed out) | 0 of 4 |
| 2026-11-26 | `Operator pages are designed HTML; agent files are Markdown. Both go in` | 5 of 6 | 4 of 10 (answered in chat) | 0 of 4 |
| 2026-11-26 | `A file for the operator is designed HTML, for an agent Markdown, in` | 6 of 6 | 4 of 10 (answered in chat) | 0 of 3 |

What the runs show:

- A plain statement of what each reader gets changes the format. A hint inside a parenthesis
  (row 2) and a choice left to the agent (row 3) do not.
- The example lists carry weight. With them cut, the audit and the explainer tasks were answered
  in chat with no file in 8 of 8 runs. So the two short lines were not shipped, although both fit
  the `CLAUDE.md` size ceiling and the full sentence needed it raised by its own 91 bytes
  (`tests/test_claude_md_budget.py`).
- Files for another agent stayed Markdown under every wording.
- A designed page costs time: 360 seconds against 227 at the median, 1.3 times the output tokens,
  and 3 of 10 ran past the limit on 2026-11-25.

Limits: one model, sessions with no skills or memory loaded, invented tasks, two runs per cell.
The implementation-plan task timed out in 13 of 14 runs under every wording, so it says nothing
about format. Whether a designed page is understood faster than a rendered Markdown one has not
been measured.

A report that does come out as Markdown is still readable: the viewer below renders it. A
Markdown page built from the page blocks is rendered to a designed page, which is what the
sentence asks for ("Page blocks and the measured line" below).

### When a page is written at all

The sentence above says what a page must be. Until 2026-12-01 nothing said when to write one.
On the reference host, 13 designed pages were written for the operator between 2026-11-26 and
2026-11-30: the operator started 2 with a slash command, a skill told the agent to write 2, and
nobody asked for the other 9. So the line now opens with two more sentences:

> Answer in the reply. Write a page only when asked for one (a report or explainer counts), or
> when a picture carries the answer.

Their wording is measured as well, on the rig above (bare `claude -p` sessions, every run served
claude-opus-5-5, two runs per task). Twelve invented tasks in three groups: four ask for a report
or an explainer by name, three ask for a file for another agent, five ask a question and name no
page. The pass rules were written before the runs.

| Line 15 opened with | Report asked for: made a page | File for an agent: written | No page asked: made a page |
|---|---|---|---|
| nothing (the line as it stood) | 8 of 8 | 6 of 6 | 0 of 10 |
| `Answer in the reply. Write a page only when asked for one, or when a picture carries the answer.` | 4 of 8 | 5 of 5 (1 run excluded) | not run |
| the same with `(a report or explainer counts)`, which shipped | 8 of 8 | not run | not run |

What the runs show:

- Without the parenthesis the verb decided. "Write me a report" and "write me an explainer" made
  a page in 4 of 4 runs; "give me a report" and "put together this week's status report" were
  answered in the reply in 4 of 4, with headings and a table there. The rule written before the
  runs was that a report asked for still gets a page, so that wording failed and was not shipped.
  The parenthesis makes the noun the trigger.
- The benefit is not shown here. On the old line the bare sessions made 0 pages in 10 runs that
  asked for none, which left nothing for the new sentences to reduce. The pages nobody asked for
  came from real sessions, with skills, memory and long context, and this rig has none of those.
- "audit" is left out of the parenthesis on purpose: one of the no-page tasks begins with the
  verb "Audit", and that group was not rerun with the shipped wording.
- The two sentences cost 128 bytes. Three pointers that `CLAUDE.md` states a second time
  elsewhere were cut to pay for them (144 bytes), so the ceiling in
  `tests/test_claude_md_budget.py` did not move.

Limits: one model, bare sessions, one set of fixtures, two runs per task, so a drop of one run in
eight would not show. The excluded run had listed the other runs' folder.

## Viewer

`open-deliverable <path-or-url>` (dotfiles `bin/`, linked into `~/.local/bin` by
`sync.sh`) opens the file in the operator's real browser on whatever host this is, and prints
what it did. `--print` resolves without launching. `DELIVERABLE_BROWSER=<exe or app>` forces
a browser.

A Markdown file (`.md`, `.markdown`) is rendered to a styled page first, and that page is what
opens, because a browser shows a raw `.md` as unstyled text and most reports written since
2026-10-19 are Markdown. The page is written to `${XDG_CACHE_HOME:-~/.cache}/hov-stack/deliverables/`
(never beside the source, where `wt-preserve.sh` would rescue it as a deliverable), rewritten on
every open, and safe to delete. The output line ends with `(rendered from <source>)`, so anything
that counts what was shown still sees the Markdown path. The renderer is `lib/deliverable-render.js`
with the vendored parser in `lib/vendor/markdown-it/`: headings get an outline, tables scroll
inside their own box, task lists and `> [!NOTE]` callouts are drawn, front matter folds away, and
relative links and images are rewritten to the source's folder. Raw HTML in a report is shown as
text and the page carries no script and a policy that allows none, since reports quote web
content. A Mermaid fence is shown as labelled source, not drawn. `--raw` or `DELIVERABLE_RAW=1`
opens the file unrendered; without node or the renderer the text opens as an escaped plain page.
This is the floor under a report, not the ceiling: a page whose layout carries the point is
still written as HTML and opens unchanged, or is written as Markdown from the page blocks
described below.

| Host | Route | Verified |
|---|---|---|
| WSL2 | Brave's own executable under the Windows user's AppData (or Program Files), launched detached with `file://wsl.localhost/<distro>/<abs path>`; without Brave, `cmd.exe /c start` on the Windows path (the default browser, Edge on this host). Before either it reads the binfmt_misc table: when Windows programs cannot start (WSLInterop missing or off, dotfiles #1646) it prints `not shown:` with the reason and the restore command and exits 3 instead of a false `launched:` | 2026-09-03: window titled with the test page in the operator's daily Brave; 2026-12-04: same with the check in place, and the refusal against a fake table |
| macOS | `open -a "Brave Browser"` when installed, else `open` | untested |
| Linux desktop | `brave-browser`, `brave`, `google-chrome`, `chromium`, `chromium-browser`, or `firefox` on PATH, else `xdg-open` with `BROWSER` unset | untested |
| Headless or SSH | prints the path and URL, exits 3; the skill reports the path | by design |

What not to do, and why: never bare `open` or `xdg-open` (no-ops under `BROWSER=true`); never
`cmd.exe start`, `explorer.exe` or PowerShell `Start-Process` on a file when Brave is wanted
(they go to the Windows default browser, Edge here); never lean on `wsl-cdp open` for
deliverables (it is attached to a separate agent instance of Brave, not the operator's, and
exists only on WSL); never the Claude Code Artifact tool for a local deliverable (it publishes
to a claude.ai URL owned by the CLI's `/login` account and stores nothing locally). The tool
was disabled here on 2026-07-09 (`CLAUDE_CODE_DISABLE_ARTIFACT=1`) and re-enabled on
2026-09-25 for Claude Design and Slides decks; `CLAUDE.md` limits it to artifacts the
operator asks for and decks, designs or docs meant for other people.

## Page blocks and the measured line

Two things live in the opener because the opener is the one place every page passes. Of 13
pages written for the operator on the reference host between 2026-11-26 and 2026-11-30, 12 were
shown with `open-deliverable` and 2 were written with a page-writing skill loaded.

**Blocks.** A Markdown page can be built from ready-made parts, written as fenced code blocks
whose first word names the part: `stats`, `bars`, `trend`, `range`, `meter`, `timeline`,
`table`, `flow`, `fanin`, `graph`, `media`, `verdict`, `compare`, `ask`, `svg` and `fold`. `open-deliverable --kit` prints the list with one example
(`lib/deliverable-blocks.txt`). Two skills build pages from them: `/big-picture`, and `/show-me`
when the page it would write is about data rather than how a product looks. A page that uses one is drawn as a designed page: each
second-level heading becomes a card, the title is set large, and the outline is dropped. On
such a page a heading written `## bad: The catch | It noticed.` gets a small tag above its
headline, three or more short numbered items are drawn as chips, rows written after an `svg`
block's closing tag become captions in equal columns under the drawing, and the path of the
source moves from the top of the page to its foot. A page that uses none gets none of this:
its markup is the same as before, and only the stylesheet embedded in it has grown. The page policy does not change: no script, nothing
loaded from the network. An `svg` block is rebuilt from an allowlist of shapes and attributes,
so a drawing cannot carry a script, a link or a remote reference; to show SVG source as text,
put it in an `xml` fence.

`bars grouped` compares up to four named series; `bars stacked` shows their contributions to
each total. `trend lines` puts up to four named lines on one scale. These variants require a
header row rather than guessing whether the first row is data. `range` shows values and bounds,
with an optional named reference line. `meter` shows a count out of a whole, a percentage or a
rank; `timeline` shows dated events rather than undated steps. `table` adds status chips and row
tones without counting as a picture. Multi-series charts include
an expandable data table. The kit gives their syntax; [the fictional data-page example](../docs/examples/deliverable-data.md)
can be opened with `open-deliverable docs/examples/deliverable-data.md` from the checkout.

`graph` draws small directed acyclic graphs from edges, with a bounded subset of Mermaid-style
flowchart syntax. It is not the Mermaid library: unsupported syntax and cycles stay visible as
source with a diagnostic, and existing `mermaid` fences still show source. `media` arranges
captioned local images in a grid. Local video and audio are explicit file links, not embedded
players. The page's policy is unchanged: no scripts, network resources or inline media playback.
The [diagram example](../docs/examples/deliverable-diagrams.md) demonstrates the graph syntax.

Series colours are separate from status colours, in a fixed violet, berry, blue, sky order.
The light palette (`#986bf6,#941f6d,#1e55a4,#299abe`, surface `#ffffff`) and dark palette
(`#a482f8,#9e5580,#076be3,#1aa0b9`, surface `#1e1d1a`) passed the bundled dataviz palette
validator with `--pairs all` on 2026-12-02: lightness, chroma, all-pairs colour-vision-deficiency
separation, normal-vision separation and 3:1 mark contrast. Labels stay in text colours; values
on fills use a contrasting light or dark ink. This checks colour, not layout or comprehension.

**The count.** `open-deliverable --measure <page.md|page.html>` opens nothing and prints one
line of facts, `page: 412 words, 3 pictures, 22 words before the first one`, then one `fix:`
line for each part that could not be drawn as written: a `trend` with one point, an `svg` with
no drawing, a cell a part has no place for. It passes no verdict on length, because a page has
no word budget. From 2026-12-01 to 2026-12-04 it had one (700 words showing, the answer within
the first 60, a picture once past 350 words, tables of at most 5 columns and 12 rows), and the
operator had it removed: "The one line: why it was on, and why it went" below.

The numbers left in the renderer say how a part is drawn, not how long a page may be:

| Bound | Value | Past it |
|---|---|---|
| Characters in a `stats` big number | 12 | still drawn, but every number in its block shrinks to fit the longest; `--measure` names it |
| A `graph` | 12 nodes, 18 edges | not drawn: its source shows as text; `--measure` names it |
| Series in one chart | 4 | the rest are left out (the four colours were checked as a set); `--measure` names it |

The page itself carries no note, so a plain open of such a page shows only the source or the
four series: measure before opening.

A graph label has no length limit: it wraps 18 characters to a line and its box grows taller.
The 72-character limit it had until 2026-12-04 refused labels the layout could already draw.
The node and edge limits stay because every box sits in one row or column: 12 boxes are
already 2,666 pixels wide, so a bigger graph needs a layout that wraps into rows, not a
higher number.

The count measures length and where the answer sits, not whether a page worked for its reader.

On a Markdown page the title is not counted and headings and block text are. A hand-written
HTML page is counted from its text, with `<details>` as the fold. Its pictures are `svg`, `img`
and `canvas` elements, a `<figure>`, and any element marked `role="img"`. A chart drawn from
styled boxes with neither mark is not seen, and the count then says the page has no picture.

**After an open.** An open prints its launch line and nothing more. `DELIVERABLE_MEASURE=1`
prints the count after every open of a local page as well; `DELIVERABLE_MEASURE=0`, which
turned the one line off while it was on, is still accepted and changes nothing. The opt-in count
reads only regular files, so a named pipe with a page's name is not waited on; it has no size or
time limit of its own. The page that took 39 seconds to measure on 2026-12-01 (2.8 MB of
unclosed `<table>` tags) was slow in the table-size count, which went with the budget; it now
measures in 0.07 seconds, and a 20 MB page in 0.55 (2026-12-04). `tests/deliverable-blocks.test.sh`
holds the first under 5 seconds.

### The test, and what it does not show

This run used the page budget that was removed on 2026-12-04: "within the limits" below means
within that budget.

A first run on 2026-11-30 was not valid. One stand-in script played every version of the
opener, all six report sessions read its source, and so every group saw the same advice. It was
stopped at 20 of 36 sessions. The one thing it did show: 14 of 14 sessions asked a question in
chat answered there and wrote no page.

The rerun the same day used the real opener in every group and the rule text unchanged: 18 bare
`claude -p` sessions, all served claude-fable-5-2, a 1,500-second limit, one invented exercise
(seven nights of logs from a slowing job). Twelve sessions were asked for a report and six were
asked a one-fact question.

| Group | Report pages within the limits | Words showing on the page last shown | Ran `--measure` before the first open |
|---|---|---|---|
| The opener before this change | 0 of 4 | 866, 1,742, 1,316, 2,329 | 0 of 4 |
| The new opener, nothing printed after opening | 2 of 4 | 1,621, 697, 697, 1,939 | 2 of 4 |
| The new opener, count printed after opening | 4 of 4 | 671, 695, 681, 697 | 4 of 4 |

Eleven of the twelve reports kept all three facts they were checked for; the one that dropped a
fact came from the first group. All six one-fact questions were answered in chat with no page.
The rule declared before the run was that the count prints after every open only if the third
group beat the second by two good pages without losing facts or adding pages to the one-fact
questions. On the table above it did.

The count after every open still ships off, because the gap is not the printed count's doing. In all four runs of the
third group the first page opened was already within the limits (644, 668, 635 and 694 words),
so the count never printed an `over:` line and never gave advice. What separates the pages is
whether the session read the new help text before writing:

- Six of the eight sessions given the new opener read its help. All six ran `--measure` before
  the first open (two to seven times, a median of three), and all six pages fit.
- The other two never saw it: one read nothing about the opener, and one read the old copy
  through another path on the host. They wrote 1,621 and 1,939 words. Both were in the group
  where nothing prints after opening, so the one case the printed count exists for, a session
  that opens a long page without having read the help, was never seen with the count on.
- Three of the six built the page from blocks and three wrote HTML by hand and trimmed it to the
  count. What the six share is the count, not the blocks.

Sessions chose whether to read the help; they were not assigned to. So this is an observation
about twelve runs, not a measured effect of the help text.

What the six pages within the limits are: shorter on the surface, not smaller. Each shows 671
to 697 words and keeps another 425 to 753 behind a fold. The answer comes within 60 words on all
six; on five of the six pages past the limits it took 106 to 255. All four pages from the first
group had a bar chart drawn from styled boxes, which the count as the sessions ran it reported
as no picture, so the groups differ in length and in where the answer sits, not in whether there
is a picture.

Limits, each one a reason not to lean on the table:

- Bare sessions read a command's source far more often than working ones do. Nine of these
  twelve read the opener's source. Of 119 sessions on the reference host that opened a `.md` or
  `.html` page between 2026-11-14 and 2026-11-30, 15 read its help or source before the first
  open. In real use the help text reaches about one session in eight before the first draft, so
  with the count off most sessions that open a page never see it.
- The sessions were not fenced from the home folder. Two read working notes for this change and
  three read pages left by an earlier test of a similar exercise, four runs in all. With those
  four dropped the groups read 0 of 3, 1 of 2 and 3 of 3.
- One model, one exercise, four runs per group, no skills, hooks or memory loaded.
- The renderer has changed since the sessions ran it: a hand-written page's title is no longer
  counted, and a `<figure>` or `role="img"` now counts as a picture. Every saved page was
  counted again with the renderer as shipped and none changed sides.
- A page that fit cost more: about 1.35 times the cost at the mean and 1.2 times the time at
  the median, six runs each.

Faults the sessions reported in what they were given, fixed in the same change. The fixes have
not been run past an agent:

- The parts list said to write Markdown with no HTML while the rule sentence says a page is
  designed HTML. Four sessions reported the two as contradictory. The parts list now opens by
  saying a `.md` page built from the parts is rendered to designed HTML.
- The advice for a hand-written HTML page past a limit told its author to rewrite it as
  Markdown. It now names the fold and the two picture marks.
- A long big number ran into the next card, a six-step flow wrapped one word to a line, and both
  measured as within the limits. The numbers of a `stats` block are now sized to the longest of
  them and one past 12 characters is reported, a flow of five or more steps is laid out in rows,
  and long verdict text is set in body type.
- In a row of `stats` cards a name that wrapped to a second line pushed its number below its
  neighbours', and a longer number was drawn smaller than the rest of its row. The cards of a
  row now share their lines, and every number in a block is drawn at one size.

Why the count is kept: its consumer is an agent that wants to know what a reader faces before
it opens a page (`/show-me` runs it), and its fix lines catch a part that did not draw. It gates
nothing and judges no length. It goes when nothing runs `--measure` or `DELIVERABLE_MEASURE=1`.
`tests/deliverable-blocks.test.sh` holds the blocks, the counting, the drawing bounds stated in
the parts list, the absence of a budget and the SVG filter in place.

### The one line: why it was on, and why it went

The line was on from 2026-12-01 to 2026-12-04; what ended it is at the end of this section.

The test above left one case unseen: a session that opens a long page without having read the
help. The reference host then showed that case in real use. In the eight hours after the blocks
merged on 2026-12-01, sessions other than the one that built them wrote 14 page files, from six
sessions:

| Sessions | Started | Wrote | Within the limits | Ran `--kit` or `--measure` |
|---|---|---|---|---|
| Five | five hours to seven days before the blocks merged | 7 hand-written HTML pages, 6 Markdown files with no block | 0 of the 7 HTML pages: 1,114 to 13,390 words showing, three with no picture | 0 of 5 |
| One | after | 1 Markdown page built from blocks | 1 of 1: 619 words showing | `--kit` twice, `--measure` three times |

All seven HTML pages were shown through the opener. So a session that started before a change
does not pick up a new parts list or new help text, and it does still run the opener: the
opener's output is the one channel seen to reach it. The whole count after every open would
reach it too, but it adds a line to every open of a page within the limits and five or more to
one past them; the one line adds nothing to the first and one line to the second.

What this does not show:

- Whether the line changes what a session does. That is untested, and a synthetic test cannot
  stand in for it: nine of the twelve bare sessions above read the opener's source, so they
  meet the limits whether or not the line prints.
- That new sessions find the blocks unprompted. One session is consistent with it.
- Which session wrote a file is taken as the first session whose tool call names it. The
  figures were read by the session that made this change and have not been checked by another.

What the line costs and cannot do:

- It prints after the page is open, so a fix is a second tab for the operator.
- The opener cannot tell a page for the operator from any other `.html` or `.md` file. A test
  report or an app's own page opened through it gets the line as well.
- It is about length and where the answer sits. Whether a page should exist at all is the rule
  sentence's job ("When a page is written at all"); the line says nothing to a session that
  wrote a short page nobody asked for.

The rule that decides whether it stays, declared on 2026-12-01 before the line was on:

- Counted over the next 10 pages past a limit that are opened through the opener by sessions
  that started before this change merged, read from those sessions' transcripts. It is judged
  when the tenth has been opened, not on a date.
- The line stays if at least 5 of the 10 end within the limits (the last version of the file,
  by `--measure`) and at least 8 of the 10 were opened no more than twice. The second number is
  the countermetric: tabs the operator has to look at.
- Otherwise the default goes back to silent, and `DELIVERABLE_MEASURE=1` remains for a session
  that wants the count.

**Result, 2026-12-04: stopped at 7 of 10, and the budget removed.** The count stopped at 7
qualifying pages, measured with the renderer at `f22d2c4` by `over_line_judge.py`, a read-only
script outside the repo, deleted on 2026-12-04 once this result was recorded. Its first version missed one open; the fix was recorded on #1042.

- 1 of 7 ended within the limits; 7 of 7 were opened no more than twice.
- The six pages past a limit belonged to sessions no longer running, so at most 4 of 10 could
  end within. The line could not stay, and on the operator's go the count stopped at 7 with the
  outcome the rule gives: the default back to silent.
- Separately, asked what the limits were, the operator said "I am not sure we want hardcoded
  character limits or anything like that". So the budget went with the line instead of staying
  behind `DELIVERABLE_MEASURE=1`, and `--measure` reports facts only.

What the seven show, observations rather than tests:

- 4 of the 7 had no edit, measure or reopen of the page after the line. 3 were edited: one was
  reopened within the limits, one cut from 1,462 words to 611, one stayed at 2,804.
- 4 of the 7 were plans (a `ce-plan` folder or a `-plan` name): files for the next agent, which
  the page budget was never meant for. The opener cannot tell them from a page.
- What the operator typed next, over 15 pages opened from 2026-12-01 to 2026-12-04 (these seven
  and nine from sessions started after the parts shipped, one page in both): a go-ahead on 6
  pages of 503 to 2,804 words, a question, pushback or new direction on 6 of 814 to 5,432, and
  nothing about the page on 3 (two with no reply at all, one with only "any movement on any of
  our issues/problems?" 17 hours later). Word counts are the files as they stand on 2026-12-04. Each of the first two
  groups held one page built from parts. The questions asked for a missing fact or the main
  number ("what number is most important in the table?"). His reply also answers the session's
  chat message, so this cannot isolate the page.
- The line also named a part that needed a fix ("a stats block needs a fix"). The rule never
  counted that half. It went with the line; `--measure` and `DELIVERABLE_MEASURE=1` still print
  it.

## Deliberately not built

Nothing counts what agents open. The tests above run in CI and catch the renderer or the count
breaking; they cannot catch agents drifting, as they did from HTML to Markdown in October 2026.
A line logged per open and a weekly count of the mix would, and is not built because nothing
reads such a log yet. The opener does not hold a page back either: it opens every page, and
the count only reports.

No PreToolUse hook rewriting Write destinations. Hooks do already match the Write tool
(`settings-guard.js` guards settings files, `auto-format.js` formats after edits), so the
interception point exists; what does not exist is a way to tell a deliverable from
`playwright-report/index.html` or an `opengraph-image` output by path or extension, and a
wrong guess would corrupt real in-repo files. The prose rule is the honest lever until a
deliverable is distinguishable by something better than a guess. No promotion or
generator CLI. No sweep timer for the Reviewable tier: nothing in hov-stack prunes
`from-worktrees/` or `~/.claude/deliverables/`, so read files stay until the operator
deletes them. No mass edit of the fifty-odd skills that merely mention HTML: they inherit the
rule from the always-on sentence in CLAUDE.md and get fixed when they actually drift.

## Wired to the opener in the same PR

- `/eli5` and `/show-me`: landing path plus `open-deliverable`.
- memory-dream: keeps `preview.html` in its patch-set directory (`~/.claude/logs/memory-dream/passes/<ts>/`,
  a body-bearing file a `harness-weekly.sh` run prunes after 90 days; its timer retired 2026-10-17) and opens it with `open-deliverable`
  through the plugin's `preview_opener` key in `memory-dream.json`, never a Windows-home
  copy plus PowerShell `Start-Process`.
- design-rails' `decide.mjs --open`: `claude-env.sh` exports
  `DESIGN_RAILS_OPENER=open-deliverable` and Claude Code sources that file before each Bash
  call, so the plugin's engine tries the opener before its own launchers.
- browser-console-setup: hands a URL to `open-deliverable` instead of a hard-coded
  `/mnt/c/Users/user/...brave.exe` path.

## Known exceptions, named

- compound-engineering's `ce-ideate`/`ce-brainstorm` write `docs/ideation/<date>-<slug>.html`
  untracked; that text lives in plugin cache (fifteen copies, auto-updated), so it is not
  patched here; an upstream issue asks for the change.
- `ce-prototype` serves a route from `tmp/compound-engineering-<uid>/`; a served app, not a
  file, exempt.
- `design-rails` writes `design/DESIGN.md` by its own documented rule; exempt.
- `verify-review` writes `<artifact_dir>/verify-review.md` only when the user accepts; its
  own gate, compliant.
- Images (og-share-images, gh-og-share-images, wsl-cdp screenshots) render through the Read
  tool and need no viewer; they still land in the Reviewable tier when they are deliverables.

## The measurement

The scan: `find ~ -maxdepth 3 -name '*.html'` plus `git ls-files --others --exclude-standard`
in every `~/SITES/*` checkout and worktree, keeping HTML, PDF and report-named Markdown outside
`.claude/deliverables/`, `docs/`, or a named external workspace, then judging each hit by hand.
An untracked page under `docs/` still counts. Baseline: fourteen strays on 2026-09-02.
The success line was zero net-new strays, and no writes to `~/reports/` from eli5 or show-me.

Re-run on 2026-12-04, two months late (it was due 2026-10-02):

- Last 30 days: zero strays. The one hit was a downloaded documentation page left in a repo
  root, which is scratch rather than a page for the operator.
- Since the baseline: two net-new strays, both in September. One is a Markdown checklist written
  to `~/reports/` on 2026-09-03; no transcript shows who wrote it, so the eli5/show-me half of
  the success line is unconfirmed for that file. The other is a recovery report folder written
  loose in `~` on 2026-09-15 and 16, dated by its own files. None since mid-September.
- Limits: modified time is not creation time. The 2026-10-28 restore reset the dates of the
  files it brought back, and two candidates dated that day turned out to be older pages.
  Gitignored folders are invisible to the untracked pass. Three worktrees whose git link points
  at a Windows path could not be read.

The rule has held since mid-September, so no further re-run is scheduled. Run the same scan
again when a stray turns up.
