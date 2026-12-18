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
const MAX_PENDING_BYTES = 4 * 1024;
const MAX_NOTE_BYTES = 16 * 1024;
const NOTE_NAME_RE = /^\d{8}T\d{6}Z\.md$/;

function readPendingAndDeliver(input, env, now) {
  if (env[CHILD_MARKER]) return null;
  if (!input || typeof input !== 'object') return null;
  // Subagents carry the lead's session_id with agent_id set (or a /subagents/ transcript): never deliver lead notes to them.
  if (input.agent_id) return null;
  const transcript = typeof input.transcript_path === 'string' ? input.transcript_path : '';
  if (transcript && transcript.split(path.sep).includes('subagents')) return null;

  const session = typeof input.session_id === 'string' ? input.session_id : '';
  if (!SESSION_ID.test(session)) return null;

  const dir = path.join(stateDir(env), session);
  const pendingFile = path.join(dir, PENDING_FILE);
  if (!fs.existsSync(pendingFile)) return null;

  const claimed = path.join(dir, `pending.${process.pid}.${now}.${Math.floor(Math.random() * 1e9)}.claimed`);
  try {
    fs.renameSync(pendingFile, claimed);
  } catch {
    // Lost race to a parallel PostToolUse in the same turn, or file vanished.
    return null;
  }

  try {
    // Verify claimed marker is a small regular file, not a symlink or FIFO.
    let okPending = false;
    try {
      const pStat = fs.lstatSync(claimed);
      okPending = pStat.isFile() && pStat.size > 0 && pStat.size <= MAX_PENDING_BYTES;
    } catch {
      return null;
    }
    if (!okPending) return null;

    let pending;
    try {
      pending = JSON.parse(fs.readFileSync(claimed, 'utf8'));
    } catch {
      return null;
    }
    if (!pending || typeof pending !== 'object' || typeof pending.note !== 'string') return null;

    // Fail closed on missing, unparseable, or stale (>2h) timestamps.
    if (typeof pending.at !== 'string') return null;
    const parsedAt = Date.parse(pending.at);
    if (!Number.isFinite(parsedAt) || now - parsedAt > MAX_PENDING_AGE_MS) return null;

    // Containment: note must live directly inside this session's state dir with a timestamp filename.
    const notePath = pending.note;
    if (path.dirname(notePath) !== dir || !NOTE_NAME_RE.test(path.basename(notePath))) return null;

    // If this very tool call was Read on the note file itself, no need to duplicate it.
    if (input.tool_name === 'Read') {
      const readTarget = input.tool_input && typeof input.tool_input.file_path === 'string'
        ? input.tool_input.file_path
        : '';
      if (readTarget && path.resolve(readTarget) === path.resolve(notePath)) return null;
    }

    let okSize = false;
    try {
      // ScriptC 0.5.2 throws SC1101 if a Stats object escapes into an untyped local.
      const stat = fs.lstatSync(notePath);
      okSize = stat.isFile() && stat.size > 0 && stat.size <= MAX_NOTE_BYTES;
    } catch {
      return null;
    }
    if (!okSize) return null;

    const body = fs.readFileSync(notePath, 'utf8').trim();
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
  try {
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

module.exports = { MAX_NOTE_BYTES, MAX_PENDING_AGE_MS, MAX_PENDING_BYTES, run };
