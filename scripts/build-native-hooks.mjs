#!/usr/bin/env node
/**
 * Backward-compatible wrapper for building/checking the `hov-hooks` native
 * target. Delegates to `scripts/build-native.mjs --target hov-hooks` (issue #1251).
 */

import { runCli } from './build-native.mjs';

try {
  process.exit(runCli(['--target', 'hov-hooks', ...process.argv.slice(2)]));
} catch (err) {
  console.error(err && err.message ? err.message : String(err));
  process.exit(1);
}
