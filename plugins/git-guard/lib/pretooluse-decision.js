'use strict';
/**
 * Shared PreToolUse decision builders (current hook-output schema).
 *
 * The legacy top-level {decision:'block'/'approve'} form is deprecated for
 * PreToolUse in favour of hookSpecificOutput.permissionDecision. Centralised
 * here so a typo can't silently revert one guard to the old schema — every
 * PreToolUse guard emits byte-identical, correct JSON. (Stop / PostToolUse
 * events still use the top-level `decision` field and must NOT use these.)
 */

function decision(permissionDecision, reason) {
  return JSON.stringify({
    hookSpecificOutput: {
      hookEventName: 'PreToolUse',
      permissionDecision,
      permissionDecisionReason: reason,
    },
  });
}

// ---------------------------------------------------------------------------
// Denial logging (papercuts)
//
// A PreToolUse denial reaches NO post-hook: probed live, git-guard and dcg both
// deny and neither PostToolUse, PostToolUseFailure nor PermissionRequest ever
// dispatches. So guard blocks — the 4th most common friction class in the 30-day
// sweep (66 sessions, 53 projects) — are structurally invisible to the papercut
// hook and always will be. A guard that wants to be counted must log itself.
//
// Hooking it here rather than at each call site means every guard using this
// module is covered by one implementation instead of N copies.
//
// Context is module-level mutable state, which is safe ONLY because each hook
// invocation is a fresh, single-shot node process handling exactly one tool call
// — there is no second call to cross-talk with. The require is LAZY and inside a
// try/catch so a broken papercut-log.js can never stop a guard from enforcing.
// ---------------------------------------------------------------------------

let denyContext = null;

/**
 * Call once from a guard's run() so denials can be attributed. Optional.
 * Pass `guard` (this file's own name, minus `.js`) — it becomes the signature
 * directly, so a guard's denial never depends on its prose matching a regex.
 */
function setDenyContext(ctx) {
  denyContext = ctx || null;
}

function logDeny(reason) {
  if (!denyContext) return;
  try {
    // eslint-disable-next-line global-require
    const { logDenial } = require('../PostToolUseFailure/papercut-log.js');
    logDenial({
      guard: denyContext.guard,
      cwd: denyContext.cwd,
      sessionId: denyContext.sessionId,
      agentId: denyContext.agentId,
      tool: denyContext.tool,
      command: denyContext.command,
      reason,
    });
  } catch {
    // Enforcement must never depend on logging. Swallow everything.
  }
}

/** Block a tool call. */
const deny = (reason) => {
  logDeny(reason);
  return decision('deny', reason);
};

/** Auto-approve a tool call (escape hatches / documented recovery paths). */
const allow = (reason) => decision('allow', reason);

// Programs whose presence makes Claude Code skip a hook's `ask` in bypass mode.
const WRITERS = new Set(['mkdir', 'touch', 'cp', 'mv', 'rm', 'rmdir', 'sed', 'tee']);
const TOKEN = /\$'|\)#|<<<|<<|\\[\s\S]|'[^']*'|"[^"\\]*(?:\\[\s\S][^"\\]*)*"|(?<![^\s;&|()<>]|\\\s)#[^\n]*|[\s\S]/g;

/**
 * May this shell command write a file? Errs toward yes. Quoted text does not
 * count, except a quoted plain word ("rm", "/dev/null"). Where the quoting
 * cannot be read for certain, any `>` or writer's name counts.
 */
function mayWriteFile(command) {
  let bare = '';
  let certain = true;
  for (const [token] of command.matchAll(TOKEN)) {
    const first = token[0];
    if (token === "$'" || token === ')#' || token === '<<' || token === '"' || token === "'") certain = false;
    else if (token.length === 1 || token === '<<<') bare += token;
    else if (first === '\\') {
      if (token[1] === '"' || token[1] === "'") certain = false;
      else if (token[1] !== '\n') bare += token[1];
    } else if (first === '"' || first === "'") {
      if (first === '"' && !/^"(?:[^\\$`]|\\[^"']|\$(?!\())*"$/.test(token)) certain = false;
      const text = token.slice(1, -1);
      bare += /^[\w./-]*$/.test(text) ? text : 'q';
    }
  }
  if (certain) {
    bare = bare.replace(/&?>[>|]?[ \t]*\/dev\/null(?![^\s;&|()<>])|>&[ \t]*(?:\d+|-)(?![^\s;&|()<>])/g, ' ');
  } else {
    bare = command.replace(/\\\n/g, '').replace(/['"\\]/g, '');
  }
  return bare.includes('>')
    || bare.split(/[\s;&|()<>`$]+/).some((word) => WRITERS.has(word.slice(word.lastIndexOf('/') + 1)));
}

const SKIPPED_ASK = 'Claude Code skips the approval question in bypass mode when the same command also ' +
  'writes a file, so this was refused, not asked. Run it again as its own command with no redirect to a ' +
  'file and no mkdir, touch, cp, mv, rm, sed or tee in it; its output comes back in the result. ';

/**
 * Force the permission prompt. Pass the hook payload as `input` for a shell
 * command: in bypass mode Claude Code (2.1.354 on) skips a hook's `ask` and
 * runs the call when the command also writes a file, so that is denied instead.
 * A payload without permission_mode (OMP, agy) still gets `ask`. Remove the
 * refusal when Claude Code honours a hook's `ask` again in bypass mode.
 */
const ask = (reason, input) => {
  const command = input?.tool_input?.command;
  if (input?.permission_mode === 'bypassPermissions' && typeof command === 'string' && mayWriteFile(command)) {
    return deny(SKIPPED_ASK + reason);
  }
  return decision('ask', reason);
};

/**
 * Hard-stop the whole run: `continue:false` halts the session (stopReason is
 * shown to the operator, not the model). Carries an embedded deny so a runtime
 * that ignores `continue` still blocks the tool call rather than failing open.
 */
function hardStop(stopReason, reason) {
  logDeny(reason);
  return JSON.stringify({
    continue: false,
    stopReason,
    hookSpecificOutput: {
      hookEventName: 'PreToolUse',
      permissionDecision: 'deny',
      permissionDecisionReason: reason,
    },
  });
}

module.exports = { deny, allow, ask, mayWriteFile, hardStop, setDenyContext };
