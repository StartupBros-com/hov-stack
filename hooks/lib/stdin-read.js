'use strict';
/**
 * Bounded synchronous stdin reader shared by the unified native hook dispatcher
 * (`hooks/bin/hov-hooks.js`).
 *
 * Uses `fs.readSync(0, ...)` rather than `process.stdin.setEncoding('utf8')` +
 * async `data` events for three reasons:
 *   1. Deterministic closed-fd-0 handling: when fd 0 is closed (`exec <&-`),
 *      `fs.readSync` returns EBADF immediately (caught -> empty string), whereas
 *      scriptc v0.5.2's async `process.stdin` poll loop busy-spins on POLLNVAL
 *      (vercel-labs/scriptc#5201).
 *   2. Avoids scriptc v0.5.2's `setEncoding('utf8')` TypeError (`expected
 *      Uint8Array at $, got string`) on `process.stdin.on('data', ...)`
 *      (vercel-labs/scriptc#5200).
 *   3. Exact parity with the existing Node hook entrypoints' decoded UTF-16
 *      character cap (`1024 * 1024` characters, not raw bytes), so valid
 *      multibyte UTF-8 JSON payloads under 1 Mi characters are never truncated
 *      mid-document. Incomplete multi-byte UTF-8 sequences split across 64 KiB
 *      read boundaries are carried into the next chunk cleanly.
 *
 * Past `maxChars`, remaining stdin bytes are still drained to EOF so callers
 * writing large payloads do not observe EPIPE, matching the streaming listeners.
 */

const fs = require('node:fs');

const DEFAULT_MAX_STDIN_CHARS = 1024 * 1024;
const READ_CHUNK_BYTES = 65536;

/**
 * Return the number of trailing bytes (0..3) at the end of `buf[0..len)` that
 * form an incomplete multi-byte UTF-8 sequence needing bytes from the next
 * read. Invalid or lone continuation bytes return 0 so `Buffer.toString('utf8')`
 * emits U+FFFD immediately.
 *
 * @param {Buffer} buf
 * @param {number} len
 * @returns {number}
 */
function trailingIncompleteUtf8Bytes(buf, len) {
  if (len <= 0) return 0;
  const maxLookback = len < 3 ? len : 3;
  for (let back = 1; back <= maxLookback; back += 1) {
    const b = buf[len - back];
    if ((b & 0x80) === 0) return 0;
    if ((b & 0xc0) === 0x80) continue;
    let seqLen = 0;
    if (b >= 0xc2 && b <= 0xdf) seqLen = 2;
    else if (b >= 0xe0 && b <= 0xef) seqLen = 3;
    else if (b >= 0xf0 && b <= 0xf4) seqLen = 4;
    else return 0;
    return back < seqLen ? back : 0;
  }
  return 0;
}

/**
 * Read stdin as UTF-8 up to `maxChars` JavaScript UTF-16 code units, then drain
 * any remaining bytes to EOF. Never throws: closed fd 0 or read error returns
 * whatever text was read.
 *
 * @param {number} [maxChars=1048576]
 * @returns {string}
 */
function readStdinCapped(maxChars = DEFAULT_MAX_STDIN_CHARS) {
  const limit = typeof maxChars === 'number' && maxChars > 0 ? maxChars : DEFAULT_MAX_STDIN_CHARS;
  const parts = [];
  let charCount = 0;
  const buf = Buffer.alloc(READ_CHUNK_BYTES + 4);
  let carryLen = 0;

  for (;;) {
    let n = 0;
    try {
      const off = charCount < limit ? carryLen : 0;
      n = fs.readSync(0, buf, off, READ_CHUNK_BYTES, null);
    } catch (err) {
      if (err && err.code === 'EAGAIN') continue;
      break;
    }
    if (n <= 0) break;
    if (charCount < limit) {
      const total = carryLen + n;
      const hold = trailingIncompleteUtf8Bytes(buf, total);
      const ready = total - hold;
      if (ready > 0) {
        const text = buf.toString('utf8', 0, ready);
        // Match Node's `if (data.length < 1024 * 1024) data += chunk;` semantics:
        // include the full crossing chunk (at most +READ_CHUNK_BYTES) so a 1 MiB
        // command wrapped in a small JSON envelope parses intact instead of
        // truncating the closing brace and failing open.
        parts.push(text);
        charCount += text.length;
      }
      if (charCount < limit && hold > 0) {
        for (let i = 0; i < hold; i += 1) {
          buf[i] = buf[ready + i];
        }
        carryLen = hold;
      } else {
        carryLen = 0;
      }
    }
  }

  if (charCount < limit && carryLen > 0) {
    const tail = buf.toString('utf8', 0, carryLen);
    const remaining = limit - charCount;
    parts.push(tail.length <= remaining ? tail : tail.slice(0, remaining));
  }

  return parts.length === 0 ? '' : parts.join('');
}

module.exports = {
  DEFAULT_MAX_STDIN_CHARS,
  trailingIncompleteUtf8Bytes,
  readStdinCapped,
};
