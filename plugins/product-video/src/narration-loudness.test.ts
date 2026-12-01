import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  checkNarrationLoudness,
  narrationLoudnessRow,
  wholeMixLoudnessLabel,
} from './narration-loudness';

const withNarration = { audio: [{ role: 'narration' as const }] };
const withoutNarration = { audio: [{ role: 'effect' as const }, {}] };

test('loudness inside the bounds passes and reports its values', () => {
  const result = checkNarrationLoudness(withNarration, {
    integratedLufs: -16.2,
    truePeakDb: -1.9,
  });
  assert.deepEqual(result, {
    checked: true,
    integratedLufs: -16.2,
    truePeakDb: -1.9,
  });
  assert.equal(
    narrationLoudnessRow(result),
    '| Narration loudness | -16.2 LUFS integrated, -1.9 dBTP true peak (bounds -16 ±1.5 LUFS, ≤ -1.0 dBTP) |',
  );
  // The edges are inside.
  for (const integratedLufs of [-17.5, -14.5]) {
    assert.equal(
      checkNarrationLoudness(withNarration, { integratedLufs, truePeakDb: -1 })
        .checked,
      true,
    );
  }
});

test('a render that is too quiet, too loud, or peaks too high is refused with its numbers', () => {
  assert.throws(
    () =>
      checkNarrationLoudness(withNarration, {
        integratedLufs: -23.4,
        truePeakDb: -9,
      }),
    /too quiet: -23\.4 LUFS integrated, -9\.0 dBTP true peak \(bounds -16 ±1\.5 LUFS, ≤ -1\.0 dBTP\)/,
  );
  assert.throws(
    () =>
      checkNarrationLoudness(withNarration, {
        integratedLufs: -12.0,
        truePeakDb: -3,
      }),
    /too loud: -12\.0 LUFS integrated/,
  );
  assert.throws(
    () =>
      checkNarrationLoudness(withNarration, {
        integratedLufs: -16,
        truePeakDb: -0.4,
      }),
    /true peak is too high: -16\.0 LUFS integrated, -0\.4 dBTP/,
  );
  // Digital silence has no integrated loudness at all.
  assert.throws(
    () =>
      checkNarrationLoudness(withNarration, {
        integratedLufs: -Infinity,
        truePeakDb: -Infinity,
      }),
    /too quiet: -inf LUFS integrated/,
  );
});

test('without a narration track nothing is measured', () => {
  let measured = false;
  const result = checkNarrationLoudness(withoutNarration, () => {
    measured = true;
    return { integratedLufs: -50, truePeakDb: 0 };
  });
  assert.deepEqual(result, { checked: false });
  assert.equal(measured, false);
  assert.equal(
    narrationLoudnessRow(result),
    '| Narration loudness | not checked: no narration track |',
  );
});

test('with a narration track the measurement runs once, when asked for lazily', () => {
  let calls = 0;
  checkNarrationLoudness(withNarration, () => {
    calls += 1;
    return { integratedLufs: -16, truePeakDb: -2 };
  });
  assert.equal(calls, 1);
});

test('a music-only mix is checked against the same bound and labelled Music', () => {
  const musicOnly = { audio: [{ role: 'music' as const }] };
  const result = checkNarrationLoudness(musicOnly, {
    integratedLufs: -16.4,
    truePeakDb: -2,
  });
  assert.equal(result.checked, true);
  assert.equal(wholeMixLoudnessLabel(musicOnly), 'Music');
  assert.match(
    narrationLoudnessRow(result, 'Music'),
    /^\| Music loudness \| -16\.4 LUFS integrated/,
  );
  assert.throws(
    () =>
      checkNarrationLoudness(musicOnly, {
        integratedLufs: -22,
        truePeakDb: -5,
      }),
    /Music loudness is too quiet: -22\.0 LUFS integrated.*the music may be missing/,
  );
  // Narration keeps its label when both exist.
  assert.equal(
    wholeMixLoudnessLabel({
      audio: [{ role: 'music' as const }, { role: 'narration' as const }],
    }),
    'Narration',
  );
});
