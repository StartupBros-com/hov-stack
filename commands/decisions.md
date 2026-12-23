---
description: List the decisions the agent made in this session that you did not ask for, least confident first
argument-hint: "[what to limit it to]"
disable-model-invocation: true
---

List the decisions you made in this session that the operator did not specify or approve, least confident first. Write each one for someone who has seen none of the work: what sets it off, what happens now, what the other choice would have done, and what you recommend.

Cover the whole session, from its first message. A compaction summary drops decisions, so if this session was compacted, go back through its transcript (`projects/*/${CLAUDE_SESSION_ID}.jsonl` in `~/.claude`, or in `$CLAUDE_CONFIG_DIR` if that is set) for everything before the summary. A problem you found and left alone counts as a decision. Say which ones you never told the operator about.

This is a list for the operator to answer, not work to start: change nothing until they reply.
