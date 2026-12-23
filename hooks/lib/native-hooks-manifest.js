'use strict';
/**
 * Backward-compatible facade for `hov-hooks` native metadata.
 *
 * Delegates compiler pinning, target definitions, automatic static require-graph
 * discovery, and deterministic source hashing to `lib/native-targets.js` so
 * there is a single source of truth across all native targets (issue #1251).
 *
 * Kept out of `hov-hooks.js`'s runtime require graph so startup does not pay
 * `node:crypto` load cost when falling back to Node.
 */

const path = require('node:path');
const {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  TARGETS,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
} = require('../../lib/native-targets');

const HOOKS_DIR = path.resolve(__dirname, '..');
const HOV_HOOKS_TARGET = TARGETS['hov-hooks'];

/**
 * Automatically traced, sorted list of every local source file under `hooks/`
 * transitively compiled into `hov-hooks`.
 */
const NATIVE_HOOK_SOURCES = Object.freeze(
  traceTargetSources(HOOKS_DIR, HOV_HOOKS_TARGET.entryRel)
);

/**
 * Compute a deterministic SHA-256 over `SCRIPTC_VERSION` and every file
 * transitively compiled into `hov-hooks` under `hooksDir`.
 */
function computeSourceHash(hooksDir) {
  const sources = traceTargetSources(hooksDir, HOV_HOOKS_TARGET.entryRel);
  return computeTargetSourceHash(hooksDir, sources);
}

module.exports = {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  NATIVE_HOOK_SOURCES,
  computeSourceHash,
  hostArchiveKey,
};
