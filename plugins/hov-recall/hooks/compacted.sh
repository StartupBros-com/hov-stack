#!/bin/sh
# After a compaction, tell the agent that the details the summary dropped can be looked up.
# What this prints goes into the agent's context. Any failure prints nothing.

# hov-stack's own setup already says this.
[ ! -e "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/SessionStart/compact-recall.js" ] || exit 0

root=$(CDPATH='' cd "${0%/*}/.." && pwd) || exit 0
if ! sh "$root/bin/recall" --python 2>/dev/null; then
  echo '{"systemMessage": "The hov-recall plugin needs Python 3.8 or later and found none, so your agent cannot look up what this compaction dropped."}'
  exit 0
fi
# A plugin's commands come last on PATH, so another program called recall would win.
recall=recall
other=$(command -v recall) && [ "$other" != "$root/bin/recall" ] && recall="\"$root/bin/recall\""
# On Windows an agent can have PowerShell beside it, which does not know this command.
case $(uname) in MINGW* | MSYS* | CYGWIN*) with=' with the Bash tool' ;; *) with= ;; esac
# -s comes first so that "don't ask again" covers every lookup, not only ones that start with the same word.
cat <<NOTE
This session was just compacted. The summary above leaves out most exact details. Before you state or rely on an exact path, ID, number, link or command, or on what the user said, and it is not in front of you, run \`$recall -s WORDS\`$with first. It searches this session's full transcript and prints short dated passages (\`$recall -u WORDS\` for only what the user typed). If it is not there either, say so rather than guess.
NOTE
