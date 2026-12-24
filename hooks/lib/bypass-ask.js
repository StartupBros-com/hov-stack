'use strict';
/**
 * The approval question for a shell command, for the guards that ask about one.
 *
 * In bypass mode Claude Code skips a PreToolUse hook's `ask` and runs the command
 * when the command also writes to one of its protected paths (`.claude`, `.git`,
 * `.vscode`, `.bashrc`, `.mcp.json` ...) or to /dev/stderr; a `deny` holds. Seen
 * on 2.1.283, 2.1.353 and 2.1.358. The target can sit behind a variable or a
 * `cd`, so any command that also writes a file is refused, with what to do to be
 * asked. Delete this module, and call ask(), when Claude Code honours the `ask`
 * there. The list: https://code.claude.com/docs/en/permission-modes#protected-paths
 */

const { ask, deny } = require('./pretooluse-decision');
const { fileWrite } = require('./heredoc-scan');

/** ask(reason), or a refusal when the question would be skipped. `input` is the hook payload. */
function askShell(reason, input) {
  const command = input?.tool_input?.command;
  const found = input?.permission_mode === 'bypassPermissions' && typeof command === 'string' ? fileWrite(command) : null;
  if (!found) return ask(reason);
  return deny(
    'In bypass mode Claude Code can skip this approval question when the command also writes a file ' +
    `(here: ${found}), so this was refused, not asked. Run it again as its own command without that part; ` +
    `its output comes back in the result. ${reason}`,
  );
}

module.exports = { askShell };
