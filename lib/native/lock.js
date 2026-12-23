'use strict';
/**
 * Concurrency-safe directory lock with stale-PID and TTL recovery (issue #1256).
 *
 * Uses atomic `mkdir` + `owner.json` + atomic `rename` to avoid race conditions
 * between concurrent native builds or toolchain downloads, and validates the
 * owner token before releasing so a recovered lock can never be removed by a
 * stale holder.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const DEFAULT_LOCK_WAIT_MS = 60_000;
const DEFAULT_LOCK_STALE_MS = 120_000;
const DEFAULT_LOCK_POLL_MS = 150;

function sleepSync(ms) {
  const buf = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(buf, 0, 0, ms);
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === 'EPERM');
  }
}

function acquireBuildLock(lockDir, opts = {}) {
  const waitMs = typeof opts.waitMs === 'number' ? opts.waitMs : DEFAULT_LOCK_WAIT_MS;
  const staleMs = typeof opts.staleMs === 'number' ? opts.staleMs : DEFAULT_LOCK_STALE_MS;
  const pollMs = typeof opts.pollMs === 'number' ? opts.pollMs : DEFAULT_LOCK_POLL_MS;
  const deadPidGraceMs = typeof opts.deadPidGraceMs === 'number' ? opts.deadPidGraceMs : 1000;

  fs.mkdirSync(path.dirname(lockDir), { recursive: true });
  const token = crypto.randomUUID();
  const ownerFile = path.join(lockDir, 'owner.json');
  const deadline = Date.now() + waitMs;

  while (true) {
    const tmp = `${lockDir}.${process.pid}.${token}`;
    try {
      fs.mkdirSync(tmp, { mode: 0o755 });
      fs.writeFileSync(
        path.join(tmp, 'owner.json'),
        JSON.stringify({ token, pid: process.pid, host: os.hostname(), at: Date.now() }),
        { mode: 0o644 }
      );
      fs.renameSync(tmp, lockDir);
      return { lockDir, token };
    } catch {
      try { fs.rmSync(tmp, { recursive: true, force: true }); } catch { /* ignore */ }
    }

    let stale = false;
    try {
      const st = fs.statSync(lockDir);
      const age = Date.now() - st.mtimeMs;
      // A full hooks compile can outlast the TTL. Prefer local PID evidence;
      // only fall back to age when we cannot identify a local owner.
      let owner;
      try { owner = JSON.parse(fs.readFileSync(ownerFile, 'utf8')); } catch { /* missing or invalid */ }
      stale = owner?.host === os.hostname() && Number.isInteger(owner.pid) && owner.pid > 0
        ? age > deadPidGraceMs && !isPidAlive(owner.pid)
        : age > staleMs;
    } catch {
      // Lock vanished between rename failure and stat; retry immediately.
      continue;
    }

    if (stale) {
      try { fs.rmSync(lockDir, { recursive: true, force: true }); } catch { /* ignore */ }
      continue;
    }
    if (Date.now() >= deadline) {
      throw new Error(`timed out waiting for build lock: ${lockDir}`);
    }
    sleepSync(pollMs);
  }
}

function releaseBuildLock(lock) {
  if (!lock) return;
  try {
    const ownerFile = path.join(lock.lockDir, 'owner.json');
    const info = JSON.parse(fs.readFileSync(ownerFile, 'utf8'));
    if (info && info.token === lock.token) {
      fs.rmSync(lock.lockDir, { recursive: true, force: true });
    }
  } catch {
    // Already released or recovered.
  }
}

function withBuildLock(lockDir, fn, opts = {}) {
  const lock = acquireBuildLock(lockDir, opts);
  try {
    return fn();
  } finally {
    releaseBuildLock(lock);
  }
}

module.exports = {
  DEFAULT_LOCK_WAIT_MS,
  DEFAULT_LOCK_STALE_MS,
  DEFAULT_LOCK_POLL_MS,
  isPidAlive,
  acquireBuildLock,
  releaseBuildLock,
  withBuildLock,
};
