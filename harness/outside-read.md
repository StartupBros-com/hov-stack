# Outside read at compaction

A long session drifts from what its operator asked, and the summary it writes for itself at each compaction carries the drift into the next window. An outside read is a second opinion from a reader that has never seen the work.

It is off unless a host turns it on. Code: `hooks/lib/outside-read.js`, started by `hooks/PreCompact/compact-preserve.js`.

## What happens at a compaction

1. The PreCompact hook starts one reader in the background and returns. It never blocks a compaction.
2. The reader gets three things about the session and nothing else:
   - every message the operator typed, word for word;
   - the most recent 60,000 characters of what the session wrote and ran, with tool output and the session's own summaries left out;
   - its own newest six notes on the session, so each note adds something. Every read starts blank, and without them one session was asked about the same gap in six notes in ninety minutes.
3. In one request on the host's default model, it writes at most 150 words in the operator's first person: the outcome the operator wants (quoted), what the session spent the stretch on, the gap between the two or "on course", and one question. The question looks past the task list to the problem (something the work takes as settled, or never mentions, that could matter more than everything it is adjusting) and is worded so the session answers it by going to look or by a few minutes' try.
4. The hook also adds one line to the compaction instructions, so the summary opens by naming the note. The next window opens the note and answers its question before it resumes.

A manual `/compact` with the user's own focus starts no reader, like the preserve list.

## The note is a guess

The note is written in the operator's voice and read by a session that has every tool. So the script, not the model, writes a header on it: it is not a message from the operator, it approves nothing, and no spend, send, merge or delete rests on it. The summary line says the same. The model's text is cut at 1,500 characters. The reader is also told that a note asks and only the operator answers: where the session is waiting on a go, the note names the wait and gives none. The first day's notes showed why: on a session that had asked whether to send, the reader answered yes in both of two tries ("Yes. That was the point of my go." and "Yes, send as soon as the capture finishes."); with that instruction, neither of two tries did.

## Turning it on

Put `outside-read.json` in the host overlay (`$HOV_STACK_OVERLAY`, else `${XDG_CONFIG_HOME:-~/.config}/hov-stack`). `config/outside-read.example.json` shows the shape.

| Key | Meaning |
| --- | --- |
| `enabled` | `true` turns reads on. Anything else, or no file, leaves the hook exactly as it was. |
| `skip_path_contains` | A session is never read when its working folder or its transcript path contains one of these strings. |
| `drop_agent_lines_matching` | Case-insensitive patterns. A matching line of the session's own text never reaches the reader. |
| `drop_operator_messages_matching` | Case-insensitive patterns. A matching operator message never reaches the reader. Default: `password`, `passphrase`. |

The hook reads the file at each compaction, so a change reaches sessions that are already running.

The reader runs `claude -p --bare`, which takes API-key or proxy auth and never reads OAuth or the keychain. On a host without that, each read fails and the note says there is none.

## Where things land

Under `~/.claude/run/outside-read/` (`CLAUDE_OUTSIDE_READ_DIR` overrides it):

- `<session id>/<UTC time>.md` is one note per read. A read that could not be made leaves a one-line note saying so.
- `reads.log` has one JSON line when a read starts and one when it ends: `written`, `failed` or `skipped`, the reason, seconds, the model that served it, its tokens and how many earlier notes the reader was shown.

A summary line that names a note with no `started` line in the log means the hook never ran; a `started` line with no ending means the reader died.

## What a read costs

One request per compaction. The first live reads (2026-11-30, twelve of them) took 16,000 to 56,000 input tokens and 20 to 96 seconds each.

The hook fires more often than the session compacts. A session's helpers compact too, and for those firings Claude Code gives the hook the lead session's id and transcript path, with the helper's id in `agent_id`. They start no read and add no line. On the first day, before that check, 31 of 96 reads were started by a helper's compaction, and each told the helper to open the lead's note. A firing is also not always followed by a summary that names the note (10 of those 96 were named by none). Until a compaction lands the session has not seen its last note, so a later firing points at that note and starts nothing. `<session id>/last.json` records the last real read; a failed read is not shared and is tried again, and after ten minutes of new work with no compaction the session is read afresh.

## Limits

- Email addresses are replaced with `[address]`. Nothing else is redacted beyond the host's own patterns.
- The read goes to whatever model the host's default route serves. That can be a different provider from the one the session itself runs on, so the operator's messages, the session's recent record and the reader's earlier notes go there too.
- A read takes one to three minutes and an automatic compaction can finish in under a second. The summary line tells the session to look again over its next few steps; a note that arrives after that is not opened. `reads.log` shows when each read started and ended, to compare with when the session resumed.
- A helper's compaction and a session nobody typed to get no read.
- The note catches drift a session would agree with once asked. It does not out-argue a session that has already heard the question from its operator and said no.
- A session acts soonest on a question it can settle by going to look. Among the notes delivered on 2026-11-30 and 2026-12-01 (22 sessions), "what is our rank on each board" and "are our own polls the load" each got a lookup and an answer within half an hour. One session carried on past an open "what makes what we publish fall short of the best?", and made the comparison within the hour when the next note asked "has anyone set it beside the best outside piece?". That is why the reader is told to word its question that way.
- That wording can shrink the question. On a stalled contest session's record, cut a minute before its operator pushed it to aim higher, the first form of the instruction asked for a rules lookup in five of five tries. So the reader is also told to ask the largest thing it can see, and to look first at a claim that nothing more can be done while someone else is ahead. With that, three of three tries challenged the session's "no lever left", against one of three with the first day's wording. The wording was adjusted on that same record, so the count is fitted, not a test, and it shows what a note would say, not what the session would do with it: the operator's own pushes had not changed that session's course.
- A session can act on a note without saying so in what it writes to the operator. The reader cannot see that and raises the gap again. Its earlier notes show it that it is repeating itself, not that the session acted.
- The reader sees only the latest stretch, so "never" and "still" in a note are guesses. It is told to say "in this stretch".

## By hand

`node hooks/lib/outside-read.js build <transcript.jsonl>` prints what the reader would be given for one session.
