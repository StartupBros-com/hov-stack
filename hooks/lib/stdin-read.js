'use strict';
/**
 * Bounded synchronous stdin reader shared by the unified native hook dispatcher
 * (`hooks/bin/hov-hooks.js`).
 *
 * Uses `fs.readSync(0, ...)` rather than `process.stdin.setEncoding('utf8')` +
 * async `data` events for three reasons:
 *   1. Deterministic closed-fd-0 handling: when fd 0 is closed (`exec <&-`),
 *      `fs.readSync` returns EBADF immediately (caught -> empty string), whereas
 *      scriptc v0.5.2's async `process.stdin` epoll loop hangs until timeout.
 *   2. Avoids scriptc v0.5.2's `setEncoding('utf8')` TypeError (`expected
 *      Uint8Array, got string`) on `process.stdin.on('data', ...)`.
 *   3. Multi-byte UTF-8 safety across chunk boundaries via a single final
 *      `Buffer.concat(...).toString('utf8')`.
 *
 * Past `maxBytes`, remaining bytes are still drained to EOF so callers writing
 * large payloads do not observe EPIPE, matching the streaming hook listeners.
 */

const fs = require('node:fs');

const DEFAULT_MAX_STDIN_BYTES = 1024 * 1024;
const READ_CHUNK_BYTES = 65536;

/**
 * Read stdin up to `maxBytes` bytes and decode as UTF-8.
 * Never throws: closed fd 0 or read error returns whatever bytes were read.
 *
 * @param {number} [maxBytes=1048576]
 * @returns {string}
 */
function readStdinCapped(maxBytes = DEFAULT_MAX_STDIN_BYTES) {
  const limit = typeof maxBytes === 'number' && maxBytes > 0 ? maxBytes : DEFAULT_MAX_STDIN_BYTES;
  const chunks = [];
  let total = 0;
  const buf = Buffer.alloc(READ_CHUNK_BYTES);

  for (;;) {
    let n = 0;
    try {
      n = fs.readSync(0, buf, 0, buf.length, null);
    } catch (err) {
      if (err && err.code === 'EAGAIN') continue;
      break;
    }
    if (n <= 0) break;
    if (total < limit) {
      const take = Math.min(n, limit - total);
      chunks.push(Buffer.from(buf.subarray(0, take)));
      total += take;
    }
  }

  return total === 0 ? '' : Buffer.concat(chunks, total).toString('utf8');
}

module.exports = {
  DEFAULT_MAX_STDIN_BYTES,
  readStdinCapped,
};
