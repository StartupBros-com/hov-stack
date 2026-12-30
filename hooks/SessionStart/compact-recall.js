#!/usr/bin/env node
/**
 * SessionStart Hook (matcher `compact`): say that the dropped details can be looked up.
 *
 * Claude Code ends a compaction summary with the transcript's path and nothing says to use it.
 * Measured 2026-12-29 on our own sessions, one random compaction each, on 49 exact paths, commits
 * and links that the summary had dropped and the session later needed. Right answers, without -> with:
 *                      asked directly   asked as ordinary work
 *   claude-opus-5-6      34 -> 49            36 -> 47
 *   claude-sonnet-5-6    32 -> 46            31 -> 43
 * Details still in context stayed 30 of 30 and the user's own instructions 24 of 24. A note that
 * named only the file did about as well, but agents searched it with grep: their slowest tenth of
 * lookups took 40 s against 15 s, and four of them ran out the clock. The test box had no GitHub login, so
 * agents with one may recover more by themselves than the left-hand numbers say.
 *
 *   consumer     the agent that goes on after a compaction. Other chats never see it.
 *   gate         none: any error prints nothing.
 *   delete-when  Claude Code looks up dropped details by itself.
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { writeHookOutput } = require('../lib/hook-output');

const NOTE = 'This session was just compacted. The summary above leaves out most exact details. Before you state '
  + 'or rely on an exact path, ID, number, link or command, or on what the user said, and it is not in front of you, '
  + "run `recall WORDS` first. It searches this session's full transcript and prints short dated passages "
  + '(`recall -u WORDS` for only what the user typed). If it is not there either, say so rather than guess.';

function onPath(name, env) {
  return (env.PATH || '').split(path.delimiter).some((dir) => {
    if (!dir || dir.startsWith('/mnt/')) return false;
    try {
      fs.accessSync(path.join(dir, name), fs.constants.X_OK);
      return true;
    } catch {
      return false;
    }
  });
}

function run(rawInput, env = process.env) {
  try {
    const input = JSON.parse(rawInput);
    if (input.source !== 'compact') return rawInput;
    // The command may not be linked on this host: name the copy beside this hook instead.
    const here = path.resolve(__dirname, '..', '..', 'bin', 'recall.py');
    let note = NOTE;
    if (!onPath('recall', env)) {
      if (!fs.existsSync(here)) return rawInput;
      note = note.replaceAll('`recall ', `\`${here} `);
    }
    return JSON.stringify({ hookSpecificOutput: { hookEventName: 'SessionStart', additionalContext: note } });
  } catch {
    return rawInput;
  }
}

module.exports = { run };

if (require.main === module) {
  let raw = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (c) => { raw += c; });
  process.stdin.on('end', () => writeHookOutput(run(raw), raw));
}
