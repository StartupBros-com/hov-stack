import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  type MusicLicence,
  elevenLabsMusicTermsUrl,
  musicLicenceEditNote,
} from './music-licence';
import {
  collectMusicCredits,
  musicCreditsSection,
  musicLicenceRows,
} from './music-verification';

const sha256 = 'a'.repeat(64);

const ccBy: MusicLicence = {
  schemaVersion: 1,
  kind: 'music-licence',
  sha256,
  source: 'openverse',
  licence: 'cc-by',
  licenceVersion: '3.0',
  licenceUrl: 'https://creativecommons.org/licenses/by/3.0/',
  title: 'Calm Bed',
  creator: 'Example Artist',
  sourceUrl: 'https://example.com/tracks/1',
  attribution: `"Calm Bed" by Example Artist (https://example.com/tracks/1), CC BY 3.0. ${musicLicenceEditNote}`,
  obtainedAt: '2026-12-01T00:00:00.000Z',
  openverse: { id: 'abc', provider: 'jamendo', source: 'jamendo' },
};

const generated: MusicLicence = {
  schemaVersion: 1,
  kind: 'music-licence',
  sha256,
  source: 'elevenlabs',
  licence: 'elevenlabs-paid-plan',
  licenceUrl: elevenLabsMusicTermsUrl,
  title: 'Generated bed',
  obtainedAt: '2026-12-01T00:00:00.000Z',
  elevenlabs: {
    modelId: 'music_v2_5',
    songId: 'song-1',
    prompt: 'warm ambient pads',
    musicLengthMs: 30_000,
    forceInstrumental: true,
    planTier: 'creator',
  },
};

function manifestWith(...tracks: object[]) {
  return { audio: tracks as { id: string; role?: string | undefined }[] };
}

test('a music track with an allowed record reports "recorded", never "cleared"', () => {
  const { rows, failures } = musicLicenceRows(
    manifestWith({ id: 'bed', role: 'music', licence: ccBy }),
  );
  assert.deepEqual(failures, []);
  assert.deepEqual(rows, [
    '| Music licence | recorded: CC BY 3.0 - "Calm Bed" by Example Artist (openverse) |',
  ]);
  assert.doesNotMatch(rows.join(), /cleared|licensed/i);
});

test('a generated track without a creator omits "by"', () => {
  const { rows } = musicLicenceRows(
    manifestWith({ id: 'bed', role: 'music', licence: generated }),
  );
  assert.equal(
    rows[0],
    '| Music licence | recorded: ElevenLabs (paid plan) - "Generated bed" (elevenlabs) |',
  );
});

test('a missing record fails with a hint', () => {
  const { rows, failures } = musicLicenceRows(
    manifestWith({ id: 'bed', role: 'music' }),
  );
  assert.equal(failures.length, 1);
  assert.match(failures[0] ?? '', /Music track bed has no licence record/);
  assert.match(rows[0] ?? '', /^\| Music licence \| FAILED: /);
});

test('a record of a refused kind or a free plan fails', () => {
  const free = {
    ...generated,
    elevenlabs: { ...generated.elevenlabs, planTier: 'free' },
  };
  const result = musicLicenceRows(
    manifestWith(
      { id: 'a', role: 'music', licence: free },
      { id: 'b', role: 'music', licence: { ...ccBy, licence: 'by-nc' } },
      {
        id: 'c',
        role: 'music',
        licence: { ...ccBy, creator: undefined, attribution: 'x' },
      },
    ),
  );
  assert.equal(result.failures.length, 3);
  assert.match(result.failures[0] ?? '', /free plan/);
  assert.match(result.failures[1] ?? '', /is invalid at licence/);
  assert.match(result.failures[2] ?? '', /needs a creator/);
  assert.equal(result.rows.length, 3);
});

test('no music track gives the not-checked row and no failure', () => {
  const result = musicLicenceRows(
    manifestWith({ id: 'vo', role: 'narration' }, { id: 'x' }),
  );
  assert.deepEqual(result, {
    failures: [],
    rows: ['| Music licence | not checked: no music track |'],
  });
});

test('a pipe in a title cannot break the table row', () => {
  const { rows } = musicLicenceRows(
    manifestWith({
      id: 'bed',
      role: 'music',
      licence: { ...generated, title: 'A | B' },
    }),
  );
  assert.match(rows[0] ?? '', /"A \\\| B"/);
});

test('credits: CC BY is required, CC0 is a courtesy, generated needs none', () => {
  const cc0: MusicLicence = {
    ...ccBy,
    licence: 'cc0',
    licenceVersion: '1.0',
    attribution: undefined,
  };
  assert.deepEqual(
    collectMusicCredits(
      manifestWith({ id: 'a', role: 'music', licence: ccBy }),
    ),
    [{ line: ccBy.attribution, required: true }],
  );
  const optional = collectMusicCredits(
    manifestWith({ id: 'a', role: 'music', licence: cc0 }),
  );
  assert.equal(optional.length, 1);
  assert.equal(optional[0]?.required, false);
  assert.deepEqual(
    collectMusicCredits(
      manifestWith({ id: 'a', role: 'music', licence: generated }),
    ),
    [],
  );
});

test('the credits section lists lines once, or says none required', () => {
  const twice = musicCreditsSection(
    manifestWith(
      { id: 'a', role: 'music', licence: ccBy },
      { id: 'b', role: 'music', licence: ccBy },
    ),
  );
  assert.match(twice, /^## Music credits\n/);
  assert.equal(twice.split(musicLicenceEditNote).length - 1, 1);
  assert.match(twice, /Content ID/);

  assert.match(
    musicCreditsSection(
      manifestWith({ id: 'a', role: 'music', licence: generated }),
    ),
    /None required\./,
  );
  assert.match(
    musicCreditsSection(manifestWith({ id: 'v' })),
    /None required\./,
  );

  assert.match(
    musicCreditsSection(
      manifestWith({
        id: 'a',
        role: 'music',
        licence: { ...ccBy, licence: 'pdm', attribution: undefined },
      }),
    ),
    /optional courtesy credit/,
  );
});
