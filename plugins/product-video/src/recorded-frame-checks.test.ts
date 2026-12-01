import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  emptyFrameCheckSize,
  findEmptyCaptionSlots,
  firstFrameEmptyMessage,
  getFrameCheckFailures,
  getFrameCheckRows,
  isEmptyFrame,
  lastFrameEmptyMessage,
} from './recorded-frame-checks';

const pixelCount = emptyFrameCheckSize.width * emptyFrameCheckSize.height;

function flat(level: number) {
  return new Uint8Array(pixelCount).fill(level);
}

test('a flat background is an empty frame', () => {
  assert.equal(isEmptyFrame(flat(12)), true);
  assert.equal(isEmptyFrame(flat(0)), true);
  assert.equal(isEmptyFrame(new Uint8Array(0)), true);
});

test('noise inside the threshold stays empty, even over every pixel', () => {
  const noisy = flat(40);
  for (let index = 0; index < noisy.length; index += 1) {
    noisy[index] = 40 + (index % 13) - 6;
  }
  assert.equal(isEmptyFrame(noisy), true);
});

test('a few stray pixels under half a percent stay empty', () => {
  const pixels = flat(30);
  const stray = Math.floor(pixelCount * 0.004);
  for (let index = 0; index < stray; index += 1) {
    pixels[index * 7] = 200;
  }
  assert.equal(isEmptyFrame(pixels), true);
});

test('a small block of text-like pixels is content', () => {
  const pixels = flat(30);
  // A 40 x 6 block of bright pixels on a 192 x 108 frame is about 1.2% of it.
  for (let row = 50; row < 56; row += 1) {
    for (let column = 20; column < 60; column += 1) {
      pixels[row * emptyFrameCheckSize.width + column] = 240;
    }
  }
  assert.equal(isEmptyFrame(pixels), false);
});

test('a bright-on-dark and a dark-on-bright frame are both content', () => {
  const dark = flat(10);
  const bright = flat(245);
  for (let index = 0; index < 400; index += 1) {
    dark[index] = 230;
    bright[index] = 20;
  }
  assert.equal(isEmptyFrame(dark), false);
  assert.equal(isEmptyFrame(bright), false);
});

test('the empty-frame threshold is a 12 level difference from the median', () => {
  const edge = flat(100);
  const over = flat(100);
  for (let index = 0; index < 400; index += 1) {
    edge[index] = 112;
    over[index] = 113;
  }
  assert.equal(isEmptyFrame(edge), true);
  assert.equal(isEmptyFrame(over), false);
});

const canvas = { width: 1280, height: 720, fps: 30 };

function slotManifest(
  captions: { id: string; scene: string; startMs: number; endMs: number }[],
) {
  return {
    canvas,
    captions: captions.map((caption) => ({ ...caption, text: caption.id })),
  };
}

test('caption slots: a gap of more than one frame and under a second fails with the ids and gap', () => {
  const failures = findEmptyCaptionSlots(
    slotManifest([
      { id: 'one', scene: 'a', startMs: 0, endMs: 1_000 },
      { id: 'two', scene: 'a', startMs: 1_400, endMs: 2_000 },
    ]),
  );
  assert.deepEqual(failures, [
    'caption one leaves an empty caption slot of 400 ms before two',
  ]);
});

test('caption slots: touching cues, a one-frame gap, 1,000 ms and other scenes pass', () => {
  assert.deepEqual(
    findEmptyCaptionSlots(
      slotManifest([
        { id: 'one', scene: 'a', startMs: 0, endMs: 1_000 },
        { id: 'two', scene: 'a', startMs: 1_000, endMs: 1_500 },
        { id: 'three', scene: 'a', startMs: 1_533, endMs: 2_000 },
        { id: 'four', scene: 'a', startMs: 3_000, endMs: 3_500 },
        { id: 'five', scene: 'b', startMs: 3_600, endMs: 4_000 },
      ]),
    ),
    [],
  );
});

test('caption slots: a gap just over one frame fails', () => {
  assert.equal(
    findEmptyCaptionSlots(
      slotManifest([
        { id: 'one', scene: 'a', startMs: 0, endMs: 1_000 },
        { id: 'two', scene: 'a', startMs: 1_034, endMs: 1_500 },
      ]),
    ).length,
    1,
  );
});

test('check failures and report rows carry the exact messages', () => {
  const passing = {
    firstFrameEmpty: false,
    lastFrameEmpty: false,
    captionSlotFailures: [],
  };
  assert.deepEqual(getFrameCheckFailures(passing), []);
  assert.deepEqual(getFrameCheckRows(passing), [
    ['First frame', 'content'],
    ['Last frame', 'content'],
    ['Caption swaps', 'hard (no empty slot)'],
  ]);

  const failing = {
    firstFrameEmpty: true,
    lastFrameEmpty: true,
    captionSlotFailures: [
      'caption a leaves an empty caption slot of 400 ms before b',
    ],
  };
  assert.deepEqual(getFrameCheckFailures(failing), [
    'frame 0 is a flat background: open on content',
    'the last frame is a flat background: hold content on the last frame',
    'caption a leaves an empty caption slot of 400 ms before b',
  ]);
  assert.equal(
    firstFrameEmptyMessage,
    'frame 0 is a flat background: open on content',
  );
  assert.equal(
    lastFrameEmptyMessage,
    'the last frame is a flat background: hold content on the last frame',
  );
  const rows = getFrameCheckRows(failing);
  assert.match(rows[0][1], /EMPTY/);
  assert.match(rows[2][1], /empty caption slot of 400 ms/);
});
