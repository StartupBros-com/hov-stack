import assert from 'node:assert/strict';
import {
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

import { runCommand } from './command';
import { fetchOpenverseMusic } from './music-fetch';
import {
  getMusicLicenceProblems,
  musicCreditLine,
  musicLicenceEditNote,
} from './music-licence';
import { readMusicLicenceFile, sha256OfFile } from './music-licence-files';
import { probeLocalMedia } from './narrated-media';
import {
  createOpenverseClient,
  type OpenverseAudio,
  type OpenverseClient,
} from './openverse';
import { mediaToolsMissing } from './recorded-test-support';

async function withDirectory(run: (directory: string) => Promise<void>) {
  const directory = await mkdtemp(path.join(tmpdir(), 'music-fetch-'));
  try {
    await run(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

function synthesise(directory: string, name: string, codecArguments: string[]) {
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
      'sine=frequency=440:duration=1.5',
      ...codecArguments,
      filePath,
    ],
    60_000,
  );
  return filePath;
}

function detail(overrides: Partial<OpenverseAudio> = {}): OpenverseAudio {
  return {
    id: 'track-1',
    title: 'Calm Piano',
    creator: 'A. Composer',
    license: 'by',
    license_version: '3.0',
    license_url: 'https://creativecommons.org/licenses/by/3.0/',
    foreign_landing_url: 'https://example.org/track-1',
    url: 'https://cdn.example.org/track-1.mp3',
    filetype: 'mp3',
    duration: 1_500,
    attribution:
      '"Calm Piano" by A. Composer is licensed under CC BY 3.0. To view a copy of this license, visit https://creativecommons.org/licenses/by/3.0/.',
    source: 'jamendo',
    provider: 'jamendo',
    ...overrides,
  };
}

function clientFor(
  info: OpenverseAudio,
  bytes: Buffer,
  contentType = 'audio/mpeg',
  downloadCalls: string[] = [],
): OpenverseClient {
  return createOpenverseClient({
    fetch: async (input) => {
      const url = new URL(String(input));
      if (url.pathname.startsWith('/v1/audio/')) {
        return new Response(JSON.stringify(info), {
          headers: { 'content-type': 'application/json' },
        });
      }
      downloadCalls.push(url.href);
      return new Response(new Uint8Array(bytes), {
        headers: { 'content-type': contentType },
      });
    },
  });
}

const now = () => new Date('2026-12-01T10:00:00.000Z');

test(
  'fetch keeps an mp3 and writes a CC BY licence with the edit note',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.mp3', ['-c:a', 'libmp3lame']);
      const outDirectory = path.join(directory, 'out');
      const result = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        { client: clientFor(detail(), await readFile(source)), now },
      );
      assert.equal(result.audioPath, path.join(outDirectory, 'music.mp3'));
      assert.equal(result.transcodedFrom, null);
      assert.equal(result.licence, 'cc-by');
      assert.ok(probeLocalMedia(result.audioPath).audio);
      assert.equal((await stat(result.audioPath)).mode & 0o777, 0o600);
      const record = await readMusicLicenceFile(result.licencePath);
      assert.equal(record.sha256, await sha256OfFile(result.audioPath));
      assert.equal(record.licence, 'cc-by');
      assert.equal(record.licenceVersion, '3.0');
      assert.equal(record.creator, 'A. Composer');
      assert.equal(record.sourceUrl, 'https://example.org/track-1');
      assert.ok(record.attribution?.startsWith('"Calm Piano" by A. Composer'));
      assert.ok(record.attribution?.endsWith(musicLicenceEditNote));
      assert.equal(record.openverse?.id, 'track-1');
      assert.equal(record.openverse?.transcodedFrom, undefined);
      assert.deepEqual((await readdir(outDirectory)).sort(), [
        'music.licence.json',
        'music.mp3',
      ]);
    });
  },
);

test(
  'an over-long attribution is rebuilt so the credit keeps the creator, licence and source',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.mp3', ['-c:a', 'libmp3lame']);
      const longTitle = 'Calm Piano '.repeat(110).trim();
      const result = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory: path.join(directory, 'out') },
        {
          client: clientFor(
            detail({
              title: longTitle,
              attribution: `"${longTitle}" by A. Composer is licensed under CC BY 3.0. To view a copy of this license, visit https://creativecommons.org/licenses/by/3.0/.`,
            }),
            await readFile(source),
          ),
          now,
        },
      );
      const record = await readMusicLicenceFile(result.licencePath);
      assert.deepEqual(getMusicLicenceProblems(record), []);
      const credit = musicCreditLine(record);
      assert.equal(credit.required, true);
      assert.ok((credit.line ?? '').length <= 1_000);
      assert.ok(
        credit.line?.includes(
          '" by A. Composer is licensed under CC BY 3.0. Source: https://example.org/track-1',
        ),
      );
      assert.ok(credit.line?.endsWith(musicLicenceEditNote));
    });
  },
);

test('fetch refuses a track whose creator alone overflows the credit line, before any download', async () => {
  await withDirectory(async (directory) => {
    const downloads: string[] = [];
    const outDirectory = path.join(directory, 'out');
    await assert.rejects(
      fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        {
          client: clientFor(
            detail({
              creator: 'A'.repeat(990),
              attribution: 'x'.repeat(1_200),
            }),
            Buffer.from('not audio'),
            'audio/mpeg',
            downloads,
          ),
          now,
        },
      ),
      /too long for a credit line/,
    );
    assert.deepEqual(downloads, []);
  });
});

// Jamendo, as served on 2026-12-01: filetype "mp32", content type audio/mpeg,
// and a url with no file extension.
test(
  'fetch keeps a Jamendo mp3 whose catalogue filetype is mp32',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.mp3', ['-c:a', 'libmp3lame']);
      const outDirectory = path.join(directory, 'out');
      const result = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        {
          client: clientFor(
            detail({
              filetype: 'mp32',
              url: 'https://storage.example.org/?trackid=1&format=mp32',
            }),
            await readFile(source),
            'audio/mpeg',
          ),
          now,
        },
      );
      assert.equal(result.audioPath, path.join(outDirectory, 'music.mp3'));
      assert.equal(result.transcodedFrom, null);
    });
  },
);

// Wikimedia, as served on 2026-12-01: filetype "ogx", content type application/ogg.
test(
  'fetch transcodes a Wikimedia Ogg served as application/ogg',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.ogg', ['-c:a', 'libvorbis']);
      const outDirectory = path.join(directory, 'out');
      const result = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        {
          client: clientFor(
            detail({
              filetype: 'ogx',
              url: 'https://upload.example.org/commons/a/ab/Piece.ogg',
              source: 'wikimedia_audio',
              provider: 'wikimedia_audio',
            }),
            await readFile(source),
            'application/ogg',
          ),
          now,
        },
      );
      assert.equal(result.audioPath, path.join(outDirectory, 'music.wav'));
      assert.equal(result.transcodedFrom, 'ogg');
      assert.equal(probeLocalMedia(result.audioPath).audio?.sampleRate, 48_000);
    });
  },
);

test(
  'fetch transcodes ogg to 48 kHz stereo WAV and notes the source format',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.ogg', ['-c:a', 'libvorbis']);
      const outDirectory = path.join(directory, 'out');
      const result = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        {
          client: clientFor(
            detail({
              filetype: 'ogg',
              url: 'https://cdn.example.org/track-1.ogg',
              license: 'cc0',
              license_version: '1.0',
              license_url: null,
              attribution: null,
            }),
            await readFile(source),
            'audio/ogg',
          ),
          now,
        },
      );
      assert.equal(result.audioPath, path.join(outDirectory, 'music.wav'));
      assert.equal(result.transcodedFrom, 'ogg');
      const probed = probeLocalMedia(result.audioPath);
      assert.equal(probed.audio?.codec, 'pcm_s16le');
      assert.equal(probed.audio?.sampleRate, 48_000);
      const record = await readMusicLicenceFile(result.licencePath);
      assert.equal(record.licence, 'cc0');
      assert.equal(record.openverse?.transcodedFrom, 'ogg');
      assert.equal(
        record.licenceUrl,
        'https://creativecommons.org/publicdomain/zero/1.0/',
      );
      assert.equal(record.sha256, await sha256OfFile(result.audioPath));
      assert.deepEqual((await readdir(outDirectory)).sort(), [
        'music.licence.json',
        'music.wav',
      ]);
    });
  },
);

test('fetch refuses a disallowed licence on the detail before any download', async () => {
  await withDirectory(async (directory) => {
    for (const license of ['by-sa', 'by-nd', 'by-nc', 'sampling+']) {
      const downloads: string[] = [];
      await assert.rejects(
        fetchOpenverseMusic(
          { id: 'track-1', outDirectory: path.join(directory, license) },
          {
            client: clientFor(
              detail({ license }),
              Buffer.alloc(10),
              'audio/mpeg',
              downloads,
            ),
          },
        ),
        /only CC0, public domain and CC BY/,
      );
      assert.deepEqual(downloads, []);
    }
  });
});

test('fetch refuses a non-https audio url, a missing creator and a mismatched id', async () => {
  await withDirectory(async (directory) => {
    const outDirectory = path.join(directory, 'out');
    const run = (info: OpenverseAudio) =>
      fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        { client: clientFor(info, Buffer.alloc(10)) },
      );
    await assert.rejects(
      run(detail({ url: 'http://cdn.example.org/a.mp3' })),
      /https audio url/,
    );
    await assert.rejects(run(detail({ creator: null })), /no creator/);
    await assert.rejects(run(detail({ id: 'other' })), /different track/);
    await assert.rejects(
      fetchOpenverseMusic(
        { id: '../x', outDirectory },
        { client: clientFor(detail(), Buffer.alloc(10)) },
      ),
      /Openverse audio id/,
    );
  });
});

test('fetch enforces the size cap and cleans up', async () => {
  await withDirectory(async (directory) => {
    const outDirectory = path.join(directory, 'out');
    await assert.rejects(
      fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        {
          client: clientFor(detail(), Buffer.alloc(5_000)),
          maxBytes: 1_000,
        },
      ),
      /cap/,
    );
    assert.deepEqual(await readdir(outDirectory), []);
  });
});

test('fetch refuses a download that is not audio', async () => {
  await withDirectory(async (directory) => {
    const outDirectory = path.join(directory, 'out');
    await assert.rejects(
      fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        { client: clientFor(detail(), Buffer.from('not audio at all')) },
      ),
    );
    assert.deepEqual(await readdir(outDirectory), []);
  });
});

test(
  'fetch refuses to overwrite unless forced',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.mp3', ['-c:a', 'libmp3lame']);
      const bytes = await readFile(source);
      const outDirectory = path.join(directory, 'out');
      await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        { client: clientFor(detail(), bytes), now },
      );
      const downloads: string[] = [];
      await assert.rejects(
        fetchOpenverseMusic(
          { id: 'track-1', outDirectory },
          { client: clientFor(detail(), bytes, 'audio/mpeg', downloads) },
        ),
        /Refusing to overwrite/,
      );
      assert.deepEqual(downloads, []);
      await writeFile(path.join(outDirectory, 'music.licence.json'), '{}');
      const forced = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory, force: true },
        { client: clientFor(detail(), bytes), now },
      );
      assert.equal(
        (await readMusicLicenceFile(forced.licencePath)).title,
        'Calm Piano',
      );
    });
  },
);

test(
  'forced fetch preserves the previous audio and licence when replacement metadata is invalid',
  { skip: mediaToolsMissing },
  async () => {
    await withDirectory(async (directory) => {
      const source = synthesise(directory, 'src.mp3', ['-c:a', 'libmp3lame']);
      const outDirectory = path.join(directory, 'out');
      const bytes = await readFile(source);
      const { audioPath, licencePath } = await fetchOpenverseMusic(
        { id: 'track-1', outDirectory },
        { client: clientFor(detail(), bytes), now },
      );
      const licence = await readFile(licencePath);
      const original = await readFile(audioPath);
      await assert.rejects(
        fetchOpenverseMusic(
          { id: 'track-1', outDirectory, force: true },
          {
            client: clientFor(detail({ provider: 'p'.repeat(201) }), bytes),
            now,
          },
        ),
        /openverse.provider/,
      );
      assert.deepEqual(await readFile(audioPath), original);
      assert.deepEqual(await readFile(licencePath), licence);
      assert.deepEqual((await readdir(outDirectory)).sort(), [
        'music.licence.json',
        'music.mp3',
      ]);
    });
  },
);

test('fetch honors the generation lock before downloading', async () => {
  await withDirectory(async (directory) => {
    const lockPath = path.join(directory, '.music-generate.lock');
    await writeFile(lockPath, 'generation owns this lock');
    const calls: string[] = [];
    await assert.rejects(
      fetchOpenverseMusic(
        { id: 'track-1', outDirectory: directory, force: true },
        {
          client: clientFor(
            detail(),
            Buffer.from('unused'),
            'audio/mpeg',
            calls,
          ),
          now,
        },
      ),
      /Another music operation is writing to/,
    );
    assert.deepEqual(calls, []);
    assert.equal(await readFile(lockPath, 'utf8'), 'generation owns this lock');
  });
});
