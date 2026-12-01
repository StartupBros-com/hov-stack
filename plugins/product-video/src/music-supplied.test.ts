import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import { runCommand } from './command';
import { readMusicLicenceFile, sha256OfFile } from './music-licence-files';
import { recordSuppliedMusic } from './music-supplied';
import { mediaToolsMissing } from './recorded-test-support';

async function withDirectory(run: (directory: string) => Promise<void>) {
  const directory = await mkdtemp(path.join(tmpdir(), 'music-supplied-'));
  try {
    await run(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

function makeAudio(directory: string, name: string) {
  const filePath = path.join(directory, name);
  runCommand(
    'ffmpeg',
    [
      '-v',
      'error',
      '-y',
      '-f',
      'lavfi',
      '-i',
      'sine=frequency=330:duration=1',
      filePath,
    ],
    60_000,
  );
  return filePath;
}

test(
  'supplied music gets a licence file beside it with the right sha256',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const file = makeAudio(directory, 'my-bed.wav');
      const result = await recordSuppliedMusic(
        {
          file,
          statement: 'Bought from a stock site; the licence covers video use.',
          creator: 'Some Composer',
          attribution: 'Music by Some Composer',
          licenceUrl: 'https://example.org/licence',
        },
        { now: () => new Date('2026-12-01T10:00:00.000Z') },
      );
      assert.equal(
        result.licencePath,
        path.join(directory, 'my-bed.licence.json'),
      );
      assert.equal(result.sha256, await sha256OfFile(file));
      const record = await readMusicLicenceFile(result.licencePath);
      assert.equal(record.source, 'supplied');
      assert.equal(record.licence, 'supplied');
      assert.equal(record.sha256, result.sha256);
      assert.equal(record.title, 'my-bed');
      assert.equal(record.creator, 'Some Composer');
      assert.equal(record.attribution, 'Music by Some Composer');
      assert.equal(record.licenceUrl, 'https://example.org/licence');
      assert.equal(record.obtainedAt, '2026-12-01T10:00:00.000Z');
    });
  },
);

test(
  'supplied music refuses an existing record unless forced',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const file = makeAudio(directory, 'bed.wav');
      const options = { file, statement: 'Commissioned for this project.' };
      await recordSuppliedMusic(options);
      await assert.rejects(
        recordSuppliedMusic(options),
        /Refusing to overwrite/,
      );
      await recordSuppliedMusic({ ...options, title: 'Renamed', force: true });
      assert.equal(
        (await readMusicLicenceFile(path.join(directory, 'bed.licence.json')))
          .title,
        'Renamed',
      );
    });
  },
);

test(
  'supplied music refuses a file with no audio stream',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const file = path.join(directory, 'silent.mp4');
      runCommand(
        'ffmpeg',
        [
          '-v',
          'error',
          '-y',
          '-f',
          'lavfi',
          '-i',
          'color=c=black:s=64x64:d=1',
          '-an',
          file,
        ],
        60_000,
      );
      await assert.rejects(
        recordSuppliedMusic({ file, statement: 'Mine.' }),
        /no audio stream/,
      );
      const text = path.join(directory, 'notes.mp3');
      await writeFile(text, 'plain text');
      await assert.rejects(
        recordSuppliedMusic({ file: text, statement: 'Mine.' }),
        /not readable audio/,
      );
    });
  },
);

test(
  'supplied music needs a statement',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const file = makeAudio(directory, 'bed.wav');
      await assert.rejects(
        recordSuppliedMusic({ file, statement: '   ' }),
        /statement/,
      );
    });
  },
);
