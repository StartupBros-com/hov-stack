import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  captionTiming,
  cutPoints,
  findNewSourceOverlaps,
  locateParts,
  overlapMessage,
  planSceneTiming,
  remapTimelineMs,
  shortfallMessage,
  sourceWindowShortfall,
  sourceWindowShortfalls,
  speechSpans,
} from './narration-read';

test('parts are located in order, so a repeated phrase never matches an earlier part', () => {
  const parts = ['Go now.', 'Go now.', 'Done.'];
  const text = parts.join('\n\n');
  assert.deepEqual(locateParts(text, parts), [
    { start: 0, end: 7 },
    { start: 9, end: 16 },
    { start: 18, end: 23 },
  ]);
  assert.throws(() => locateParts('Only one.', ['Only one.', 'Two']), /part 2/);
});

test('ranges count code points, matching the alignment arrays', () => {
  const parts = ['A \u{1F600} b', 'C'];
  const ranges = locateParts(parts.join('\n\n'), parts);
  assert.deepEqual(ranges, [
    { start: 0, end: 5 },
    { start: 7, end: 8 },
  ]);
});

test('speech spans run from a part first character to its last', () => {
  const alignment = {
    character_start_times_seconds: [0.5, 0.6, 0.7, 1.0, 2.0, 2.1],
    character_end_times_seconds: [0.6, 0.7, 0.9, 1.1, 2.1, 2.4],
  };
  const spans = speechSpans(alignment, [
    { start: 0, end: 3 },
    { start: 4, end: 6 },
  ]);
  assert.deepEqual(spans, [
    { startS: 0.5, endS: 0.9 },
    { startS: 2.0, endS: 2.4 },
  ]);
  assert.throws(
    () => speechSpans(alignment, [{ start: 5, end: 9 }]),
    /no aligned characters/,
  );
});

test('cut points sit at the midpoint of each gap, from zero to the total', () => {
  const cuts = cutPoints(
    [
      { startS: 0.4, endS: 2.0 },
      { startS: 3.0, endS: 5.8 },
      { startS: 6.8, endS: 9.8 },
    ],
    10.3,
  );
  assert.deepEqual(
    cuts.map((cut) => Number(cut.toFixed(6))),
    [0, 2.5, 6.3, 10.3],
  );
  assert.deepEqual(cutPoints([{ startS: 1, endS: 2 }], 3), [0, 3]);
});

const baseTiming = {
  fps: 30,
  cutStartS: 10,
  cutEndS: 12,
  speechStartS: 10.5,
  speechEndS: 11.5,
  padMs: 500,
};

test('a scene keeps its planned length when that is the longest need', () => {
  const timing = planSceneTiming({ ...baseTiming, floorMs: 6_000 });
  assert.equal(timing.frames, 180);
  assert.equal(timing.ms, 6_000);
  assert.equal(timing.speechStartRelMs, 500);
  assert.equal(timing.speechEndRelMs, 1_500);
});

test('the speech plus the pause can set the length', () => {
  // speech ends 1.5 s in, plus 0.9 s: 72 frames; the cut is 60 and the floor 30.
  const timing = planSceneTiming({
    ...baseTiming,
    floorMs: 1_000,
    padMs: 900,
  });
  assert.equal(timing.frames, 45 + 27);
  assert.equal(timing.ms, 2_400);
});

test('the whole cut can set the length, so a scene never plays over the next speech', () => {
  const timing = planSceneTiming({
    ...baseTiming,
    cutEndS: 14,
    floorMs: 1_000,
    padMs: 0,
  });
  assert.equal(timing.frames, 120);
});

test('a scene authored from whole frames does not gain a frame', () => {
  // 1667 ms is 50 frames at 30 fps; ceil(1667 * 30 / 1000) would be 51.
  const timing = planSceneTiming({
    fps: 30,
    floorMs: 1_667,
    cutStartS: 0,
    cutEndS: 1,
    speechStartS: 0.1,
    speechEndS: 0.5,
    padMs: 0,
  });
  assert.equal(timing.frames, 50);
});

const alignmentForLines = (() => {
  // Part text: "Open it. Read it. Done." starting at character 4 of the read.
  const part = 'Open it. Read it. Done.';
  const starts = Array.from(
    { length: 4 + part.length },
    (_, index) => 100 + index * 0.2,
  );
  return { part, alignment: { character_start_times_seconds: starts } };
})();

function captions(
  overrides: Partial<Parameters<typeof captionTiming>[0]> = {},
) {
  return captionTiming({
    fps: 30,
    partText: alignmentForLines.part,
    partStart: 4,
    lines: ['Open it.', 'Read it.', 'Done.'],
    alignment: alignmentForLines.alignment,
    cutStartS: 100.4,
    sceneMs: 6_000,
    speechEndRelMs: 4_000,
    minCaptionMs: 200,
    ...overrides,
  });
}

test('captions start at 0, lead the speech by two frames, and end where the next starts', () => {
  const timed = captions();
  // "Read it." is at part index 9: read char 13, starting at 100 + 13 * 0.2 = 102.6 s.
  // (102.6 - 100.4) * 1000 = 2200 ms, less 2 frames (67 ms).
  assert.deepEqual(timed[0], { text: 'Open it.', startMs: 0, endMs: 2_133 });
  assert.equal(timed[1]?.startMs, 2_133);
  // "Done." at part index 18: read char 22, 104.4 s, 4000 ms - 67 ms.
  assert.deepEqual(timed[1], {
    text: 'Read it.',
    startMs: 2_133,
    endMs: 3_933,
  });
  // The last line ends 6 frames (200 ms) after the speech.
  assert.deepEqual(timed[2], { text: 'Done.', startMs: 3_933, endMs: 4_200 });
});

test('the last caption ends at the scene end when that comes first', () => {
  const timed = captions({ minCaptionMs: 100, sceneMs: 4_100 });
  assert.equal(timed[2]?.endMs, 4_100);
});

test('a caption shown for less than the minimum is refused with its line and length', () => {
  assert.throws(
    () => captions({ minCaptionMs: 1_200 }),
    /Caption "Done\." would show for 267 ms, under the 1200 ms minimum/,
  );
});

test('a caption line that is not in the part, or is out of order, is refused', () => {
  assert.throws(
    () => captions({ lines: ['Open it.', 'Missing line.'] }),
    /Caption "Missing line\." is not in the narration text/,
  );
  assert.throws(
    () => captions({ lines: ['Read it.', 'Open it.'] }),
    /Caption "Open it\." is not in the narration text/,
  );
});

test('a time keeps its offset inside the scene that holds it', () => {
  const oldDurations = [1_000, 2_000, 1_000];
  const newDurations = [1_500, 2_000, 3_000];
  assert.equal(remapTimelineMs(oldDurations, newDurations, 0), 0);
  assert.equal(remapTimelineMs(oldDurations, newDurations, 500), 500);
  // 1500 is 500 ms into scene two, which now starts at 1500.
  assert.equal(remapTimelineMs(oldDurations, newDurations, 1_500), 2_000);
  // A boundary belongs to the later scene.
  assert.equal(remapTimelineMs(oldDurations, newDurations, 1_000), 1_500);
  assert.equal(remapTimelineMs(oldDurations, newDurations, 3_000), 3_500);
  assert.equal(remapTimelineMs(oldDurations, newDurations, 4_000), 6_500);
  assert.throws(
    () => remapTimelineMs(oldDurations, newDurations, 4_001),
    /past the end/,
  );
  assert.throws(() => remapTimelineMs([1], [1, 2], 0), /same number/);
});

const reference = (source: string, startMs: number, playbackRate = 1) => ({
  source,
  startMs,
  playbackRate,
});

test('a window that fits its source has no shortfall', () => {
  assert.equal(
    sourceWindowShortfall({
      durationMs: 3_000,
      primary: reference('a', 1_000),
      sourceDurationsMs: { a: 4_000 },
    }),
    0,
  );
});

test('a speed-up multiplies the window, and the shortfall says by how much', () => {
  const input = {
    durationMs: 3_000,
    primary: reference('a', 1_000, 2),
    sourceDurationsMs: { a: 6_500 },
  };
  assert.equal(sourceWindowShortfall(input), 500);
  const [entry] = sourceWindowShortfalls(input);
  assert.ok(entry);
  assert.equal(
    shortfallMessage('demo', entry, '/work/read'),
    'scene "demo" now needs 6000 ms of source "a" from 1000 ms at 2x, but the source ends at 6500 ms: 500 ms short. Start the clip earlier, use a longer recording, or shorten the narration. The read is saved in /work/read and a re-run reuses it.',
  );
});

test('the secondary of a split layout is checked too', () => {
  const input = {
    durationMs: 2_000,
    primary: reference('a', 0),
    secondary: reference('b', 1_500),
    sourceDurationsMs: { a: 10_000, b: 3_000 },
  };
  assert.equal(sourceWindowShortfall(input), 500);
  assert.equal(sourceWindowShortfalls(input)[0]?.stream, 'secondary');
  assert.throws(
    () => sourceWindowShortfall({ ...input, sourceDurationsMs: { a: 10_000 } }),
    /No probed duration for source "b"/,
  );
});

const clipScene = (
  id: string,
  durationMs: number,
  startMs: number,
  source = 'a',
) => ({ id, durationMs, primary: reference(source, startMs) });

test('a clip that now reads into another clip is reported with both windows', () => {
  const before = [clipScene('one', 2_000, 0), clipScene('two', 2_000, 2_000)];
  const after = [clipScene('one', 3_000, 0), clipScene('two', 2_000, 2_000)];
  const overlaps = findNewSourceOverlaps({ before, after });
  assert.deepEqual(overlaps, [
    {
      scene: 'one',
      source: 'a',
      endMs: 3_000,
      other: 'two',
      otherStartMs: 2_000,
    },
  ]);
  assert.equal(
    overlapMessage(overlaps[0]!, '/work/read'),
    'scene "one" now reads source "a" up to 3000 ms, into scene "two" which starts at 2000 ms: the same footage would play twice. Move "two" later, start "one" earlier, or pass --allow-overlap. The read is saved in /work/read and a re-run reuses it.',
  );
});

test('an overlap the input plan already had is left alone', () => {
  const before = [clipScene('one', 2_000, 0), clipScene('two', 2_000, 1_000)];
  const after = [clipScene('one', 3_000, 0), clipScene('two', 2_000, 1_000)];
  assert.deepEqual(findNewSourceOverlaps({ before, after }), []);
});

test('clips on different sources never overlap, and slack keeps them apart', () => {
  const before = [
    clipScene('one', 2_000, 0, 'a'),
    clipScene('two', 2_000, 0, 'b'),
  ];
  const after = [
    clipScene('one', 4_000, 0, 'a'),
    clipScene('two', 2_000, 0, 'b'),
  ];
  assert.deepEqual(findNewSourceOverlaps({ before, after }), []);
  const slack = [clipScene('one', 2_000, 0), clipScene('two', 2_000, 5_000)];
  assert.deepEqual(
    findNewSourceOverlaps({
      before: slack,
      after: [clipScene('one', 4_000, 0), slack[1]!],
    }),
    [],
  );
});

test('a split clip is checked through its secondary reference as well', () => {
  const split = (durationMs: number) => ({
    id: 'pair',
    durationMs,
    primary: reference('a', 0),
    secondary: reference('b', 0),
  });
  const before = [split(1_000), clipScene('solo', 1_000, 1_000, 'b')];
  const after = [split(2_000), clipScene('solo', 1_000, 1_000, 'b')];
  const [overlap] = findNewSourceOverlaps({ before, after });
  assert.equal(overlap?.source, 'b');
  assert.equal(overlap?.other, 'solo');
});
