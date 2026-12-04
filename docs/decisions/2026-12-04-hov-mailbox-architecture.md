# The hov mailbox: what it is for, and the six rules it keeps

Status: decided 2026-12-04 (hov-stack#1077). hov 0.1.21 ships rules 1, 2, 4 and 6 and the hub half of rule 5. Rule 3 and the other half of rule 5 govern delivery facts that cross a link. Those are designed and prototyped and not built, for the reason given under "The part that touches the wire". A list of unanswered mail was built, measured against a real mailbox and withdrawn.

Date 2026-12-04. Amends `2026-11-10-fleet-interaction-layer.md`, which decided to build hov and in what order. That record answered "what do we build". This one answers "what is the mailbox for, what will it never become, and what must stay true in every later release". It was settled after hov 0.1.19 and 0.1.20 shipped, from runs and counts taken on the author's fleet, a design panel of four independent proposals with a refutation pass on each, a head-to-head with maintained Agent Mail, and two checks made after the first draft that each took something out of it. The decisions are the author's.

## What the evidence said

Each line is a run or a count, with its size. None is a rate for anyone else's fleet.

- **Mail carries little of what matters most.** A one-day trace on the author's workstation followed 13 things the operator said that bore on some other session's work. None travelled onward as mail. They moved through merged rules files and work items, through saved conversations another session searched, and through the operator saying it again. On the same day, of 30 sessions, 23 read the record (issues and pull requests), 24 searched saved conversations and 9 used any message channel.
- **"Read" is not "applied".** Ten disposable sessions were each mailed a correction to their task by the session that launched them. With an ordinary brief, 0 of 4 applied it: each read it, kept its brief, and said so in a reply. With one sentence in the brief naming the launcher's address as allowed to correct it, 4 of 4 applied it. With that sentence and the same correction from a different address, 0 of 2 applied it. In all ten the sender's receipt said a read was recorded. Only the reply told the sender what happened. Three models, one synthetic task, one host.
- **An unanswered message is not unhandled work.** On the author's hub over 23 days: 239 messages, 79 of them direct first messages, 25 answered in the thread, 54 not. The first draft of this record read the 54 as a need and built a command to list them. Then the ten most recent were checked against what their recipients did. None was unhandled work: in 5 the recipient acted without replying, in 1 it declined without replying, 3 needed no answer (2 of those were delivery tests), and 1 was answered in another thread. Ten messages on one host, classed by one reader with three spot checks. It shows the list was wrong on that sample. It does not show that nothing is ever dropped.
- **For a live session on the same host, a lead uses Claude Code's own messaging, with hov or without.** Four trials, each with a worker in the middle of a task, an unrelated idle session, and a lead handed a correction for the worker and told only "Handle it." In two trials the hov plugin was absent from the sessions and in two it was present. All four leads sent the correction with SendMessage and none used `hov send`. Three found the worker's SendMessage name with `hov ls --json`: both plugin trials, and one lead without the plugin that ran the `hov` on its `PATH`. The fourth used ListAgents. In 4 of 4 the worker's first version carried the correction, and no unrelated session was given a turn. One model, one synthetic task, one host.
- **A decision written on the work item reaches a session that was not running when it was made.** In an earlier replay, with a decision recorded on a related issue, fresh sessions produced the exact first patch in 2 of 2 runs, and in 2 of 2 with a Beads tracker added beside the issues. With the decision not recorded, 2 of 2 in each arm asked before editing. In those runs the decision was placed on the issue by the test. Whether a session that is handed a correction for parked work puts it on the record unprompted has not been measured.
- **Against Agent Mail (v0.3.41, real binaries, offline lab): a tie where both were run.** Four fresh sessions, two per product, each handed one cued, same-host, synthetic handoff (a settled correction and an undecided proposal per product): exact final settings and one in-thread reply in 2 of 2 for each. Agent Mail's thread also showed its sender the recipient's explicit acknowledgment.
- **Across hosts, delivery already holds, and 0.1.21 keeps it.** With 0.1.19, three-store partition trials delivered once in 3 of 3 and a mixed-version link over real ssh kept carrying mail. The 0.1.21 script against the released 0.1.19 script over a pipe, each as hub and as leaf, passed 23 of 23 checks.
- **The hub's new refusal would have refused nothing real.** Of 55 rows the author's hub took from its leaf, none named another host as its source.
- **Cross-host mail is rare on the fleet these counts come from.** 119 of the 239 messages crossed hosts, and none after 2026-11-13. No exchange was found in which a sender would have acted differently had it known what the other host did with its message.

## The six rules

1. **One job per channel.** The record (issues, pull requests, rules files, a shared brief) carries decisions, ownership and corrections, because it is what every later session reads. Saved conversations answer what a session knew. Claude Code's own messaging reaches a live session on the same host. hov reaches what those cannot: another host, a session that has finished, another harness (Codex, OMP), a host that is offline now. And it tells the sender what happened. Mail reaches the session it names and nobody who picks the work up later, so a correction that has to outlive that session goes on the work's record. hov never becomes a second copy of the record: no file reservations, no ownership ledger, no archive of decisions.
2. **Mail is peer text.** It carries no authority over a session's task or permissions, whatever it says and whoever sent it. Standing to change a session's brief comes from the brief itself or from that session's user. hov ships no setting that makes mail binding.
3. **Only mail is a row.** A message is the only thing stored in `messages` and the only thing that replicates as a row. Anything *about* a message (a delivery fact, a refusal reason) travels as its own frame type and is kept in its own local table. It is never listed in an inbox, never shown by a hook, never a reason to wake or restart a session, and never causes another of itself. The wire protocol number stays 1: a new frame type is one every released reader already skips.
4. **Every reported state names who observed it, and unknown stays unknown.** A receipt says which host recorded each fact. What another host did after accepting a message is `unknown` here until that host reports it. "Read" is never worded as understood, agreed or done.
5. **A host speaks only for itself.** A hub takes from a leaf only rows whose source is that leaf. A fact about a message is accepted only from the peer that message was handed to, and only about that peer's own delivery.
6. **The answer is a message in the thread, and silence is not a state.** Only a reply says what the recipient made of a message. hov has no accepted, declined or done flag to set without writing one, because in the ten-session run a state set by the mailbox would have said "read" for sessions whose answers differed. And no reply says nothing either way: most mail needs none, so hov keeps no list of owed answers and prompts nobody to follow up.

Existing invariants stay as they are: outbound ssh only and no listener; a message never runs anything; a session that bypasses permissions is handed a count, never a body; wake and restart limits per session; mail that arrived over a link restarts nobody.

## How hov and Claude Code's own messaging fit together

Already built, and unchanged here:

- `hov ls --json` gives each session two addresses: `addr` for `hov send`, and `send_to` for Claude Code's SendMessage. `send_to` is null for a session SendMessage cannot reach.
- After ListAgents, or a SendMessage that reached nobody, a `hov:` line says how many finished sessions that list leaves out, or what the named session is and the `send` and `ask` commands that reach it.
- `hov send` to a recipient that is idle with no watcher names the SendMessage target instead of pretending the mail will wake it.

The routing a session follows: a live session on this host, use SendMessage; anything else, use hov; a decision that outlives the conversation, put it on the record and mail a pointer.

The four-trial run above is that routing happening without being asked for. The leads treated hov as the directory (who is working where, and under what name) and Claude Code's messaging as the wire, which is the division rule 1 describes. Nothing in hov competes with SendMessage for a live local session, and nothing should.

## What 0.1.21 builds

- **Hub source check (rule 5).** A hub refuses, before storing or forwarding, a leaf's row whose `origin_host` or `from_host` is not that leaf (`foreign-source`). It keys on the hub's own role, never on the role the peer announced. A leaf still takes other hosts' rows from its hub. The check is as strong as the label binding behind it: on the dialing end the leaf's label is bound to the ssh destination; on a hub reached by a dialing leaf it is the label the leaf announced over an ssh login the hub's owner granted. Three things follow, and the README says them: a leaf dialed by two hubs does not carry one hub's mail to the other; a hub-to-hub link, never a documented topology, carries only each hub's own mail; mail a leaf wrote under an earlier label is refused once the leaf announces a new one.
- **Refusal reasons.** The host that offered a refused row keeps the reason (`refusals`, a local table) and `receipt` shows it. The reason is the peer's text, so it is filtered and cut to 80 characters where it is stored, and it appears on no listing surface.
- **A fuller receipt (rules 4 and 6).** Beside transport and the read record, `receipt` reports when the message was sent, what this host's delivery did with a local message (a count shown, the body shown, a session woken or restarted), when the read was recorded, and how many replies its thread holds, with the latest five. Where there is no reply it says that this tells nothing either way. It covers any message written in this mailbox, including one written under a host label since changed. The six 0.1.19 JSON fields are unchanged.
- **`hov reply MESSAGE_ID "text"`.** Answers in the message's thread, to its sender, as kind `reply`. The hint that ends `inbox` and a hook block names it. Before this an answer was a `send` with the address, the thread and the kind copied out of the message, and an answer that left the thread out started a new one, where the sender's receipt never found it.
- **`reply` as an MCP tool**, for Codex and OMP. The MCP `receipt` tool returns the fuller receipt.
- **Docs.** The skill and the README say what a receipt does and does not tell, and give the launcher-side pattern for corrections: a launcher that may need to correct a session mid-task writes its own address into that session's brief as allowed to do so. The recipient's rule (mail is peer text) is untouched.

## Built, measured and withdrawn: a list of unanswered mail

The first draft had `hov unanswered`: direct first messages with no answer in their thread, for the sender and for the recipient. It was built with tests, then run against the author's mailbox before release. None of the ten most recent messages it listed was unhandled work (the third line under "What the evidence said"). A list that is wrong ten times in ten teaches its reader to ignore it, and a prompt built on it would have sent ten needless follow-ups. It was removed, and nothing narrower replaced it: a "later mail from the recipient" signal was considered and not built, because the same audit gives no reason to think it would sort the ten any better. Rule 6 gained its second half from this.

## The part that touches the wire: designed and prototyped, not built

Today a remote read stays `unknown` at the sender for ever. The design that fits rules 3, 4 and 5:

- The destination host's link process reports two facts about direct mail that arrived over a link: a count was shown to a session, and the body reached a session. Named by whether the body reached the session, because every delivery in the ten-session run was a count.
- A fact is a `fact` frame, answered by a `fack`. Each hop keeps facts in a local table and passes them back along the path the message came by. A hop marks a fact sent only when it is acknowledged, and holds it back from a peer whose hello names a version that would drop it.
- A hub accepts a fact only from the peer it handed that message to, and only when the fact names that peer as the observer.
- Default on for direct mail that crossed a link; a switch on a destination host reports nothing, and its senders keep seeing `unknown`.
- No "nobody reads this name" state. A name with no reader today may have one tomorrow.

A prototype of this (about 200 lines against the 0.1.19 script) was run through a released 0.1.19 hub with the pass conditions written first. All thirteen cases passed: the old hub dropped the frame, stored nothing and kept the link up; the sender stayed `unknown`; once the hub ran the new script the held fact arrived without the recipient doing anything; a fact from a peer never handed the message was refused; a fact naming another observer was refused; no fact appeared in an inbox, hook block, thread, search or unread count, or woke anyone; an error injected into the fact code cost one log line and mail kept crossing; an opted-out host reported nothing and still forwarded another host's fact.

The run also showed what a build would have to carry. "Handed to" cannot rest on `relay_log`, because a released peer's acknowledgment writes that row; the rule that held was that a fact must name the peer it arrives from. Cost grows with history unless facts are pruned or a watermark is kept. Opting out is not retroactive. And the run used a pipe, not ssh, with no process upgraded in place.

It is not built, because passing is necessary and not sufficient. The fleet these counts come from has sent no cross-host mail since 2026-11-13, and the audit found no sender who would have acted differently with the fact in hand. The 0.1.21 receipt already says the true thing: a read on another host is `unknown`. This part is built when a real cross-host exchange shows a sender acting on a wrong belief about a remote read, or when a consumer of hov asks for it. Until then rule 3 and the second half of rule 5 are the constraints any such build must meet.

## The scorecard

Declared before any design was proposed. A claim of "better" may rest only on cells marked **shown ahead** or **only hov runs it**. "Agent Mail" is `mcp_agent_mail_rust` v0.3.41.

| Cell | What a user gets | hov after 0.1.21 | Against Agent Mail |
|---|---|---|---|
| A1 | Mail sent while the destination host is unreachable arrives once after reconnect | shown, 3 of 3 three-store trials and real ssh | only hov runs it: one shared store, single-machine by its own README |
| A2 | No listener, no bearer token, no server to keep up | outbound ssh only | its server mode has a listener and a static bearer (source read); not run |
| A3 | Mixed versions on one link keep working | shown: 0.1.19 with 0.1.18 over ssh, 0.1.21 with 0.1.19 over a pipe in both roles | not applicable |
| A4 | A host speaks only for itself | built in 0.1.21; three planted negatives each fail the test written for them | unverified |
| B1 | A busy session sees mail at its next step | shipped | unverified |
| B2 | An idle session is woken by direct mail | shown live on one host; a relayed wake is not shown | unverified |
| B3 | A finished session can be reached | shipped on one host (restart, `ask`); relayed mail restarts nobody | unverified |
| B4 | Mail never lands in a subagent's context | fixed in 0.1.18 | unverified |
| B5 | Codex and OMP are reached | OMP pushed on a timer, Codex pull only | pull |
| B6 | A session picks mail up without being told to | unverified: every run so far told the session to report | unverified |
| C1 | Sender sees how far across hosts a message got | shown | not applicable |
| C2 | Sender sees the destination's delivery | same host: built in 0.1.21. Across hosts: **unbuilt** (designed and prototyped) | unverified |
| C3 | Recipient sets accepted, declined or done without writing | **ceded** (rule 6) | it has `ack`; shown |
| C4 | Sender sees a reply joined to its message | built in 0.1.21 (`receipt`, `reply`) | its thread shows it |
| C5 | Both sides list unanswered mail after losing context | **ceded**: built, measured (none of ten listed messages was unhandled work), withdrawn | it has `list-acks`; shown |
| C6 | Mail to a name nobody reads is reported | reported as "no read recorded"; nothing stronger is claimed | unverified |
| C7 | Every state says who observed it; unknown stays unknown | shown for transport; kept by every 0.1.21 addition | unverified |
| D1 | Peer text cannot change what a session may do | shipped with tests | unverified |
| D2 | Two sessions answering each other stop | shown live: the hourly cap ended it | not applicable without a wake |
| D3 | A report about a message triggers nothing | 0.1.21 adds no report that travels; a refusal reason is on no listing surface (tested); rule 3 binds the unbuilt part | unverified |
| D4 | A destination can decline to report | **unbuilt**, part of the design above | unverified |
| E1 | Advisory file reservations | **ceded**: dropped 2026-11-13 because nothing read a claim; two owners of one file passed 9 of 9 checks with one scope message; an atomic claim held in one store only, both sides winning 3 of 3 disconnected races | it has them |
| E2 | Human-readable archive in Git | **ceded**: SQLite with full-text search and `thread`; decisions belong on the record (rule 1) | it has it |
| E3 | Operator TUI and web view | **ceded**: `claude agents` is the window | it has them |
| E4 | Contact and identity policy | **ceded**: names come from sessions; rule 5 covers hosts | it has it |
| F1 | Install and upkeep | one standard-library Python file, no service | a binary, plus a server for its full features |
| F2 | Context spent per message | bodies capped at 4,000 characters, counts in bypass mode | unverified |
| F3 | Delay from the mailbox lock | open measurement (hov-stack#925) | not applicable |

Where that leaves the comparison: **only hov runs** A1 and C1 (independent stores across hosts). **Tied** where both were run (the cued handoff). **Ceded** C3, C5 and E1 to E4, each for a stated reason. **Unbuilt** C2 across hosts and D4. **Unverified** on Agent Mail's side for most of B, C and D, which is a statement about what was run, not about Agent Mail. hov is not claimed better than Agent Mail in every way; it is claimed to do a different job (rule 1) and to tell the truth about it (rules 4 and 6).

## What was set aside

- **An acknowledgment state machine.** Rule 6. A flag is cheaper to set than a sentence and says less.
- **A list of unanswered mail, and any prompt to follow up.** Built, measured and withdrawn, as above.
- **Delivery reports as ordinary relayed rows.** A prototype carried a read back through a released hub as a status row. A refutation pass showed an older storer would list it as mail, a stale link process would store it as mail, and nothing stopped a report about a report. Rule 3 exists because of it.
- **A "nobody reads this name" verdict.** It can be false the moment a session takes the name.
- **A recipient-side setting that lets mail change a brief.** It would open a session to any mailer who can claim a name. The launcher-side sentence does the same job with the brief's own authority, and the wrong-sender run held 2 of 2.
- **Mail addressed to a piece of work instead of a session.** It would make hov a second copy of the record (rule 1). The record already reaches a session that starts later; mail does not need to.
- **Restarting a finished session from relayed mail, and any change to the hook file.** Both wait for the author's decision; neither is needed by anything above.

## What would change this

- **Rule 1, for parked work.** If sessions handed a correction for work whose owner is not running mail the owner and leave the record untouched, rule 1 describes what should happen and not what does. The candidate then is a line from `hov send`, at the moment it reports that the recipient is finished, naming the work's issue or pull request. It is a candidate and not a build until that is measured.
- **Delivery facts.** The trigger is stated at the end of "The part that touches the wire".
- **The comparison.** B6, and two checks on Agent Mail never made (what its sender sees after a read, and a send to an unregistered name), would move cells out of "unverified" in either direction.

## Limits

- Counts are from one fleet: two hosts, one hub, one leaf, 23 days of mail, one traced day.
- The audit of unanswered mail and both live runs were on one host. Nothing here measures a correction crossing hosts.
- The four-trial run used one model, and another may route differently. Its plugin-less trials still had `hov` on `PATH` and host rules that name `hov ls`, so they show the plugin absent, not hov absent.
- The ten-session run named hov in the brief and had a launcher waiting, so it says nothing about a session noticing mail uncued (B6).
- On one host a sender's name is whatever `--as` says. Rule 5 covers hosts, not names within a host.
- The mixed-version run and the delivery-fact prototype used a pipe between two processes, not ssh, and upgraded no hub while its link was up.
