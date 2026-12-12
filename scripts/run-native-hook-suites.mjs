#!/usr/bin/env node
/**
 * Run all existing hook test suites against a compiled native `hov-hooks`
 * binary (with `SCRIPTC_DEFERRED_REPORT=all`).
 *
 * Usage:
 *   node scripts/run-native-hook-suites.mjs <path-to-hov-hooks-binary>
 *
 * Derives both the `HOV_NATIVE_DISPATCH_MAP` and the covered test-suite list
 * directly from `lib/native/targets.json` (single source of truth, #1256), so
 * adding a compiled hook route updates the native test matrix automatically.
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const TESTS_DIR = path.join(REPO_ROOT, 'hooks', 'tests');

const require = createRequire(import.meta.url);
const { loadManifest } = require(path.join(REPO_ROOT, 'lib', 'native', 'manifest.js'));

const binArg = process.argv[2] || process.env.HOV_NATIVE_TEST_BIN || '';
if (!binArg || !fs.existsSync(binArg)) {
  console.error('usage: node scripts/run-native-hook-suites.mjs <path-to-hov-hooks-binary>');
  process.exit(2);
}
const binPath = path.resolve(binArg);

const manifest = loadManifest();
const hovHooksTarget = manifest.getTarget('hov-hooks');

const dispatchMap = {};
const suites = [];
for (const route of hovHooksTarget.routes) {
  if (route.script) {
    dispatchMap[route.script] = [binPath, route.subcommand];
  }
  if (route.testSuite && route.testSuite.file) {
    suites.push(route.testSuite);
  }
  if (Array.isArray(route.testSuites)) {
    for (const s of route.testSuites) {
      if (s && s.file) suites.push(s);
    }
  }
}

const sandbox = fs.mkdtempSync(path.join('/tmp', 'hov-native-suites-'));
const seamDir = path.join(sandbox, 'seam');
const fsRoot = path.join(sandbox, 'fs-root');
fs.mkdirSync(seamDir, { recursive: true });
fs.mkdirSync(fsRoot, { recursive: true });

let failed = false;
try {
  const env = {
    ...process.env,
    HOME: sandbox,
    USERPROFILE: sandbox,
    TMPDIR: '/tmp',
    CLAUDE_SEAM_DIR: seamDir,
    STRAY_DOT_GIT_FS_ROOT: fsRoot,
    HOV_HOOKS_DIR: path.join(REPO_ROOT, 'hooks'),
    HOV_NODE_BIN: process.execPath,
    HOV_NATIVE_DISPATCH_MAP: JSON.stringify(dispatchMap),
    SCRIPTC_DEFERRED_REPORT: 'all',
  };
  delete env.HOV_AGY_ADAPTER;
  delete env.HOV_AGY_BYPASS;

  for (const suite of suites) {
    const args = ['--test', ...(suite.extraArgs || []), path.join(TESTS_DIR, suite.file)];
    const res = spawnSync(process.execPath, args, {
      cwd: TESTS_DIR,
      env,
      encoding: 'utf8',
      timeout: 120000,
    });
    const summary = (res.stdout || '')
      .split('\n')
      .filter((l) => /^(?:ℹ|#) (?:tests|pass|fail) /.test(l))
      .join(' | ');
    const note = suite.note ? ` (${suite.note})` : '';
    const status = res.status === 0 ? 'PASS' : 'FAIL';
    console.log(`${status}  ${suite.file.padEnd(36)} ${summary}${note}`);
    if (res.status !== 0) {
      failed = true;
      console.error(res.stdout);
      console.error(res.stderr);
    }
  }
} finally {
  fs.rmSync(sandbox, { recursive: true, force: true });
}

if (failed) process.exit(1);
