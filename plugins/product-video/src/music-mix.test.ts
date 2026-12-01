import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  buildMusicGain,
  defaultMusicDuckDb,
  mergeSpeechFrames,
  musicDuckAttackMs,
  musicDuckMergeGapMs,
  musicDuckReleaseMs,
  musicFadeInMs,
  musicFadeFrames,
  musicFadeMaxShare,
  musicFadeOutMs,
  musicFadeVolumeFilter,
  musicLoudnessTargetLufs,
  musicTruePeakCeilingDb,
} from './music-mix';

// At 30 fps: fade-in 15 frames, fade-out 45, attack 7.5, release 18, merge 45.
const fps = 30;
const floor15 = 10 ** (-15 / 20);

function near(actual: number, expected: number, message?: string): void {
  assert.ok(
    Math.abs(actual - expected) < 1e-9,
    `${message ?? 'gain'}: expected ${expected}, got ${actual}`,
  );
}

function gainFor(
  overrides: Partial<Parameters<typeof buildMusicGain>[0]> = {},
): (frame: number) => number {
  return buildMusicGain({
    atFrame: 0,
    duckDb: defaultMusicDuckDb,
    durationFrames: 600,
    fps,
    speechFrames: [],
    volume: 0.8,
    ...overrides,
  });
}

test('exported constants carry the agreed values', () => {
  assert.equal(musicFadeInMs, 500);
  assert.equal(musicFadeOutMs, 1500);
  assert.equal(musicDuckAttackMs, 250);
  assert.equal(musicDuckReleaseMs, 600);
  assert.equal(musicDuckMergeGapMs, 1500);
  assert.equal(defaultMusicDuckDb, 15);
  assert.equal(musicLoudnessTargetLufs, -16);
  assert.equal(musicTruePeakCeilingDb, -2);
});

test('fade-in rises linearly from silence over 500 ms', () => {
  const gain = gainFor();
  near(gain(0), 0, 'first frame');
  near(gain(7.5), 0.4, 'half way');
  near(gain(15), 0.8, 'end of fade-in');
  near(gain(300), 0.8, 'steady state');
});

test('fade-out falls linearly to silence on the last frame over 1500 ms', () => {
  const gain = gainFor();
  near(gain(554), 0.8, 'fade-out has not started');
  near(gain(576.5), 0.4, 'half way');
  near(gain(599), 0, 'last frame');
});

test('a track shorter than both full fades still reaches its volume', () => {
  // 20 frames: the fades shrink to 1.25 in and 3.75 out, a quarter of the track.
  const gain = gainFor({ durationFrames: 20 });
  for (let frame = 0; frame < 20; frame += 1) {
    assert.ok(gain(frame) <= 0.8);
    assert.ok(gain(frame) >= 0);
  }
  near(gain(0), 0);
  near(gain(19), 0);
  near(gain(10), 0.8);
  near(gain(17), 0.8 * (2 / 3.75));
});

test('duck holds at the configured depth through speech, with ramps either side', () => {
  const gain = gainFor({ speechFrames: [[100, 200]], volume: 1 });
  near(gain(92), 1, 'before the attack ramp');
  near(gain(92.5), 1, 'attack ramp starts');
  near(gain(96.25), 1 - (1 - floor15) / 2, 'attack mid-point');
  near(gain(100), floor15, 'speech starts');
  near(gain(150), floor15, 'inside speech');
  near(gain(199), floor15, 'last speech frame');
  near(gain(200), floor15, 'release starts');
  near(gain(209), floor15 + (1 - floor15) / 2, 'release mid-point');
  near(gain(218), 1, 'release ends');
  near(gain(300), 1, 'back at full level');
});

test('the duck depth follows duckDb and 0 dB disables ducking', () => {
  near(
    gainFor({ duckDb: 6, speechFrames: [[100, 200]], volume: 1 })(150),
    10 ** (-6 / 20),
  );
  near(gainFor({ duckDb: 0, speechFrames: [[100, 200]], volume: 1 })(150), 1);
  near(
    gainFor({ duckDb: 30, speechFrames: [[100, 200]], volume: 1 })(150),
    10 ** (-30 / 20),
  );
});

test('the default duck depth is 15 dB', () => {
  near(floor15, 0.1778279410038923);
  near(gainFor({ speechFrames: [[100, 200]], volume: 1 })(150), floor15);
});

test('speech gaps under 1500 ms are merged, a gap of exactly 1500 ms is not', () => {
  assert.deepEqual(
    mergeSpeechFrames(
      [
        [230, 300],
        [100, 200],
      ],
      fps,
    ),
    [[100, 300]],
  );
  assert.deepEqual(
    mergeSpeechFrames(
      [
        [100, 200],
        [245, 300],
      ],
      fps,
    ),
    [
      [100, 200],
      [245, 300],
    ],
  );
  assert.deepEqual(
    mergeSpeechFrames(
      [
        [100, 400],
        [150, 200],
      ],
      fps,
    ),
    [[100, 400]],
    'a contained range does not shrink the merge',
  );
  assert.deepEqual(mergeSpeechFrames([[50, 50]], fps), []);

  const merged = gainFor({
    speechFrames: [
      [100, 200],
      [230, 300],
    ],
    volume: 1,
  });
  near(merged(215), floor15, 'the short pause stays ducked');
  const split = gainFor({
    speechFrames: [
      [100, 200],
      [245, 300],
    ],
    volume: 1,
  });
  near(split(222), 1, 'a long pause lets the bed back up');
});

test('a track starting after frame 0 reads speech in absolute frames', () => {
  // The Remotion callback frame counts from the Sequence start (see the note
  // in music-mix.ts), so sequence frame 40 is absolute frame 100.
  const gain = gainFor({
    atFrame: 60,
    durationFrames: 400,
    speechFrames: [[100, 200]],
    volume: 1,
  });
  near(gain(32.5), 1, 'attack starts at absolute 92.5');
  near(gain(36.25), 1 - (1 - floor15) / 2, 'attack mid-point');
  near(gain(40), floor15, 'speech starts at absolute 100');
  near(gain(139), floor15, 'last speech frame');
  near(gain(149), floor15 + (1 - floor15) / 2, 'release mid-point');
  near(gain(158), 1, 'release ends');
  near(gain(0), 0, 'the fade-in still starts at the sequence start');
  near(gain(399), 0, 'the fade-out ends at the sequence end');
});

test('speech ahead of the track start ducks its opening frames', () => {
  const gain = gainFor({
    atFrame: 100,
    speechFrames: [[0, 130]],
    volume: 1,
  });
  near(gain(15), floor15, 'inside speech after the fade-in');
  near(gain(30), floor15, 'speech ends at absolute 130');
  near(gain(48), 1, 'release ends 18 frames later');
});

test('the gain never exceeds the volume or drops below zero', () => {
  for (const volume of [0, 0.25, 0.8, 1]) {
    const gain = gainFor({
      atFrame: 30,
      speechFrames: [
        [100, 200],
        [260, 300],
        [500, 520],
      ],
      volume,
    });
    for (let frame = -10; frame <= 610; frame += 0.5) {
      const value = gain(frame);
      assert.ok(value <= volume, `frame ${frame}: ${value} > ${volume}`);
      assert.ok(value >= 0, `frame ${frame}: ${value} < 0`);
      assert.ok(Number.isFinite(value));
    }
  }
});

test('fades keep their full length from 8 s up and shrink together below it', () => {
  assert.equal(musicFadeMaxShare, 0.25);
  assert.deepEqual(musicFadeFrames(600, fps), { fadeIn: 15, fadeOut: 45 });
  assert.deepEqual(musicFadeFrames(240, fps), { fadeIn: 15, fadeOut: 45 });
  assert.deepEqual(musicFadeFrames(120, fps), { fadeIn: 7.5, fadeOut: 22.5 });
  assert.deepEqual(musicFadeFrames(30, fps), {
    fadeIn: 1.875,
    fadeOut: 5.625,
  });
  // A 2 s bed reaches full volume a quarter of the way into its fade budget.
  const gain = gainFor({ durationFrames: 60, volume: 1 });
  near(gain(0), 0, 'first frame');
  near(gain(3.75), 1, 'end of the shortened fade-in');
  near(gain(59 - 11.25), 1, 'start of the shortened fade-out');
  near(gain(59), 0, 'last frame');
});

test('the ffmpeg fade filter prepare measures with follows the render gain frame by frame', () => {
  for (const durationMs of [1_000, 2_000, 3_000, 4_000, 8_000, 60_000]) {
    const filter = musicFadeVolumeFilter(durationMs, fps);
    const expression = /^volume='([^']+)':eval=frame$/.exec(filter)?.[1];
    assert.ok(expression, filter);
    const fade = new Function(
      't',
      `return ${expression.replace(/\b(min|max)\(/g, 'Math.$1(')};`,
    ) as (t: number) => number;
    const durationFrames = Math.round((durationMs * fps) / 1_000);
    const gain = buildMusicGain({
      fps,
      atFrame: 0,
      durationFrames,
      volume: 1,
      duckDb: defaultMusicDuckDb,
      speechFrames: [],
    });
    for (let frame = 0; frame < durationFrames; frame += 1) {
      assert.ok(
        Math.abs(fade(frame / fps) - gain(frame)) < 1e-6,
        `${durationMs} ms, frame ${frame}: ${fade(frame / fps)} vs ${gain(frame)}`,
      );
    }
  }
});
