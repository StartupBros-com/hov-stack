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
import os from 'node:os';
import path from 'node:path';
import { spawn } from 'node:child_process';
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

const defaultJobs = Math.min(
  typeof os.availableParallelism === 'function' ? os.availableParallelism() : os.cpus().length || 4,
  6
);
const jobsEnv = process.env.HOV_NATIVE_SUITE_JOBS;
const jobs = jobsEnv ? Number(jobsEnv) : defaultJobs;
if (!Number.isInteger(jobs) || jobs < 1) {
  console.error(`run-native-hook-suites: invalid HOV_NATIVE_SUITE_JOBS '${jobsEnv}'`);
  process.exit(2);
}

const SUITE_TIMEOUT_MS = 120000;
const sandboxRoot = fs.mkdtempSync(path.join('/tmp', 'hov-native-suites-'));
const dispatchMapJson = JSON.stringify(dispatchMap);

function runSuite(suite, index) {
  return new Promise((resolve) => {
    const suiteDir = path.join(sandboxRoot, `s-${index}`);
    const seamDir = path.join(suiteDir, 'seam');
    const fsRoot = path.join(suiteDir, 'fs-root');
    fs.mkdirSync(seamDir, { recursive: true });
    fs.mkdirSync(fsRoot, { recursive: true });

    const env = {
      ...process.env,
      HOME: suiteDir,
      USERPROFILE: suiteDir,
      TMPDIR: '/tmp',
      CLAUDE_SEAM_DIR: seamDir,
      STRAY_DOT_GIT_FS_ROOT: fsRoot,
      HOV_HOOKS_DIR: path.join(REPO_ROOT, 'hooks'),
      HOV_NODE_BIN: process.execPath,
      HOV_NATIVE_DISPATCH_MAP: dispatchMapJson,
      SCRIPTC_DEFERRED_REPORT: 'all',
    };
    delete env.HOV_AGY_ADAPTER;
    delete env.HOV_AGY_BYPASS;

    const args = ['--test', ...(suite.extraArgs || []), path.join(TESTS_DIR, suite.file)];
    const child = spawn(process.execPath, args, {
      cwd: TESTS_DIR,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });

    const outChunks = [];
    const errChunks = [];
    let timedOut = false;
    let killTimer = null;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill('SIGTERM');
      killTimer = setTimeout(() => child.kill('SIGKILL'), 5000);
    }, SUITE_TIMEOUT_MS);

    child.stdout.on('data', (chunk) => outChunks.push(chunk));
    child.stderr.on('data', (chunk) => errChunks.push(chunk));

    child.on('error', (err) => {
      clearTimeout(timer);
      if (killTimer) clearTimeout(killTimer);
      resolve({ suite, status: 1, stdout: '', stderr: String(err), timedOut: false });
    });

    child.on('close', (code, signal) => {
      clearTimeout(timer);
      if (killTimer) clearTimeout(killTimer);
      const stdout = Buffer.concat(outChunks).toString('utf8');
      const stderr = Buffer.concat(errChunks).toString('utf8');
      const status = timedOut ? 124 : (code === null ? 1 : code);
      resolve({ suite, status, signal, stdout, stderr, timedOut });
    });
  });
}

let failed = false;
try {
  const results = new Array(suites.length);
  let nextIdx = 0;
  const workerCount = Math.min(jobs, Math.max(1, suites.length));

  async function worker() {
    while (true) {
      const idx = nextIdx;
      nextIdx += 1;
      if (idx >= suites.length) return;
      results[idx] = await runSuite(suites[idx], idx);
    }
  }

  await Promise.all(Array.from({ length: workerCount }, () => worker()));

  for (const res of results) {
    const summary = (res.stdout || '')
      .split('\n')
      .filter((l) => /^(?:ℹ|#) (?:tests|pass|fail) /.test(l))
      .join(' | ');
    const note = res.suite.note ? ` (${res.suite.note})` : '';
    const extra = res.timedOut ? ' [TIMED OUT]' : '';
    const status = res.status === 0 ? 'PASS' : 'FAIL';
    console.log(`${status}  ${res.suite.file.padEnd(36)} ${summary}${note}${extra}`);
    if (res.status !== 0) {
      failed = true;
      console.error(res.stdout);
      console.error(res.stderr);
    }
  }
} finally {
  fs.rmSync(sandboxRoot, { recursive: true, force: true });
}

if (failed) process.exit(1);
