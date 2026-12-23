#!/usr/bin/env node
/**
 * Antigravity CLI (agy) PostToolUse adapter for hooks/PostToolUseFailure/papercut-log.js.
 *
 * agy has no PostToolUseFailure event; tool errors arrive on PostToolUse in
 * `input.error`. This adapter:
 *   - skips successful calls (missing/empty `input.error`)
 *   - skips PreToolUse hook denials and user rejections (guards self-log; denials
 *     are policy enforcement, not tool friction)
 *   - normalizes agy tool names and argument keys to Claude Code's shape so
 *     papercut signatures unify across both harnesses in the shared store
 *   - delegates redaction, signature generation, and atomic O_APPEND writes to
 *     papercut-log.js `record()` + `appendRecord()`
 *   - always emits strict protojson '{}' on stdout and exits 0
 *
 * Note: agy's PostToolUse does not populate `error` for non-zero `run_command`
 * exits; those are captured by scripts/papercut-backfill.js over
 * transcript_full.jsonl.
 */
'use strict';

const papercut = require('../PostToolUseFailure/papercut-log.js');

const MAX_STDIN = 4 * 1024 * 1024;

// PreToolUse denials and interactive user rejections belong to guards/policy,
// not tool friction.
const DENIAL_OR_USER_RE = new RegExp([
  'tool call denied by pre-tool hook:',
  'BLOCKED by \\w',
  '\\b(?:rejected|canceled|cancelled|denied) by (?:the )?user\\b',
  '\\buser (?:rejected|canceled|cancelled|denied)\\b',
].join('|'), 'i');

function translatePayload(input) {
  const tc = input.toolCall && typeof input.toolCall === 'object' ? input.toolCall : {};
  const rawName = typeof tc.name === 'string' ? tc.name : 'unknown';
  const args = tc.args && typeof tc.args === 'object' && !Array.isArray(tc.args) ? tc.args : {};

  let toolName = rawName;
  let toolInput = {};

  if (rawName === 'run_command') {
    toolName = 'Bash';
    toolInput = { command: typeof args.CommandLine === 'string' ? args.CommandLine : '' };
  } else if (rawName === 'read_file') {
    toolName = 'Read';
    toolInput = { file_path: args.Path || args.file_path || '' };
    if (typeof args.StartLine === 'number' && Number.isFinite(args.StartLine)) {
      toolInput.offset = args.StartLine;
      if (typeof args.EndLine === 'number' && Number.isFinite(args.EndLine) && args.EndLine >= args.StartLine) {
        toolInput.limit = args.EndLine - args.StartLine + 1;
      }
    }
  } else if (rawName === 'write_file') {
    toolName = 'Write';
    toolInput = { file_path: args.Path || args.file_path || '' };
  } else if (rawName === 'edit_file') {
    toolName = 'Edit';
    toolInput = { file_path: args.Path || args.file_path || '' };
  } else {
    toolInput = {
      ...args,
      ...(typeof args.Path === 'string' ? { file_path: args.Path, path: args.Path } : {}),
      ...(typeof args.Query === 'string' ? { query: args.Query } : {}),
      ...(typeof args.Url === 'string' ? { url: args.Url } : {}),
    };
  }

  const cwd = (typeof input.cwd === 'string' && input.cwd)
    || (Array.isArray(input.workspacePaths) && typeof input.workspacePaths[0] === 'string' ? input.workspacePaths[0] : '')
    || '';

  return {
    tool_name: toolName,
    tool_input: toolInput,
    error: String(input.error),
    cwd,
    session_id: typeof input.conversationId === 'string' ? input.conversationId : '',
  };
}

function run(rawInput) {
  try {
    const input = JSON.parse(rawInput);
    if (!input || typeof input !== 'object') return '{}';
    if (typeof input.error !== 'string' || !input.error.trim()) return '{}';
    if (DENIAL_OR_USER_RE.test(input.error)) return '{}';

    const translated = translatePayload(input);
    const line = papercut.record(translated);
    if (line) papercut.appendRecord(translated.cwd, line);
  } catch {
    // A logger must never break a session.
  }
  return '{}';
}

module.exports = { run, translatePayload, DENIAL_OR_USER_RE };

if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    if (data.length < MAX_STDIN) data += chunk.slice(0, MAX_STDIN - data.length);
  });
  process.stdin.on('end', () => {
    process.stdout.write(run(data) + '\n');
    process.exit(0);
  });
}
