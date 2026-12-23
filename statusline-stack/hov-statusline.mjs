#!/usr/bin/env node
/**
 * Unified multi-call native statusline and title dispatcher (issue #1251).
 *
 * Runs identically under Node.js (canonical runtime oracle) and when compiled
 * to a single standalone executable via `scripts/build-native.mjs --target hov-statusline`
 * (pinned `scriptc`, `--node-islands=off`).
 *
 * Usage:
 *   hov-statusline local-statusline
 *   hov-statusline agy-statusline
 *   hov-statusline agy-title
 *   hov-statusline --version
 *   hov-statusline --list
 */

import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { renderStatusline } from './local-statusline.mjs';
import { renderAgyStatusline } from './agy-statusline.mjs';
import { renderTitle } from './agy-title.mjs';

const MAX_STDIN_CHARS = 1024 * 1024;
const CHUNK_BYTES = 16384;
const SUBCOMMANDS = ['local-statusline', 'agy-statusline', 'agy-title'];

function trailingIncompleteUtf8Bytes(buf, len) {
  if (len <= 0) return 0;
  let i = len - 1;
  let cont = 0;
  while (i >= 0 && cont < 3 && (buf[i] & 0xc0) === 0x80) {
    cont += 1;
    i -= 1;
  }
  if (i < 0) return 0;
  const lead = buf[i];
  let expected = 1;
  if ((lead & 0x80) === 0x00) expected = 1;
  else if ((lead & 0xe0) === 0xc0) expected = 2;
  else if ((lead & 0xf0) === 0xe0) expected = 3;
  else if ((lead & 0xf8) === 0xf0) expected = 4;
  else return 0;
  const have = len - i;
  return have < expected ? have : 0;
}

function readStdinCapped(maxChars = MAX_STDIN_CHARS) {
  const buf = Buffer.allocUnsafe(CHUNK_BYTES);
  let carry = Buffer.alloc(0);
  let out = '';
  let capped = false;

  while (true) {
    let n = 0;
    try {
      n = fs.readSync(0, buf, 0, CHUNK_BYTES, null);
    } catch (err) {
      const code = err && typeof err === 'object' ? err.code : '';
      if (code === 'EAGAIN') continue;
      break;
    }
    if (n <= 0) break;
    if (capped) continue;

    let combined = buf.subarray(0, n);
    if (carry.length > 0) {
      combined = Buffer.concat([carry, combined]);
      carry = Buffer.alloc(0);
    }
    const tail = trailingIncompleteUtf8Bytes(combined, combined.length);
    let decodeLen = combined.length - tail;
    if (tail > 0) {
      carry = Buffer.from(combined.subarray(decodeLen));
    }
    if (decodeLen > 0) {
      const piece = combined.subarray(0, decodeLen).toString('utf8');
      if (out.length + piece.length >= maxChars) {
        out += piece.slice(0, maxChars - out.length);
        capped = true;
      } else {
        out += piece;
      }
    }
  }
  if (!capped && carry.length > 0) {
    const piece = carry.toString('utf8');
    out += piece.slice(0, maxChars - out.length);
  }
  return out;
}

export function dispatchStatusline(subcmd, raw) {
  if (subcmd === 'local-statusline') return renderStatusline(raw) || '';
  if (subcmd === 'agy-statusline') return renderAgyStatusline(raw) || '';
  if (subcmd === 'agy-title') {
    const out = renderTitle(raw);
    return out ? `${out}\n` : '';
  }
  return null;
}

function isMain() {
  if (process.argv[0] === 'scriptc') return true;
  if (!process.argv[1]) return false;
  try {
    return fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMain()) {
  const subcmd = process.argv[2] || '';
  if (subcmd === '--version') {
    const runtime = process.argv[0] === 'scriptc' ? 'scriptc' : 'node';
    process.stdout.write(`hov-statusline 1 (${runtime})\n`);
  } else if (subcmd === '--list') {
    process.stdout.write(`${SUBCOMMANDS.join('\n')}\n`);
  } else {
    try {
      const raw = readStdinCapped(MAX_STDIN_CHARS);
      const out = dispatchStatusline(subcmd, raw);
      if (out === null) {
        process.stderr.write(`hov-statusline: unknown subcommand '${subcmd}'\n`);
        process.exitCode = 2;
      } else if (out) {
        process.stdout.write(out);
      }
    } catch {
      // Statusline and title renderers always exit 0 silently on unexpected errors.
    }
  }
}
