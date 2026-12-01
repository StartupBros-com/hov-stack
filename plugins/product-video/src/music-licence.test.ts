import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import {
  link,
  mkdtemp,
  readdir,
  rm,
  stat,
  symlink,
  writeFile,
} from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

import {
  allowedMusicLicences,
  elevenLabsMusicTermsUrl,
  getMusicLicenceProblems,
  musicCreditLine,
  musicLicenceEditNote,
  musicLicenceLabel,
  parseMusicLicence,
  type MusicLicence,
} from './music-licence';
import {
  musicLicencePathFor,
  readMusicLicenceFile,
  sha256OfFile,
  writeMusicLicenceFile,
} from './music-licence-files';

const sha = 'a'.repeat(64);
const base = {
  schemaVersion: 1,
  kind: 'music-licence',
  sha256: sha,
  title: 'Sunrise Loop',
  obtainedAt: '2026-12-01T10:00:00.000Z',
} as const;

function elevenlabs(overrides: Record<string, unknown> = {}): MusicLicence {
  return parseMusicLicence({
    ...base,
    source: 'elevenlabs',
    licence: 'elevenlabs-paid-plan',
    licenceUrl: elevenLabsMusicTermsUrl,
    elevenlabs: {
      modelId: 'music_v2_5',
      songId: 'song-1',
      prompt: 'calm ambient pads',
      musicLengthMs: 30_000,
      forceInstrumental: true,
      planTier: 'pro',
    },
    ...overrides,
  });
}

function openverse(overrides: Record<string, unknown> = {}): MusicLicence {
  return parseMusicLicence({
    ...base,
    source: 'openverse',
    licence: 'cc0',
    licenceUrl: 'https://creativecommons.org/publicdomain/zero/1.0/',
    sourceUrl: 'https://example.org/track/1',
    creator: 'A. Composer',
    openverse: { id: 'abc', provider: 'jamendo', source: 'jamendo' },
    ...overrides,
  });
}

const ccByAttribution = `"Sunrise Loop" by A. Composer, https://example.org/track/1, CC BY 3.0 https://creativecommons.org/licenses/by/3.0/. ${musicLicenceEditNote}`;

function ccBy(overrides: Record<string, unknown> = {}): MusicLicence {
  return openverse({
    licence: 'cc-by',
    licenceVersion: '3.0',
    licenceUrl: 'https://creativecommons.org/licenses/by/3.0/',
    attribution: ccByAttribution,
    ...overrides,
  });
}

function supplied(overrides: Record<string, unknown> = {}): MusicLicence {
  return parseMusicLicence({
    ...base,
    source: 'supplied',
    licence: 'supplied',
    statement: 'Bought from a stock site; the licence covers video use.',
    ...overrides,
  });
}

test('every allowed kind passes the cross-field rules', () => {
  assert.deepEqual(getMusicLicenceProblems(elevenlabs()), []);
  assert.deepEqual(getMusicLicenceProblems(openverse()), []);
  assert.deepEqual(getMusicLicenceProblems(openverse({ licence: 'pdm' })), []);
  assert.deepEqual(getMusicLicenceProblems(ccBy()), []);
  assert.deepEqual(getMusicLicenceProblems(supplied()), []);
  assert.equal(allowedMusicLicences.length, 5);
});

test('licences that cannot back a video soundtrack are refused by the schema', () => {
  for (const bad of ['by-sa', 'by-nd', 'by-nc', 'sampling+', 'nc-sampling+']) {
    assert.throws(
      () => openverse({ licence: bad }),
      /licence/,
      `${bad} should be refused`,
    );
  }
});

test('cc-by needs a creator and an edit-noted attribution', () => {
  assert.ok(
    getMusicLicenceProblems(ccBy({ creator: undefined })).some((p) =>
      p.includes('creator'),
    ),
  );
  assert.ok(
    getMusicLicenceProblems(ccBy({ attribution: undefined })).some((p) =>
      p.includes('attribution'),
    ),
  );
  assert.ok(
    getMusicLicenceProblems(
      ccBy({ attribution: '"Sunrise Loop" by A. Composer, CC BY 3.0' }),
    ).some((p) => p.includes('attribution')),
  );
});

test('openverse needs its block, source URL and licence URL', () => {
  const problems = getMusicLicenceProblems(
    openverse({
      openverse: undefined,
      sourceUrl: undefined,
      licenceUrl: undefined,
    }),
  );
  assert.equal(problems.length, 3);
});

test('elevenlabs refuses a free tier, a missing block and a wrong terms URL', () => {
  const free = elevenlabs({
    elevenlabs: {
      modelId: 'music_v2_5',
      songId: null,
      prompt: 'x',
      musicLengthMs: 5_000,
      forceInstrumental: true,
      planTier: 'Free',
    },
  });
  assert.ok(getMusicLicenceProblems(free).some((p) => p.includes('free')));
  assert.ok(
    getMusicLicenceProblems(elevenlabs({ elevenlabs: undefined })).length > 0,
  );
  assert.ok(
    getMusicLicenceProblems(
      elevenlabs({ licenceUrl: 'https://example.org/terms' }),
    ).length > 0,
  );
  assert.ok(
    getMusicLicenceProblems(elevenlabs({ licence: 'cc0' })).some((p) =>
      p.includes('elevenlabs-paid-plan'),
    ),
  );
});

test('supplied needs a statement', () => {
  assert.ok(
    getMusicLicenceProblems(supplied({ statement: undefined })).length > 0,
  );
  assert.ok(getMusicLicenceProblems(supplied({ statement: '   ' })).length > 0);
});

test('parse names the bad field and rejects unknown keys', () => {
  assert.throws(
    () =>
      parseMusicLicence({
        ...base,
        source: 'supplied',
        licence: 'supplied',
        sha256: 'zz',
      }),
    /sha256/,
  );
  assert.throws(() => supplied({ extra: true }), /Music licence is invalid/);
  assert.throws(
    () => supplied({ licenceUrl: 'http://example.org/x' }),
    /licenceUrl/,
  );
  assert.throws(() => supplied({ obtainedAt: 'yesterday' }), /obtainedAt/);
  assert.throws(() => parseMusicLicence(null, 'Plan'), /Plan is invalid/);
});

test('labels and credit lines per kind', () => {
  assert.equal(musicLicenceLabel(ccBy()), 'CC BY 3.0');
  assert.equal(musicLicenceLabel(openverse()), 'CC0');
  assert.equal(
    musicLicenceLabel(openverse({ licence: 'pdm' })),
    'Public domain',
  );
  assert.equal(musicLicenceLabel(elevenlabs()), 'ElevenLabs (paid plan)');
  assert.equal(musicLicenceLabel(supplied()), 'Supplied by the operator');

  assert.deepEqual(musicCreditLine(ccBy()), {
    line: ccByAttribution,
    required: true,
  });
  const cc0 = musicCreditLine(openverse());
  assert.equal(cc0.required, false);
  assert.match(cc0.line ?? '', /Sunrise Loop/);
  assert.deepEqual(musicCreditLine(elevenlabs()), {
    line: null,
    required: false,
  });
  assert.deepEqual(musicCreditLine(supplied()), {
    line: null,
    required: false,
  });
  // An attribution is recorded for a supplied track only when its licence asks for one.
  assert.deepEqual(musicCreditLine(supplied({ attribution: 'Track by X' })), {
    line: 'Track by X',
    required: true,
  });
});

test('licence path sits next to the audio', () => {
  assert.equal(
    musicLicencePathFor('/a/b/music.mp3'),
    path.join('/a/b', 'music.licence.json'),
  );
});

test('write then read round trips, mode 0644, no temp files left', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'music-licence-'));
  try {
    const file = path.join(dir, 'music.licence.json');
    const record = ccBy();
    await writeMusicLicenceFile(file, record);
    assert.deepEqual(await readMusicLicenceFile(file), record);
    assert.equal((await stat(file)).mode & 0o777, 0o644);
    assert.deepEqual(await readdir(dir), ['music.licence.json']);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('write refuses to overwrite unless forced, and refuses unusable records', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'music-licence-'));
  try {
    const file = path.join(dir, 'music.licence.json');
    await writeMusicLicenceFile(file, supplied());
    await assert.rejects(
      writeMusicLicenceFile(file, supplied({ title: 'Other' })),
      /Refusing to overwrite/,
    );
    assert.equal((await readMusicLicenceFile(file)).title, 'Sunrise Loop');
    await writeMusicLicenceFile(file, supplied({ title: 'Other' }), {
      force: true,
    });
    assert.equal((await readMusicLicenceFile(file)).title, 'Other');
    await assert.rejects(
      writeMusicLicenceFile(
        path.join(dir, 'bad.licence.json'),
        supplied({ statement: undefined }),
      ),
      /not usable/,
    );
    assert.deepEqual((await readdir(dir)).sort(), ['music.licence.json']);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('read refuses bad JSON, unusable records, symlinks and hard links', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'music-licence-'));
  try {
    const junk = path.join(dir, 'junk.json');
    await writeFile(junk, 'not json');
    await assert.rejects(readMusicLicenceFile(junk), /not valid JSON/);

    const unusable = path.join(dir, 'unusable.json');
    await writeFile(
      unusable,
      JSON.stringify({ ...supplied(), statement: undefined }),
    );
    await assert.rejects(readMusicLicenceFile(unusable), /not usable/);

    const good = path.join(dir, 'good.json');
    await writeMusicLicenceFile(good, supplied());
    const sym = path.join(dir, 'sym.json');
    await symlink(good, sym);
    await assert.rejects(readMusicLicenceFile(sym), /symbolic link/);
    const hard = path.join(dir, 'hard.json');
    await link(good, hard);
    await assert.rejects(readMusicLicenceFile(good), /hard-link/);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('sha256OfFile matches a reference digest', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'music-licence-'));
  try {
    const file = path.join(dir, 'a.bin');
    const bytes = Buffer.from('some audio bytes');
    await writeFile(file, bytes);
    assert.equal(
      await sha256OfFile(file),
      createHash('sha256').update(bytes).digest('hex'),
    );
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
