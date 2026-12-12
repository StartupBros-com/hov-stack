'use strict';
/**
 * Backward-compatible facade over `lib/native/manifest.js` and
 * `lib/native/targets.json` (issues #1251, #1256).
 *
 * Preserves the exact public API consumed by `hooks/lib/native-hooks-manifest.js`,
 * `scripts/build-native.mjs`, `scripts/run-native-hook-suites.mjs`, and tests,
 * while delegating manifest validation, target declarations, dependency tracing,
 * and source hashing to the modular `lib/native/` engine.
 *
 * Kept out of compiled runtime entry points so Node.js fallback never pays
 * `node:crypto` load cost at startup.
 */

const {
  MANIFEST_SCHEMA,
  DEFAULT_MANIFEST_PATH,
  parseManifestObject,
  loadManifest,
  expandPathTemplate,
  registerRootStrategy,
  resolveTargetRoot,
  serializeTargetRoutes,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
} = require('./native/manifest');

const BUILTIN_MANIFEST = loadManifest(DEFAULT_MANIFEST_PATH);

const SCRIPTC_VERSION = BUILTIN_MANIFEST.compiler.version;
const SCRIPTC_ARCHIVES = BUILTIN_MANIFEST.compiler.archives;
const TARGETS = BUILTIN_MANIFEST.targets;
const TARGET_IDS = BUILTIN_MANIFEST.targetIds;

function getTarget(id) {
  return BUILTIN_MANIFEST.getTarget(id);
}

function listTargetIds() {
  return BUILTIN_MANIFEST.listTargetIds();
}

module.exports = {
  MANIFEST_SCHEMA,
  DEFAULT_MANIFEST_PATH,
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  TARGETS,
  TARGET_IDS,
  getTarget,
  listTargetIds,
  loadManifest,
  parseManifestObject,
  expandPathTemplate,
  registerRootStrategy,
  resolveTargetRoot,
  serializeTargetRoutes,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
};
