import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

import { packageRoot } from './files';
import {
  browserCandidates,
  defaultBrowserPaths,
  firstAvailableBrowser,
} from './rendering';

const renderingModule = path.join(packageRoot, 'src', 'rendering.ts');

/** A command whose failure leaves a child running with open pipes, as Remotion leaves a Chrome that never connected. */
function failingCommand(ending: string) {
  return `
import { spawn } from 'node:child_process';
import { exitRenderWithError } from ${JSON.stringify(renderingModule)};
spawn('sleep', ['6'], { stdio: 'pipe' });
async function main() {
  throw new Error('Timed out after 25000 ms while trying to connect to the browser!');
}
main().catch(${ending});
`;
}

async function runFailingCommand(ending: string, timeoutMs: number) {
  const directory = await mkdtemp(path.join(os.tmpdir(), 'render-exit-'));
  try {
    const script = path.join(directory, 'command.ts');
    await writeFile(script, failingCommand(ending));
    const started = Date.now();
    const result = spawnSync(
      process.execPath,
      [
        path.join(packageRoot, 'node_modules', 'tsx', 'dist', 'cli.mjs'),
        script,
      ],
      { cwd: packageRoot, encoding: 'utf8', timeout: timeoutMs },
    );
    return { result, elapsedMs: Date.now() - started };
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

test('a render command that fails while a browser child is still attached exits 1 instead of waiting', async () => {
  const stuck = await runFailingCommand(
    `(error) => { console.error(String(error)); process.exitCode = 1; }`,
    3_000,
  );
  assert.equal(
    (stuck.result.error as NodeJS.ErrnoException | undefined)?.code,
    'ETIMEDOUT',
    'the control should still be waiting on its child when the 3 s limit stops it',
  );

  const ended = await runFailingCommand('exitRenderWithError', 20_000);
  assert.equal(ended.result.status, 1, ended.result.stderr);
  assert.match(ended.result.stderr, /while trying to connect to the browser/);
  assert.ok(
    ended.elapsedMs < 5_000,
    `exited after ${ended.elapsedMs} ms, before its 6 s child ended`,
  );
});

test('browser lookup tries the named path, then the environment, then Linux and macOS installs', () => {
  assert.deepEqual(browserCandidates('/opt/named', '/opt/from-env'), [
    '/opt/named',
    '/opt/from-env',
    ...defaultBrowserPaths,
  ]);
  assert.deepEqual(browserCandidates(undefined, ''), [...defaultBrowserPaths]);
  assert.ok(
    defaultBrowserPaths.includes(
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ),
    'a macOS host with Chrome installed renders without naming it',
  );
});

test('browser lookup returns the first path that exists and names every path it tried', async () => {
  assert.equal(await firstAvailableBrowser(process.execPath), process.execPath);
  const missing = path.join(os.tmpdir(), 'no-such-browser-987');
  const saved = process.env.REMOTION_BROWSER_EXECUTABLE;
  process.env.REMOTION_BROWSER_EXECUTABLE = missing;
  try {
    const found = await firstAvailableBrowser(undefined).catch(
      (error: unknown) => error,
    );
    if (found instanceof Error) {
      assert.match(found.message, new RegExp(missing));
      assert.match(found.message, /Google Chrome\.app/);
    } else {
      // A host with one of the default browsers installed finds it after the missing path.
      assert.ok(defaultBrowserPaths.some((candidate) => candidate === found));
    }
  } finally {
    if (saved === undefined) {
      delete process.env.REMOTION_BROWSER_EXECUTABLE;
    } else {
      process.env.REMOTION_BROWSER_EXECUTABLE = saved;
    }
  }
});
