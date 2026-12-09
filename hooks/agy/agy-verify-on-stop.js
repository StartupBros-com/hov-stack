#!/usr/bin/env node
/**
 * Antigravity CLI (agy) Stop hook adapter for hooks/Stop/verify-on-stop.js.
 *
 * Gates strictly on:
 *   - HOV_AGY_ADAPTER !== '1' (Claude Code owns Stop verification in adapter runs)
 *   - continuationActive !== true (loop safety; one-shot feedback only)
 *   - terminationReason === 'NO_TOOL_CALL' (never block USER_CANCELED, ERROR, etc.)
 *   - fullyIdle !== false (wait until background tasks finish)
 *   - absolute input.cwd (agy runs hooks with process cwd = ~/.gemini/config/)
 *
 * Translates verify-on-stop's {"decision":"block","reason":...} to agy's
 * protojson {"decision":"continue","reason":...}, and passes everything else
 * through as '{}'.
 */
'use strict';

const path = require('node:path');
const verifyOnStop = require('../Stop/verify-on-stop.js');

const MAX_STDIN = 1024 * 1024;

function run(rawInput) {
  if (process.env.HOV_AGY_ADAPTER === '1') return '{}';
  let input;
  try {
    input = JSON.parse(rawInput);
  } catch {
    return '{}';
  }
  if (!input || typeof input !== 'object') return '{}';

  // Loop safety: never re-run on a Stop-hook continuation.
  if (input.continuationActive === true) return '{}';
  // Only verify on normal turn completion; never block cancels, errors, or budget stops.
  if (input.terminationReason && input.terminationReason !== 'NO_TOOL_CALL') return '{}';
  // Do not interrupt while background tasks are still running.
  if (input.fullyIdle === false) return '{}';
  // Require an explicit absolute workspace cwd; never fall back to ~/.gemini/config/.
  if (typeof input.cwd !== 'string' || !path.isAbsolute(input.cwd)) return '{}';

  const claudePayload = JSON.stringify({
    cwd: input.cwd,
    stop_hook_active: Boolean(input.continuationActive),
    transcript_path: typeof input.transcriptPath === 'string' ? input.transcriptPath : '',
    session_id: typeof input.conversationId === 'string' ? input.conversationId : '',
  });

  try {
    const res = verifyOnStop.run(claudePayload);
    if (typeof res === 'string' && res !== claudePayload) {
      const parsed = JSON.parse(res);
      if (parsed && parsed.decision === 'block' && typeof parsed.reason === 'string') {
        return JSON.stringify({ decision: 'continue', reason: parsed.reason });
      }
    }
  } catch {
    // Fail open on any internal error.
  }
  return '{}';
}

module.exports = { run };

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
