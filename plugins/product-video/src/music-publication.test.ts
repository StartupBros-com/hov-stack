import assert from 'node:assert/strict';
import {
  chmod,
  mkdtemp,
  readdir,
  readFile,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { publishMusicFiles } from './music-publication';

test('rolls back a handled failure after publishing more than one name', async () => {
  const directory = await mkdtemp(
    path.join(tmpdir(), 'music-publication-test-'),
  );
  try {
    const audio = path.join(directory, 'music.mp3');
    const request = path.join(directory, 'request.json');
    await writeFile(audio, 'old audio', { mode: 0o600 });
    await chmod(audio, 0o640);
    await writeFile(request, 'old request');
    await assert.rejects(
      publishMusicFiles(directory, true, async (stage) => {
        await writeFile(path.join(stage, 'music.mp3'), 'new audio');
        await writeFile(path.join(stage, 'music.licence.json'), 'new licence');
        // The final rename fails after a replacement and a new file were installed.
        return {
          files: ['music.mp3', 'music.licence.json', 'request.json'],
          result: null,
        };
      }),
      { code: 'ENOENT' },
    );
    assert.equal(await readFile(audio, 'utf8'), 'old audio');
    assert.equal((await stat(audio)).mode & 0o777, 0o640);
    assert.equal(await readFile(request, 'utf8'), 'old request');
    assert.deepEqual((await readdir(directory)).sort(), [
      'music.mp3',
      'request.json',
    ]);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('a no-force collision never replaces the other file or leaves new audio', async () => {
  const directory = await mkdtemp(
    path.join(tmpdir(), 'music-publication-test-'),
  );
  try {
    const licence = path.join(directory, 'music.licence.json');
    await assert.rejects(
      publishMusicFiles(directory, false, async (stage) => {
        await writeFile(path.join(stage, 'music.mp3'), 'new audio');
        await writeFile(path.join(stage, 'music.licence.json'), 'new licence');
        // A conflicting name exists by the time the exclusive link runs.
        await writeFile(licence, 'existing licence');
        return { files: ['music.mp3', 'music.licence.json'], result: null };
      }),
      /Refusing to overwrite.*music.licence.json/,
    );
    assert.equal(await readFile(licence, 'utf8'), 'existing licence');
    assert.deepEqual(await readdir(directory), ['music.licence.json']);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test(
  'a failed unlink of a staged no-force name rolls back its public link',
  { skip: process.platform === 'win32' || process.getuid?.() === 0 },
  async () => {
    const directory = await mkdtemp(
      path.join(tmpdir(), 'music-publication-test-'),
    );
    let stagePath: string | undefined;
    try {
      await assert.rejects(
        publishMusicFiles(directory, false, async (stage) => {
          stagePath = stage;
          await writeFile(path.join(stage, 'music.mp3'), 'staged audio');
          // Linking into the writable output directory succeeds, but unlinking
          // the staged name requires write permission on its own directory.
          await chmod(stage, 0o500);
          return { files: ['music.mp3'], result: null };
        }),
        { code: 'EACCES' },
      );
      await assert.rejects(stat(path.join(directory, 'music.mp3')), {
        code: 'ENOENT',
      });
    } finally {
      if (stagePath) await chmod(stagePath, 0o700);
      await rm(directory, { recursive: true, force: true });
    }
  },
);
