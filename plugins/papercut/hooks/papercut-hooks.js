#!/usr/bin/env node
/**
 * Unified multi-call router for the standalone `papercut` plugin hooks
 * (read-ceiling-chunk, structured-output-unwrap, papercut-log).
 *
 * Runs identically under Node.js (canonical runtime oracle) and when compiled
 * to a standalone native binary via ScriptC (`--node-islands=off`).
 *
 * Usage:
 *   papercut-hooks <read-ceiling-chunk|structured-output-unwrap|papercut-log>
 *   papercut-hooks --version
 *   papercut-hooks --list
 */

'use strict';

const fs = require('node:fs');
const { writeHookOutput } = require('../lib/hook-output');

let _readCeilingChunk = null;
let _structuredOutputUnwrap = null;
let _papercutLog = null;

function getReadCeilingChunk() {
  if (!_readCeilingChunk) _readCeilingChunk = require('./read-ceiling-chunk.js');
  return _readCeilingChunk;
}
function getStructuredOutputUnwrap() {
  if (!_structuredOutputUnwrap) _structuredOutputUnwrap = require('./structured-output-unwrap.js');
  return _structuredOutputUnwrap;
}
function getPapercutLog() {
  if (!_papercutLog) _papercutLog = require('./papercut-log.js');
  return _papercutLog;
}

const MAX_STDIN_CHARS = 1024 * 1024;
const CHUNK_BYTES = 16384;
const SUBCOMMANDS = [
  'read-ceiling-chunk',
  'structured-output-unwrap',
  'papercut-log',
];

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
  const parts = [];
  let outLen = 0;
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
      if (outLen + piece.length >= maxChars) {
        parts.push(piece.slice(0, maxChars - outLen));
        outLen = maxChars;
        capped = true;
      } else {
        parts.push(piece);
        outLen += piece.length;
      }
    }
  }
  if (!capped && carry.length > 0) {
    const piece = carry.toString('utf8');
    parts.push(piece.slice(0, maxChars - outLen));
  }
  return parts.length === 0 ? '' : (parts.length === 1 ? parts[0] : parts.join(''));
}

function dispatch(subcmd, raw) {
  switch (subcmd) {
    case 'read-ceiling-chunk':
      return getReadCeilingChunk().run(raw);
    case 'structured-output-unwrap':
      return getStructuredOutputUnwrap().run(raw);
    case 'papercut-log':
      return getPapercutLog().run(raw);
    default:
      return null;
  }
}

if (require.main === module) {
  const subcmd = process.argv[2] || '';
  if (subcmd === '--version') {
    const runtime = process.argv[0] === 'scriptc' ? 'scriptc' : 'node';
    process.stdout.write(`papercut-hooks 1 (${runtime})\n`);
  } else if (subcmd === '--list') {
    process.stdout.write(`${SUBCOMMANDS.join('\n')}\n`);
  } else {
    const raw = readStdinCapped(MAX_STDIN_CHARS);
    const result = dispatch(subcmd, raw);
    if (result === null) {
      process.stderr.write(`papercut-hooks: unknown subcommand '${subcmd}'\n`);
      process.exitCode = 2;
    } else {
      writeHookOutput(result, raw);
    }
  }
}

module.exports = { SUBCOMMANDS, dispatch };
