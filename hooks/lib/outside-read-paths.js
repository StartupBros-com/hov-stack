'use strict';
/**
 * Minimal path and marker constants shared by hooks/lib/outside-read.js and
 * hooks/PostToolUse/outside-read-deliver.js. Kept dependency-light (os + path
 * only) so PostToolUse/outside-read-deliver.js stays fast on Node fallback.
 */
const os = require('node:os');
const path = require('node:path');

const CHILD_MARKER = 'CLAUDE_OUTSIDE_READ_CHILD';
const PENDING_FILE = 'pending.json';
const NOTE_HEAD = 'Outside read of this session, written ';
const SESSION_ID = /^[A-Za-z0-9_-]{1,80}$/;

function homeOf(env) {
  return env.HOME || os.homedir();
}

function stateDir(env) {
  return env.CLAUDE_OUTSIDE_READ_DIR
    || path.join(env.CLAUDE_CONFIG_DIR || path.join(homeOf(env), '.claude'), 'run', 'outside-read');
}

module.exports = { CHILD_MARKER, NOTE_HEAD, PENDING_FILE, SESSION_ID, homeOf, stateDir };
