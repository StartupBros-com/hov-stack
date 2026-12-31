#!/usr/bin/env node
/**
 * SessionStart (matcher `compact`) hook: name the loaded skills whose files have changed since the chat
 * loaded them. The work, and the reason for it, is in ../PostToolUse/skill-refresh.js. It has a file of its
 * own because a script is registered once: tests/settings-launcher-apply.test.sh takes a second registration
 * for a twin that the settings merge left behind.
 */
'use strict';

const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');
const { run } = require('../PostToolUse/skill-refresh');

if (require.main === module) {
  const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
  writeHookOutput(run(raw), raw);
}
