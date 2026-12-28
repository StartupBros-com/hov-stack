'use strict';
/**
 * Whether this checkout's own copy of hov-guard runs, and for good: its checker is built, and the
 * overlay's env file switches it on. A switch that is only exported can be gone in the next
 * session, so an "on" there does not count. An "off" there does, since it beats the file's "on".
 */
const fs = require('node:fs');
const { switchedOn, decideProgram } = require('../hooks/PreToolUse/hov-guard.js');

function ownCopyRuns(env = process.env) {
  if (env.HOV_GUARD_COMMANDS && env.HOV_GUARD_COMMANDS !== 'on') return false;
  const lasting = { ...env };
  delete lasting.HOV_GUARD_COMMANDS;
  try {
    fs.accessSync(decideProgram(lasting), fs.constants.X_OK);
  } catch (_) {
    return false;
  }
  return switchedOn(lasting);
}

module.exports = { ownCopyRuns };
