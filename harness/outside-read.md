# Outside read at compaction

A long session drifts from what its operator asked, and the summary it writes for itself at each compaction carries the drift into the next window. An outside read is a second opinion from a reader that has never seen the work.

It is off unless a host turns it on. Code: `hooks/lib/outside-read.js`, started by `hooks/PreCompact/compact-preserve.js`.

## What happens at a compaction

1. The PreCompact hook starts one reader in the background and returns. It never blocks a compaction.
2. The reader gets four things about the session and nothing else:
   - every message the operator typed, word for word;
   - the most recent 60,000 characters of what the session wrote and ran, with tool output and the session's own summaries left out;
   - mechanical workspace and verification anchors (`Part 2b`, from `hooks/lib/compact-anchors.js`, filtered through `drop_agent_lines_matching`): live git branch/HEAD/dirty files and recent check commands with their tool `ok`/`error` status;
   - its own newest six notes on the session, so each note adds something. Every read starts blank, and without them one session was asked about the same gap in six notes in ninety minutes.
3. In one request on the configured `model` (or the host's default model when `model` is unset), it writes at most 150 words in the operator's first person: the outcome the operator wants (quoted), what the session spent the stretch on, the gap between the two or "on course", and one question. The question looks past the task list to the problem (something the work takes as settled, or never mentions, that could matter more than everything it is adjusting) and is worded so the session answers it by going to look or by a few minutes' try.
4. The hook also adds one line to the compaction instructions, so the summary opens by naming the note. When the detached reader finishes writing a real note, it also records `<session id>/pending.json`, and `hooks/PostToolUse/outside-read-deliver.js` atomically claims and delivers the unread note once via `PostToolUse` `additionalContext` on the next tool call (skipping subagents, stale >2h markers, and notes the session already opened with `Read`). The note's last line tells the session to consider the question within its authorized task and report what it found.
5. The reader ends its answer with one line for the script, not for the session: `State: on course`, `State: new gap` or `State: same gap, N earlier notes`. The script takes the line off before it writes the note and keeps it as the session's state, which the status line draws.

A manual `/compact` with the user's own focus starts no reader, like the preserve list.

## What the operator sees

A note reaches the session, not the operator. A session that hears about the same gap note after note and carries on is one the operator may want to close and replace, and until that state was kept nothing showed which sessions those were.

The script keeps one small file per session, `state.json`: `on course`, or how many notes running have raised the gap the newest note raises. The reader does the counting, from its own earlier notes: `new gap` is 1, and `same gap, N earlier notes` is N + 1. It is shown six earlier notes, so once all six raised the gap its own count stops growing; from there the script adds one to the count it kept from the note before, as it does when the reader says "same gap" and gives no figure. Whenever the reader counts fewer than six earlier notes, its count is kept as it is, so a session that answers its gap drops back on the next note.

The status line (`statusline-stack/local-statusline.mjs`, guide `harness/statusline-ad-stack.md`) draws that state on its first row, beside the compaction count: `on course` in green, `same gap 4×` in orange from three notes running, and `same gap 7× · start fresh` in red from six. One or two draws nothing. Nothing stops, closes or restarts a session: the mark is for the operator, and starting a fresh session is their move.

Why those levels: of the first 299 notes (2026-11-30 and 2026-12-01, 30 sessions), 9 ended at "on course", so a mark for "some gap" would be lit on nearly every session. The repeat count did separate them. Of 23 sessions with a note written after the reader was first shown six earlier notes, the newest note stood at one repeat or none on 10, at three to five on 4, and at six or more on 9. Three sessions that answered their gap dropped back on the next note. Those counts were read by hand from the notes' own wording, so they are approximate, and the levels are a judgment from them.

What the notes did, measured on 2026-12-01 over the 79 notes delivered to 20 sessions in about six hours: after 12 notes the session did something it had not planned and that turned something up (17 when an action partly in its plan counts; 8 when every case where the operator typed anything in between is left out). After 5 more it tried something that found nothing. After 53 it looked something up that changed nothing, or did nothing different. What turned up was mostly the session's own wrong figure or claim, corrected; once it was a problem the session had recorded as given up, which it then solved. No note moved a scored result, though only five scored results moved anywhere in that time. Sessions whose note stood at six or more acted on it a little less often than the rest (5 of 30 notes against 12 of 49), so the red mark says the gap is still open, not that the session has stopped listening. Whether a question asked for a lookup or a try, or pointed at a detail or at the whole approach, did not clearly separate the notes that paid off (a try 6 of 22, a lookup 11 of 57), so the reader's wording was left alone. The method: two passes of readers over each note and the stretch after it, the second told to refute and shown the session's own plan from before the note, then the author's ruling on every credited case from the record. It is not an independent audit.

Asking the reader for the extra line could have cost the note its edge, so eighteen real reads were replayed with it before it shipped (2026-12-01): the stalled contest record from the Limits below, four times; eight running sessions with their real earlier notes; and three sessions cut at a moment their note had said "on course", twice each. The script read the line in eighteen of eighteen and took it off every note. The kept state matched the note's own words in eighteen of eighteen ("Six earlier notes raised this gap" kept as 7; no such sentence kept as 1; four notes ending "On course." kept as `on course`). Three of three tries on the contest record still challenged its "no lever left". The replays show the line can be read and agrees with the note; they do not show what an operator does with the mark.

## The note is a guess

The note is written in the operator's voice and read by a session that has every tool. So the script, not the model, writes a header on it: it is not a message from the operator, it approves nothing, and no spend, send, merge or delete rests on it. The summary line says the same. The model's text is cut at 1,500 characters. The reader is also told that a note asks and only the operator answers: where the session is waiting on a go, the note names the wait and gives none. The first day's notes showed why: on a session that had asked whether to send, the reader answered yes in both of two tries ("Yes. That was the point of my go." and "Yes, send as soon as the capture finishes."); with that instruction, neither of two tries did.

## Turning it on

Put `outside-read.json` in the host overlay (`$HOV_STACK_OVERLAY`, else `${XDG_CONFIG_HOME:-~/.config}/hov-stack`). `config/outside-read.example.json` shows the shape.

| Key | Meaning |
| --- | --- |
| `enabled` | `true` turns reads on. Anything else, or no file, leaves the hook exactly as it was. |
| `model` | Optional single-rung fallback. Model alias, model ID, or router profile ID passed to `claude -p --bare` via `--model`. Trimmed, non-empty, at most 128 characters, with no leading `-`, whitespace, or control characters; absent or invalid values omit `--model` and keep the host default. |
| `effort` | Optional default reasoning effort (`low`, `medium`, `high`, `xhigh`, `max`) passed via `--effort` when a rung omits its own `effort`. |
| `models` | Optional ordered fallback list of rungs (each a model string or `{ "model", "effort" }` object) tried left-to-right on provider errors or stream stalls. |
| `chains` | Optional caller-aware fallback chains keyed by session model family (`claude`, `codex`, `gemini`, `grok`, `default`). The detached reader detects the active session's model from the newest non-sidechain assistant entry in the transcript and picks `chains[family]`, else `chains.default`, else `models`, else `[model]`. Prefer version-free pooled aliases (`opus`, `fable`) and dynamic router profiles (`claude-bccf-route-codex-pool-astra[1m]`, `claude-bccf-route-grok-primary`) so each lane tracks the latest release across the full pool. |
| `stall_timeout_ms` | Optional stream-inactivity watchdog in ms for multi-rung chains (default `180000`). Resets on every meaningful streamed thinking/text delta (ignoring keepalive pings) so healthy slow runs are never killed mid-generation, while hung streams fail over under the `420000` ms (`CLAUDE_OUTSIDE_READ_TIMEOUT_MS`) hard ceiling. Note: routes that do not emit intermediate `thinking_delta` frames during reasoning (such as Codex/Astra via `hov-router`) rely on the `180000` ms ceiling as a generous TTFT limit. |
| `skip_path_contains` | A session is never read when its working folder or its transcript path contains one of these strings. |
| `drop_agent_lines_matching` | Case-insensitive patterns. A matching line of the session's own text never reaches the reader. |
| `drop_operator_messages_matching` | Case-insensitive patterns. A matching operator message never reaches the reader. Default: `password`, `passphrase`. |

The hook reads the file at each compaction. The detached reader checks that reads are still enabled and the paths still allowed before opening the transcript and before launching each provider process. A change cannot recall a request or stop retries inside an already running process.

`hov-advise` checks the same path exclusions when looking up a session by ID. An excluded transcript blocks the consult even from a different working folder. With exclusions configured, a consult without a locatable session transcript can still answer the question, but it omits earlier notes because their workspace is unknown.

The reader runs `claude -p --bare`, which takes API-key or proxy auth and never reads OAuth or the keychain. On a host without that, each read fails and the note says there is none.

## Where things land

Under `~/.claude/run/outside-read/` (`CLAUDE_OUTSIDE_READ_DIR` overrides it):

- `<session id>/<UTC time>.md` is one note per read. A read that could not be made leaves a one-line note saying so.
- `<session id>/pending.json` is written when a real note lands and atomically claimed and removed on first `PostToolUse` delivery by `hooks/PostToolUse/outside-read-deliver.js`.
- `<session id>/state.json` is the state kept from the newest read whose last line the script could read: when, which note, the session's working folder, `on course` or `gap`, and the count.
- `reads.log` has one JSON line when a read starts and one when it ends: `written`, `failed` or `skipped`, the reason, seconds, `caller_model`/`caller_family`, `requested_model`/`effort`, the model that served it, per-rung `attempts` on multi-rung chains, its tokens, how many earlier notes the reader was shown, and the state and count kept from it (`"state": null` when the answer had no last line the script could read). On-demand `bin/hov-advise` consults also append single-line completion entries tagged with `"kind": "advise"` (filter on `.kind != "advise"` when querying passive `outside-read` rows only).

A summary line that names a note with no `started` line in the log means the hook never ran; a `started` line with no ending means the reader died.

## What a read costs

One request per compaction. The first live reads (2026-11-30, twelve of them) took 16,000 to 56,000 input tokens and 20 to 96 seconds each.

The hook fires more often than the session compacts. A session's helpers compact too, and for those firings Claude Code gives the hook the lead session's id and transcript path, with the helper's id in `agent_id`. They start no read and add no line. On the first day, before that check, 31 of 96 reads were started by a helper's compaction, and each told the helper to open the lead's note. A firing is also not always followed by a summary that names the note (10 of those 96 were named by none). Until a compaction lands the session has not seen its last note, so a later firing points at that note and starts nothing. `<session id>/last.json` records the last real read; a failed read is not shared and is tried again, and after ten minutes of new work with no compaction the session is read afresh.

## Limits

- Email addresses are replaced with `[address]`. Nothing else is redacted beyond the host's own patterns.
- When `model` is unset, the read goes to whatever model the host's default route serves; setting `model` pins an explicit reviewer (for example, a fast cross-family frontier model so adapter-only or slow local defaults never receive tool-less reads). That can be a different provider from the one the session itself runs on, so the operator's messages, the session's recent record, mechanical workspace/check anchors (git status, recent check commands, active files — filtered by `drop_agent_lines_matching` and `skip_path_contains`) and the reader's earlier notes go there too.
- A read typically takes 15–90 seconds while an automatic compaction finishes in under a second. When the note finishes, `hooks/PostToolUse/outside-read-deliver.js` atomically claims `pending.json` and delivers the unread note once on the next tool call (skipping subagents, notes already opened with `Read`, and markers older than two hours). If the session stops without making another tool call after the reader finishes, the note stays unread on disk. `reads.log` shows when each read started and ended, to compare with when the session resumed.
- A helper's compaction and a session nobody typed to get no read.
- The note catches drift a session would agree with once asked. It does not out-argue a session that has already heard the question from its operator and said no.
- A session acts soonest on a question it can settle by going to look. Among the notes delivered on 2026-11-30 and 2026-12-01 (22 sessions), "what is our rank on each board" and "are our own polls the load" each got a lookup and an answer within half an hour. An open question fared worse: one session was asked about the same quality gap in six notes and wrote no answer to any of them until its closing report. That is why the reader is told to word its question so a look answers it.
- That wording can shrink the question. On a stalled contest session's record, cut a minute before its operator pushed it to aim higher, two drafts of the instruction asked for a rules lookup in five of five tries, the second of them already saying "ask the largest such thing you can see". One more sentence was then added: look first at a claim that nothing more can be done while someone else is ahead. With it, three of three tries challenged the session's "no lever left", against one of three with the first day's wording. The sentence was written on that same record, so the count is fitted, not a test, and it shows what a note would say, not what the session would do with it: the operator's own pushes had not changed that session's course.
- What a session is told to do with a note changed on 2026-12-01, and the new wording is untested. Until then every note ended "answer its last question in a sentence or two and say whether the step you were about to take still stands". The reader words its question so that a look answers it, and that line let the session answer from where it sat: of the 79 notes measured above, 53 were followed by a lookup that changed nothing or by nothing different, and the session this was built in stood at nineteen notes running on one gap. The line now asks for a look or a try and for what it changed. It may only add lookups: most questions ask for one (57 of the 79), and a look paid off no more often than a try (9 of 57 against 3 of 22 among the 12), though in 8 of the 12 what the session then did was try something new. Judge it by the measure above (notes after which the session did something it had not planned and that turned something up: 12 of 79 before the change) over the notes delivered after it, with lookups that changed nothing as the counter-number.
- A session can act on a note without saying so in what it writes to the operator. The reader cannot see that and raises the gap again. Its earlier notes show it that it is repeating itself, not that the session acted.
- The reader sees only the latest stretch, so "never" and "still" in a note are guesses. It is told to say "in this stretch".
- The kept count is the reader repeating itself, not proof that the session ignored it. In the notes behind the levels, one session stood at nine while its newest note said the stretch "finally starts on" the work the notes had asked for. A session can also move between several gaps, each raised a few times; the reader counts the one its newest note raises.
- The kept state changes only at a compaction, so the status line shows what was true at the last one. A read that fails, or whose answer has no last line the script can read, leaves the state as it was.
- Nothing has yet measured whether a session at six or more does better when it is replaced. The nearest evidence is a replay on 2026-11-24, where nine of nine fresh sessions given a stalled session's goal and board carried on where the long session had stopped. In the field, five fresh leads or joiners had been put on two stalled contest results by 2026-12-01 and none had moved them, but both results stood at or above the best published one, so that cannot tell a rut from a ceiling. So `start fresh` is advice, not a finding; `STATUSLINE_GAP_FRESH` set high keeps the count and drops the words.
- `on course` is one read's verdict. Of three moments a note had called on course, one came back as a gap on both of two re-reads.

## By hand

`node hooks/lib/outside-read.js build <transcript.jsonl>` prints what the reader would be given for one session.

`node hooks/lib/outside-read.js states` prints one line per session that has a kept state, the most-raised gap first, with the time of the read, the session id and its working folder. It is the state the status line draws from, for every session at once, and it also lists the counts of one and two that the status line leaves undrawn.
