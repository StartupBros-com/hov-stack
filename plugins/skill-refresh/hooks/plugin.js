'use strict';
// skill-refresh.js and lib/ are exact copies from the hov-stack harness. What differs
// for someone who installs only this plugin is decided here. Old Node must be able to read this file.
const fs = require('fs');
const os = require('os');
const path = require('path');

if (Number(process.versions.node.split('.')[0]) < 18) process.exit(3);

// Whoever has the whole harness hears it from there. Its files can be in place without being
// switched on: ./setup leaves an existing settings.json alone. So go by the settings.
const home = process.env.CLAUDE_CONFIG_DIR || path.join(process.env.HOME || os.homedir(), '.claude');
let settings = '';
try {
  settings = fs.readFileSync(path.join(home, 'settings.json'), 'utf8');
} catch (e) {}
if (settings.includes('/PostToolUse/skill-watch.js')) process.exit(0);
// A hov-stack checkout from before #2194 speaks at a load and after a compaction, and not between. What it says there is only noted here.
const noted = process.argv[2] !== 'watch' && settings.includes('/SessionStart/compact-skills.js');

const { readStdinCapped, DEFAULT_MAX_STDIN_CHARS } = require('../lib/stdin-read');
const { writeHookOutput } = require('../lib/hook-output');
const { run } = require('./skill-refresh');

const raw = readStdinCapped(DEFAULT_MAX_STDIN_CHARS);
const answer = run(raw, process.argv[2] === 'watch');
writeHookOutput(noted ? raw : answer, raw);
