#!/usr/bin/env node
/**
 * Run all existing hook test suites against a compiled native `hov-hooks`
 * binary (with `SCRIPTC_DEFERRED_REPORT=all`).
 *
 * Usage:
 *   node scripts/run-native-hook-suites.mjs <path-to-hov-hooks-binary>
 *
 * Redirects `hooks/tests/lib/harness.js`'s `spawnNode()` via `HOV_NATIVE_DISPATCH_MAP`
 * so every black-box subprocess test in every covered suite exercises the native binary.
 * Excludes only `whatsapp-guard.test.js`'s Node-internals preload probe
 * (`NODE_OPTIONS=--require` inspecting `process.moduleLoadList`), which is
 * inapplicable to a compiled native binary and is explicitly reported.
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');
const TESTS_DIR = path.join(REPO_ROOT, 'hooks', 'tests');

const binArg = process.argv[2] || process.env.HOV_NATIVE_TEST_BIN || '';
if (!binArg || !fs.existsSync(binArg)) {
  console.error('usage: node scripts/run-native-hook-suites.mjs <path-to-hov-hooks-binary>');
  process.exit(2);
}
const binPath = path.resolve(binArg);

const dispatchMap = {
  'PreToolUse/grep-cost-guard.js': [binPath, 'grep-cost-guard'],
  'PreToolUse/git-guard.js': [binPath, 'git-guard-raw'],
  'PreToolUse/heavy-job-admission.js': [binPath, 'heavy-job-admission'],
  'PreToolUse/whatsapp-guard.js': [binPath, 'whatsapp-guard'],
  'PreToolUse/discord-write-guard.js': [binPath, 'discord-write-guard'],
  'PreToolUse/resend-write-guard.js': [binPath, 'resend-write-guard'],
  'PreToolUse/shape-rewrite.js': [binPath, 'shape-rewrite'],
  'PreToolUse/runner-guard.js': [binPath, 'runner-guard'],
  'PreToolUse/pgrep-self-match-guard.js': [binPath, 'pgrep-self-match-guard'],
  'PreToolUse/read-ceiling-chunk.js': [binPath, 'read-ceiling-chunk'],
  'PreToolUse/structured-output-unwrap.js': [binPath, 'structured-output-unwrap'],
  'PreToolUse/canonical-worktree-route-guard.js': [binPath, 'canonical-worktree-route-guard'],
  'PreToolUse/settings-guard.js': [binPath, 'settings-guard'],
  'PreToolUse/peer-loop-guard.js': [binPath, 'peer-loop-guard'],
  'PreToolUse/loop-guard.js': [binPath, 'loop-guard'],
  'PostToolUse/auto-format.js': [binPath, 'auto-format-raw'],
  'PostToolUseFailure/papercut-log.js': [binPath, 'papercut-log'],
  'UserPromptSubmit/skill-mention-resolver.js': [binPath, 'skill-mention-resolver'],
  'agy/agy-guard.js': [binPath, 'agy-guard'],
  'agy/agy-papercut-log.js': [binPath, 'agy-papercut-log'],
  'agy/agy-auto-format.js': [binPath, 'agy-auto-format'],
};

const suites = [
  { file: 'grep-cost-guard.test.js' },
  { file: 'git-guard.test.js' },
  { file: 'heavy-job-admission.test.js' },
  {
    file: 'whatsapp-guard.test.js',
    // Explicitly skip only the Node-internals `--require` preload probe; every
    // behavioral whatsapp-guard test (21/21) still runs against the native binary.
    extraArgs: ['--test-skip-pattern=^node:crypto loads only when the wacli executable is hashed$'],
    note: 'excluded 1 Node-internals NODE_OPTIONS=--require preload probe',
  },
  { file: 'discord-write-guard.test.js' },
  { file: 'resend-write-guard.test.js' },
  { file: 'shape-rewrite.test.js' },
  { file: 'runner-guard.test.js' },
  { file: 'pgrep-self-match-guard.test.js' },
  { file: 'read-ceiling-chunk.test.js' },
  { file: 'structured-output-unwrap.test.js' },
  { file: 'canonical-worktree-route-guard.test.js' },
  { file: 'settings-guard.test.js' },
  { file: 'peer-loop-guard.test.js' },
  { file: 'loop-guard.test.js' },
  { file: 'auto-format.test.js' },
  { file: 'papercut-log.test.js' },
  { file: 'skill-mention-resolver.test.js' },
  { file: 'agy-guard.test.js' },
];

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
