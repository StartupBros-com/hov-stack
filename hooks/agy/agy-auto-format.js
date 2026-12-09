#!/usr/bin/env node
/**
 * Antigravity CLI (agy) PostToolUse adapter for hooks/PostToolUse/auto-format.js.
 *
 * Translates agy's camelCase PostToolUse payload (write_file / edit_file) into
 * Claude Code's tool_input.file_path shape, resolving relative paths against
 * input.cwd (agy invokes hooks with process cwd set to ~/.gemini/config/).
 *
 * Always emits strict protojson '{}' on stdout and exits 0; never blocks.
 */
'use strict';

const os = require('node:os');
const path = require('node:path');
const autoFormat = require('../PostToolUse/auto-format.js');

const MAX_STDIN = 4 * 1024 * 1024;
const FORMATTABLE_EXT = /\.(ts|tsx|js|jsx)$/;

function homeDir() {
  const h = process.env.HOME;
  if (typeof h === 'string' && path.isAbsolute(h)) return h;
  try { return os.userInfo().homedir; } catch { return os.homedir(); }
}

function normalizePath(rawPath, cwd) {
  if (typeof rawPath !== 'string') return '';
  let p = rawPath.trim();
  if (!p || p.includes('\0')) return '';
  if (p.startsWith('file://')) {
    try { p = decodeURIComponent(new URL(p).pathname); } catch { return ''; }
  } else if (/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(p)) {
    return '';
  }
  if (p === '~') p = homeDir();
  else if (p.startsWith('~/')) p = path.join(homeDir(), p.slice(2));
  if (path.isAbsolute(p)) return path.resolve(p);
  if (typeof cwd === 'string' && cwd && path.isAbsolute(cwd)) {
    return path.resolve(cwd, p);
  }
  return '';
}

function run(rawInput) {
  try {
    const input = JSON.parse(rawInput);
    if (!input || typeof input !== 'object') return '{}';
    // Skip failed write/edit calls.
    if (typeof input.error === 'string' && input.error.trim().length > 0) return '{}';
    const args = input.toolCall && input.toolCall.args;
    if (!args || typeof args !== 'object') return '{}';
    const rawPath = args.Path || args.file_path || args.path || '';
    const resolved = normalizePath(rawPath, input.cwd);
    if (!resolved || !FORMATTABLE_EXT.test(resolved)) return '{}';
    autoFormat.run(JSON.stringify({
      tool_input: { file_path: resolved },
      cwd: input.cwd || '',
    }));
  } catch {
    // Non-blocking: swallow malformed stdin or formatter failures.
  }
  return '{}';
}

module.exports = { run, normalizePath };

if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    if (data.length < MAX_STDIN) data += chunk.slice(0, MAX_STDIN - data.length);
  });
  process.stdin.on('end', () => {
    process.stdout.write(run(data) + '\n');
    process.exit(0);
  });
}
