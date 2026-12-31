#!/usr/bin/env node
/**
 * PostToolUse (matcher `*`) hook: tell a chat of a change to a skill that it holds, at the first step after it. The work, and the reason for it,
 * is in ../PostToolUse/skill-refresh.js; hooks/bin/node-hook starts this only when there is something to look at.
 */
'use strict';

const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');
const { run } = require('../PostToolUse/skill-refresh');

if (require.main === module) {
  const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
  writeHookOutput(run(raw, true), raw);
}
