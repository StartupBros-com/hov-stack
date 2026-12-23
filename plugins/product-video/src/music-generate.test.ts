import assert from 'node:assert/strict';
import {
  link,
  mkdir,
  mkdtemp,
  readdir,
  readFile,
  rm,
  stat,
  symlink,
  writeFile,
} from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import type { ElevenLabsClient } from './elevenlabs';
import {
  buildMusicRequest,
  decideMusic,
  generateMusic,
} from './music-generate';
import { parseMusicLicence } from './music-licence';
import { sha256OfFile } from './music-licence-files';

const secret = 'sk-test-secret-value-123';

async function withDirectory(run: (directory: string) => Promise<void>) {
  const directory = await mkdtemp(path.join(tmpdir(), 'music-generate-'));
  try {
    await run(directory);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

function fakeClient({
  tier = 'pro' as string | null,
  songId = 'song-1' as string | null,
}: { tier?: string | null; songId?: string | null } = {}) {
  const calls: string[] = [];
  const composed: Record<string, unknown>[] = [];
  const client = {
    async getSubscription() {
      calls.push('subscription');
      return { tier, character_count: 0, character_limit: 1 };
    },
    async composeMusic(input: Record<string, unknown>) {
      calls.push('compose');
      composed.push(input);
      return { audio: Buffer.from('fake-mp3-bytes'), songId };
    },
  } as unknown as ElevenLabsClient;
  return { client, calls, composed };
}

const baseOptions = (outDirectory: string) => ({
  prompt: 'calm ambient pads',
  musicLengthMs: 20_000,
  outDirectory,
});

const fixedNow = () => new Date('2026-12-01T10:00:00.000Z');

test('the request is canonical and validated', () => {
  assert.deepEqual(
    buildMusicRequest({ prompt: '  calm pads ', musicLengthMs: 3_000 }),
    {
      modelId: 'music_v2_5',
      prompt: 'calm pads',
      musicLengthMs: 3_000,
      forceInstrumental: true,
      outputFormat: 'mp3_44100_192',
    },
  );
  for (const musicLengthMs of [2_999, 300_001, 5_000.5]) {
    assert.throws(
      () => buildMusicRequest({ prompt: 'p', musicLengthMs }),
      /--length-ms/,
    );
  }
  assert.throws(
    () => buildMusicRequest({ prompt: '  ', musicLengthMs: 5_000 }),
    /--prompt/,
  );
});

test('decideMusic reuses only a complete, identical, non-fresh generation', () => {
  const request = buildMusicRequest({ prompt: 'p', musicLengthMs: 5_000 });
  const base = {
    fresh: false,
    saved: { ...request },
    hasAudio: true,
    hasLicence: true,
    request,
  };
  assert.equal(decideMusic(base), 'reuse');
  assert.equal(decideMusic({ ...base, fresh: true }), 'new');
  assert.equal(decideMusic({ ...base, saved: undefined }), 'new');
  assert.equal(decideMusic({ ...base, hasAudio: false }), 'new');
  assert.equal(decideMusic({ ...base, hasLicence: false }), 'new');
  assert.equal(
    decideMusic({ ...base, saved: { ...request, prompt: 'other' } }),
    'new',
  );
});

test('a new generation writes audio, a licence record and request.json, and reports them', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    const { client, calls, composed } = fakeClient();
    const result = await generateMusic(baseOptions(out), {
      createClient: () => client,
      now: fixedNow,
    });
    assert.deepEqual(calls, ['subscription', 'compose']);
    assert.deepEqual(composed[0], {
      prompt: 'calm ambient pads',
      musicLengthMs: 20_000,
      modelId: 'music_v2_5',
      outputFormat: 'mp3_44100_192',
    });
    assert.equal(result.generation, 'new');
    assert.equal(result.songId, 'song-1');
    assert.equal(result.planTier, 'pro');
    assert.equal(result.musicLengthMs, 20_000);
    assert.equal(result.audioPath, path.join(out, 'music.mp3'));
    assert.equal(result.licencePath, path.join(out, 'music.licence.json'));
    assert.equal((await stat(result.audioPath)).mode & 0o777, 0o600);
    assert.equal(
      (await stat(path.join(out, 'request.json'))).mode & 0o777,
      0o600,
    );

    const record = parseMusicLicence(
      JSON.parse(await readFile(result.licencePath, 'utf8')),
    );
    assert.equal(record.sha256, await sha256OfFile(result.audioPath));
    assert.equal(record.source, 'elevenlabs');
    assert.equal(record.licence, 'elevenlabs-paid-plan');
    assert.equal(record.obtainedAt, '2026-12-01T10:00:00.000Z');
    assert.deepEqual(record.elevenlabs, {
      modelId: 'music_v2_5',
      songId: 'song-1',
      prompt: 'calm ambient pads',
      musicLengthMs: 20_000,
      forceInstrumental: true,
      planTier: 'pro',
    });
    assert.equal(
      JSON.stringify(result).includes(secret) ||
        (await readFile(result.licencePath, 'utf8')).includes(secret),
      false,
    );
  });
});

test('a saved generation is reused with no client, and a changed request or --fresh pays again', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    const first = fakeClient();
    await generateMusic(baseOptions(out), {
      createClient: () => first.client,
      now: fixedNow,
    });

    const reused = await generateMusic(baseOptions(out), {
      createClient: () => {
        throw new Error('a reused generation must not create a client');
      },
    });
    assert.equal(reused.generation, 'reused');
    assert.equal(reused.songId, 'song-1');
    assert.equal(reused.planTier, 'pro');
    assert.equal(reused.receivedMs, 0);

    const changed = fakeClient({ songId: 'song-2' });
    const second = await generateMusic(
      { ...baseOptions(out), prompt: 'driving drums' },
      { createClient: () => changed.client, now: fixedNow },
    );
    assert.equal(second.generation, 'new');
    assert.equal(second.songId, 'song-2');
    assert.deepEqual(changed.calls, ['subscription', 'compose']);

    const forced = fakeClient();
    const third = await generateMusic(
      { ...baseOptions(out), prompt: 'driving drums', fresh: true },
      { createClient: () => forced.client, now: fixedNow },
    );
    assert.equal(third.generation, 'new');
  });
});

test('a saved audio file that no longer matches its licence record is not reused', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    await generateMusic(baseOptions(out), {
      createClient: () => fakeClient().client,
      now: fixedNow,
    });
    await writeFile(path.join(out, 'music.mp3'), 'someone replaced this');
    const again = fakeClient();
    const result = await generateMusic(baseOptions(out), {
      createClient: () => again.client,
      now: fixedNow,
    });
    assert.equal(result.generation, 'new');
    assert.deepEqual(again.calls, ['subscription', 'compose']);
  });
});

test('a free plan is refused after the subscription check and before any compose call', async () => {
  await withDirectory(async (directory) => {
    for (const tier of ['free', ' Free ', null]) {
      const { client, calls } = fakeClient({ tier });
      const out = path.join(directory, `out-${String(tier).trim()}`);
      await assert.rejects(
        generateMusic(baseOptions(out), { createClient: () => client }),
        /free plan|did not report/,
      );
      assert.deepEqual(calls, ['subscription']);
      await assert.rejects(stat(path.join(out, 'music.mp3')));
    }
  });
});

test('request.json is written last: a failed licence write leaves nothing reusable', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    await mkdir(path.join(out, 'music.licence.json'), { recursive: true });
    const { client } = fakeClient();
    await assert.rejects(
      generateMusic(baseOptions(out), {
        createClient: () => client,
        now: fixedNow,
      }),
    );
    await assert.rejects(stat(path.join(out, 'request.json')));
    // Audio was written before the failure; without request.json it is not reused.
    await rm(path.join(out, 'music.licence.json'), { recursive: true });
    const retry = fakeClient();
    const result = await generateMusic(baseOptions(out), {
      createClient: () => retry.client,
      now: fixedNow,
    });
    assert.equal(result.generation, 'new');
    assert.ok((await stat(path.join(out, 'request.json'))).isFile());
  });
});

test('a failed compose, such as a refused prompt, writes nothing and surfaces the error', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    const client = {
      async getSubscription() {
        return { tier: 'pro', character_count: 0, character_limit: 1 };
      },
      async composeMusic() {
        throw new Error('ElevenLabs refused the music prompt (bad_prompt)');
      },
    } as unknown as ElevenLabsClient;
    await assert.rejects(
      generateMusic(baseOptions(out), { createClient: () => client }),
      /bad_prompt/,
    );
    await assert.rejects(stat(path.join(out, 'music.mp3')));
    await assert.rejects(stat(path.join(out, 'request.json')));
  });
});

test('a held output-folder lock refuses before any paid call and is left for its owner', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    await mkdir(out, { recursive: true });
    const lockPath = path.join(out, '.music-generate.lock');
    await writeFile(lockPath, '');
    const { client, calls } = fakeClient();
    await assert.rejects(
      generateMusic(baseOptions(out), { createClient: () => client }),
      /Another music operation is writing to/,
    );
    assert.deepEqual(calls, []);
    assert.ok((await stat(lockPath)).isFile());
  });
});

test('two runs into one folder: one is refused, and the record matches the audio left', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    const slowClient = (prompt: string) =>
      ({
        async getSubscription() {
          return { tier: 'pro', character_count: 0, character_limit: 1 };
        },
        async composeMusic() {
          await new Promise((resolve) => setTimeout(resolve, 50));
          return { audio: Buffer.from(`${prompt}-bytes`), songId: prompt };
        },
      }) as unknown as ElevenLabsClient;
    const settled = await Promise.allSettled(
      ['first', 'second'].map((prompt) =>
        generateMusic(
          { ...baseOptions(out), prompt },
          { createClient: () => slowClient(prompt), now: fixedNow },
        ),
      ),
    );
    const rejected = settled.filter((entry) => entry.status === 'rejected');
    assert.equal(rejected.length, 1);
    assert.match(
      String((rejected[0] as PromiseRejectedResult).reason),
      /Another music operation/,
    );
    const record = parseMusicLicence(
      JSON.parse(await readFile(path.join(out, 'music.licence.json'), 'utf8')),
    );
    assert.equal(
      record.sha256,
      await sha256OfFile(path.join(out, 'music.mp3')),
    );
    const request = JSON.parse(
      await readFile(path.join(out, 'request.json'), 'utf8'),
    );
    assert.equal(request.prompt, record.elevenlabs?.prompt);
    assert.deepEqual((await readdir(out)).sort(), [
      'music.licence.json',
      'music.mp3',
      'request.json',
    ]);
  });
});

test('a request.json naming another prompt does not reuse the saved song', async () => {
  await withDirectory(async (directory) => {
    const out = path.join(directory, 'music');
    const first = fakeClient();
    await generateMusic(baseOptions(out), {
      createClient: () => first.client,
      now: fixedNow,
    });
    const other = { ...baseOptions(out), prompt: 'bright synth arpeggio' };
    const savedRequest = JSON.parse(
      await readFile(path.join(out, 'request.json'), 'utf8'),
    );
    await writeFile(
      path.join(out, 'request.json'),
      `${JSON.stringify({ ...savedRequest, prompt: other.prompt }, null, 2)}\n`,
    );
    const again = fakeClient({ songId: 'song-2' });
    const result = await generateMusic(other, {
      createClient: () => again.client,
      now: fixedNow,
    });
    assert.equal(result.generation, 'new');
    assert.deepEqual(again.calls, ['subscription', 'compose']);
  });
});

test('a rejected replacement leaves the saved generation intact and reusable', async () => {
  await withDirectory(async (directory) => {
    const options = baseOptions(directory);
    const { audioPath, licencePath } = await generateMusic(options, {
      createClient: () => fakeClient().client,
      now: fixedNow,
    });
    const files = [
      audioPath,
      licencePath,
      path.join(directory, 'request.json'),
    ];
    const original = await Promise.all(files.map((file) => readFile(file)));

    const badClient = fakeClient({ songId: 's'.repeat(201) }).client;
    const compose = badClient.composeMusic.bind(badClient);
    badClient.composeMusic = async (input) => ({
      ...(await compose(input)),
      audio: Buffer.from('different-fake-mp3'),
    });
    await assert.rejects(
      generateMusic(
        { ...options, prompt: 'different prompt' },
        { createClient: () => badClient, now: fixedNow },
      ),
      /elevenlabs.songId/,
    );
    assert.deepEqual(
      await Promise.all(files.map((file) => readFile(file))),
      original,
    );
    assert.equal(
      (
        await generateMusic(options, {
          createClient: () => assert.fail('previous generation must be reused'),
        })
      ).generation,
      'reused',
    );
    assert.deepEqual((await readdir(directory)).sort(), [
      'music.licence.json',
      'music.mp3',
      'request.json',
    ]);
  });
});

test('unsuitable targets fail before any provider call', async () => {
  for (const target of ['music.mp3', 'music.licence.json', 'request.json']) {
    for (const shape of ['hard link', 'symlink', 'directory']) {
      await withDirectory(async (directory) => {
        const other = path.join(directory, 'keep');
        const output = path.join(directory, target);
        await writeFile(other, 'leave me alone');
        if (shape === 'hard link') await link(other, output);
        else if (shape === 'symlink') await symlink(other, output);
        else await mkdir(output);
        const calls: string[] = [];
        const fake = fakeClient();
        await assert.rejects(
          generateMusic(baseOptions(directory), {
            createClient: () => {
              calls.push('createClient');
              return fake.client;
            },
          }),
          /Refusing to replace a non-single-link regular file/,
        );
        assert.deepEqual(calls, [], `${target}: ${shape}`);
        assert.deepEqual(fake.calls, [], `${target}: ${shape}`);
        assert.equal(await readFile(other, 'utf8'), 'leave me alone');
      });
    }
  }
});
