'use strict';
/**
 * Single source of truth for the Phase 1 native hook build (`hooks/bin/hov-hooks.js`):
 *   - Pinned `vercel-labs/scriptc` release version and archive SHA-256 digests.
 *   - Canonical sorted list of every local source file compiled into `hov-hooks`
 *     (verified against the static require graph in `hooks/tests/native-hooks-parity.test.js`).
 *   - Deterministic `computeSourceHash(hooksDir)` used by `scripts/build-native-hooks.mjs`
 *     to detect stale native binaries whenever any compiled hook source changes.
 *
 * Kept out of `hov-hooks.js`'s runtime require graph so startup does not pay
 * `node:crypto` load cost when falling back to Node.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const SCRIPTC_VERSION = '0.5.2';

/**
 * Published SHA-256 digests from `vercel-labs/scriptc` release `v0.5.2` `SHA256SUMS`.
 * Keys follow `${process.platform}-${process.arch}` (+ `-gnu` on Linux).
 */
const SCRIPTC_ARCHIVES = {
  'darwin-arm64': {
    asset: `scriptc-${SCRIPTC_VERSION}-darwin-arm64.tar.gz`,
    sha256: 'f43f68038ea10c735f2a18f801cb0e06c2bdf07068819607e7a7eb717ffae2a2',
  },
  'darwin-x64': {
    asset: `scriptc-${SCRIPTC_VERSION}-darwin-x64.tar.gz`,
    sha256: '4908e8d31c36381c7212d107d922bd785507fa3e9361d0bb13e4b23438777347',
  },
  'linux-arm64-gnu': {
    asset: `scriptc-${SCRIPTC_VERSION}-linux-arm64-gnu.tar.gz`,
    sha256: '6adabe43ced38b5ba0e59756eb52229930a1e994c924de7ca50950bb5ea55cdf',
  },
  'linux-x64-gnu': {
    asset: `scriptc-${SCRIPTC_VERSION}-linux-x64-gnu.tar.gz`,
    sha256: '649b35f3f9213b9249847832678d87b2e61ad9925668b9a7fe73c84fb3cda637',
  },
};

/**
 * Every file under `hooks/` transitively compiled into `hov-hooks`, sorted
 * lexicographically. Written to `hov-hooks.files` at build time so `node-hook`
 * can verify mtime freshness in pure POSIX sh with zero subprocesses.
 */
const NATIVE_HOOK_SOURCES = [
  'PostToolUseFailure/papercut-log.js',
  'PreToolUse/discord-write-guard.js',
  'PreToolUse/git-guard.js',
  'PreToolUse/grep-cost-guard.js',
  'PreToolUse/heavy-job-admission.js',
  'PreToolUse/pgrep-self-match-guard.js',
  'PreToolUse/resend-write-guard.js',
  'PreToolUse/runner-guard.js',
  'PreToolUse/shape-rewrite.js',
  'PreToolUse/whatsapp-guard.js',
  'agy/agy-guard.js',
  'bin/hov-hooks.js',
  'lib/heredoc-scan.js',
  'lib/hook-flags.js',
  'lib/hook-output.js',
  'lib/permission-rule-overlap.js',
  'lib/pretooluse-decision.js',
  'lib/seam-heartbeat.js',
  'lib/shape-rewrite-reach.js',
  'lib/shell-words.js',
  'lib/stdin-read.js',
];

/**
 * Compute a deterministic SHA-256 over `SCRIPTC_VERSION` and every file listed
 * in `NATIVE_HOOK_SOURCES` under `hooksDir`.
 */
function computeSourceHash(hooksDir) {
  const hash = crypto.createHash('sha256');
  hash.update(`scriptc:${SCRIPTC_VERSION}\n`);
  for (const rel of NATIVE_HOOK_SOURCES) {
    const abs = path.join(hooksDir, rel);
    const bytes = fs.readFileSync(abs);
    hash.update(`file:${rel}:${bytes.length}\n`);
    hash.update(bytes);
    hash.update('\n');
  }
  return hash.digest('hex');
}

/**
 * Resolve the platform key in `SCRIPTC_ARCHIVES` for the current host, or null.
 */
function hostArchiveKey(platform = process.platform, arch = process.arch) {
  if (platform === 'darwin' && (arch === 'arm64' || arch === 'x64')) {
    return `${platform}-${arch}`;
  }
  if (platform === 'linux' && (arch === 'x64' || arch === 'arm64')) {
    return `${platform}-${arch}-gnu`;
  }
  return null;
}

module.exports = {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  NATIVE_HOOK_SOURCES,
  computeSourceHash,
  hostArchiveKey,
};
