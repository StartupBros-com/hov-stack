#!/usr/bin/env node
'use strict';
/**
 * PostToolUse Hook: deterministic delivery of finished outside-read notes.
 *
 * Ceremony Test (HARNESS.md, Doctrine -> Evidence regime):
 *   consumer     the main session after a compaction, on the first tool call
 *                that runs after the detached outside reader finishes (~15-38s).
 *   gate         none. Read-only advisory context injection; never blocks a tool.
 *   defect       OBSERVED 2026-12 (harness/outside-read.md -> Limits): automatic
 *                compaction finishes in <1s while the detached Astra outside read
 *                takes 15-38s. Relying on the compacted summary to remember to
 *                open the note later drops notes on busy stretches.
 *   delete-when  Claude Code natively supports post-compaction async hook
 *                context delivery or outside-read is retired.
 *
 * Fast path: one fs.existsSync() stat on <stateDir>/<session_id>/pending.json.
 * Concurrency: atomic rename of pending.json -> pending.<pid>.<ts>.<rand>.claimed
 * so parallel tool calls in the same turn never deliver the same note twice.
 * Safety: ignores subagents (agent_id or /subagents/ transcript), ignores
 * outside-read child processes, enforces lstat non-symlink + size checks on both
 * pending.json and the note, enforces directory + timestamp-filename containment,
 * fails closed on missing/malformed/stale (>2h) timestamps, and skips if this
 * very PostToolUse was Read of that note file.
 */

const fs = require('node:fs');
const path = require('node:path');
const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');
const { CHILD_MARKER, NOTE_HEAD, PENDING_FILE, SESSION_ID, stateDir } = require('../lib/outside-read-paths');

const MAX_PENDING_AGE_MS = 2 * 60 * 60 * 1000;
const MAX_FUTURE_SKEW_MS = 5 * 60 * 1000;
const MAX_PENDING_BYTES = 4 * 1024;
const MAX_NOTE_BYTES = 8 * 1024;
const NOTE_NAME_RE = /^\d{8}T\d{6}Z\.md$/;

function isRegularDir(p) {
  try {
    const st = fs.lstatSync(p);
    return st.isDirectory();
  } catch {
    return false;
  }
}

function isRegularFile(p) {
  try {
    const st = fs.lstatSync(p);
    return st.isFile();
  } catch {
    return false;
  }
}

function readSmallRegularFile(filePath, maxBytes) {
  let flags = fs.constants.O_RDONLY;
  if (fs.constants.O_NOFOLLOW) flags |= fs.constants.O_NOFOLLOW;
  if (fs.constants.O_NONBLOCK) flags |= fs.constants.O_NONBLOCK;
  let fd = -1;
  try {
    fd = fs.openSync(filePath, flags);
    let ok = false;
    {
      // ScriptC 0.5.2 throws SC1101 if a Stats object escapes into an untyped local.
      const st = fs.fstatSync(fd);
      ok = st.isFile() && st.size > 0 && st.size <= maxBytes;
    }
    if (!ok) return null;
    const buf = Buffer.alloc(maxBytes + 1);
    let total = 0;
    while (total < buf.length) {
      const n = fs.readSync(fd, buf, total, buf.length - total, null);
      if (n <= 0) break;
      total += n;
    }
    if (total === 0 || total > maxBytes) return null;
    return buf.toString('utf8', 0, total);
  } catch {
    return null;
  } finally {
    if (fd >= 0) {
      try {
        fs.closeSync(fd);
      } catch {
        // Ignore close errors.
      }
    }
  }
}

function sameResolvedPath(a, b) {
  try {
    if (fs.realpathSync(a) === fs.realpathSync(b)) return true;
  } catch {
    // Fall back to lexical resolution.
  }
  return path.resolve(a) === path.resolve(b);
}

function readPendingAndDeliver(input, env, now) {
  if (env[CHILD_MARKER]) return null;
  if (!input || typeof input !== 'object') return null;
  // Subagents carry the lead's session_id with agent_id set (or a /subagents/ transcript): never deliver lead notes to them.
  if (input.agent_id) return null;
  const transcript = typeof input.transcript_path === 'string' ? input.transcript_path : '';
  if (transcript && transcript.split(path.sep).includes('subagents')) return null;

  let session = typeof input.session_id === 'string' ? input.session_id : '';
  if (!session && transcript) {
    session = path.basename(transcript, '.jsonl');
  }
  if (!SESSION_ID.test(session)) return null;

  const dir = path.join(stateDir(env), session);
  if (!isRegularDir(dir)) return null;
  const pendingFile = path.join(dir, PENDING_FILE);
  if (!isRegularFile(pendingFile)) return null;

  const claimed = path.join(dir, `pending.${process.pid}.${now}.${Math.floor(Math.random() * 1e9)}.claimed`);
  try {
    fs.renameSync(pendingFile, claimed);
  } catch {
    // Lost race to a parallel PostToolUse in the same turn, or file vanished.
    return null;
  }

  try {
    const rawPending = readSmallRegularFile(claimed, MAX_PENDING_BYTES);
    if (!rawPending) return null;

    let pending;
    try {
      pending = JSON.parse(rawPending);
    } catch {
      return null;
    }
    if (!pending || typeof pending !== 'object' || typeof pending.note !== 'string') return null;

    // Fail closed on missing, unparseable, stale (>2h), or far-future timestamps.
    if (typeof pending.at !== 'string') return null;
    const parsedAt = Date.parse(pending.at);
    if (!Number.isFinite(parsedAt) || now - parsedAt > MAX_PENDING_AGE_MS || parsedAt > now + MAX_FUTURE_SKEW_MS) {
      return null;
    }

    // Containment: note must live directly inside this session's state dir with a timestamp filename.
    const notePath = pending.note;
    if (path.dirname(notePath) !== dir || !NOTE_NAME_RE.test(path.basename(notePath))) return null;

    // If this very tool call was a full Read on the note file itself, no need to duplicate it.
    if (input.tool_name === 'Read') {
      const inp = input.tool_input && typeof input.tool_input === 'object' ? input.tool_input : null;
      const readTarget = inp && typeof inp.file_path === 'string' ? inp.file_path : '';
      const isPartial = inp && ((typeof inp.offset === 'number' && inp.offset > 1) || typeof inp.limit === 'number');
      if (readTarget && !isPartial && sameResolvedPath(readTarget, notePath)) return null;
    }

    const rawBody = readSmallRegularFile(notePath, MAX_NOTE_BYTES);
    if (!rawBody) return null;
    const body = rawBody.trim();
    if (!body.startsWith(NOTE_HEAD)) return null;

    return JSON.stringify({
      hookSpecificOutput: {
        hookEventName: 'PostToolUse',
        additionalContext: `An outside-read note finished for this session (${notePath}):\n\n${body}`,
      },
    });
  } finally {
    try {
      fs.unlinkSync(claimed);
    } catch {
      // Already cleaned up.
    }
  }
}

function run(rawInput, env = process.env, now = Date.now()) {
  if (env[CHILD_MARKER]) return rawInput;
  if (!fs.existsSync(stateDir(env))) return rawInput;
  try {
    // Fail closed on truncated/malformed JSON (>1 MiB tool_response): pending.json stays
    // unclaimed for the next normal tool call so a subagent whose agent_id fell past the
    // 1 MiB cut can never claim and consume the lead session's note.
    const input = JSON.parse(rawInput);
    const out = readPendingAndDeliver(input, env, now);
    return out || rawInput;
  } catch {
    return rawInput;
  }
}

if (require.main === module) {
  const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
  writeHookOutput(run(raw, process.env), raw);
}

module.exports = { MAX_FUTURE_SKEW_MS, MAX_NOTE_BYTES, MAX_PENDING_AGE_MS, MAX_PENDING_BYTES, run };
