'use strict';
/**
 * The approval question for a shell command, for the guards that ask about one.
 *
 * In bypass mode Claude Code (2.1.354 on) skips a PreToolUse hook's `ask` and
 * runs the command when the same command also writes a file; a `deny` holds. So
 * that case alone is refused, with what to do to be asked. Delete this module,
 * and call ask(), when Claude Code honours a hook's `ask` again in bypass mode.
 */

const { ask, deny } = require('./pretooluse-decision');
const { fileWrite } = require('./heredoc-scan');

/** ask(reason), or a refusal when the question would be skipped. `input` is the hook payload. */
function askShell(reason, input) {
  const command = input?.tool_input?.command;
  const found = input?.permission_mode === 'bypassPermissions' && typeof command === 'string' ? fileWrite(command) : null;
  if (!found) return ask(reason);
  return deny(
    'Claude Code skips the approval question in bypass mode when a command also writes a file ' +
    `(here: ${found}), so this was refused, not asked. Run it again as its own command without that part; ` +
    `its output comes back in the result. ${reason}`,
  );
}

module.exports = { askShell };
