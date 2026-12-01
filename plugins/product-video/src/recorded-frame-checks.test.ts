import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  emptyFrameCheckSize,
  findEmptyCaptionSlots,
  firstFrameEmptyMessage,
  firstFrameJumpMessage,
  getFrameCheckFailures,
  getFrameCheckRows,
  isEmptyFrame,
  isOpeningJump,
  lastFrameEmptyMessage,
  measureOpeningSteps,
  openingJumpFloor,
  openingJumpRatio,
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

/** A frame whose first `changed` pixels are raised by `delta` gray levels over a mid-gray base. */
function stepped(changed: number, delta: number) {
  const pixels = flat(100);
  for (let index = 0; index < changed; index += 1) {
    pixels[index] = 100 + delta;
  }
  return pixels;
}

test('opening steps are the mean gray differences between the first three frames', () => {
  const steps = measureOpeningSteps([
    flat(100),
    stepped(pixelCount / 2, 6),
    stepped(pixelCount / 2, 8),
  ]);
  assert.deepEqual(steps, { firstStep: 3, secondStep: 1 });
});

test('opening steps are not measured when a frame is missing or the wrong size', () => {
  assert.equal(measureOpeningSteps([flat(1), flat(2)]), null);
  assert.equal(
    measureOpeningSteps([flat(1), flat(2), new Uint8Array(10)]),
    null,
  );
  assert.equal(isOpeningJump(null), false);
});

test('a frame 0 that jumps far more than the next step is a glitch; the measured renders sit on either side', () => {
  // The corrupted macOS render of #987 and the clean renders it was calibrated on.
  assert.equal(isOpeningJump({ firstStep: 3.36, secondStep: 0.62 }), true);
  assert.equal(isOpeningJump({ firstStep: 3.38, secondStep: 2.07 }), false);
  assert.equal(isOpeningJump({ firstStep: 0.76, secondStep: 0.62 }), false);
  assert.equal(isOpeningJump({ firstStep: 2.67, secondStep: 2.02 }), false);
});

test('the opening jump needs both the floor and the ratio', () => {
  assert.equal(openingJumpFloor, 1.5);
  assert.equal(openingJumpRatio, 3);
  // Tiny changes never fail, however static the next step is.
  assert.equal(isOpeningJump({ firstStep: 1.49, secondStep: 0 }), false);
  assert.equal(isOpeningJump({ firstStep: 1.5, secondStep: 0 }), true);
  // At exactly the ratio the step is still explained by a fast entrance.
  assert.equal(isOpeningJump({ firstStep: 3, secondStep: 1 }), false);
  assert.equal(isOpeningJump({ firstStep: 3.01, secondStep: 1 }), true);
});

test('check failures and report rows carry the exact messages', () => {
  const passing = {
    firstFrameEmpty: false,
    openingSteps: { firstStep: 0.76, secondStep: 0.62 },
    lastFrameEmpty: false,
    captionSlotFailures: [],
  };
  assert.deepEqual(getFrameCheckFailures(passing), []);
  assert.deepEqual(getFrameCheckRows(passing), [
    ['First frame', 'content'],
    [
      'Opening step',
      'frame 0 to 1 differs by 0.76 gray levels on average, frame 1 to 2 by 0.62',
    ],
    ['Last frame', 'content'],
    ['Caption swaps', 'hard (no empty slot)'],
  ]);
  assert.equal(
    getFrameCheckRows({ ...passing, openingSteps: null })[1][1],
    'not checked: the first three frames did not decode',
  );

  const failing = {
    firstFrameEmpty: true,
    openingSteps: { firstStep: 3.36, secondStep: 0.62 },
    lastFrameEmpty: true,
    captionSlotFailures: [
      'caption a leaves an empty caption slot of 400 ms before b',
    ],
  };
  assert.deepEqual(getFrameCheckFailures(failing), [
    'frame 0 is a flat background: open on content',
    'frame 0 is a one-frame glitch: frame 0 to 1 differs by 3.36 gray levels on average, frame 1 to 2 by 0.62 (limit 3x): render again',
    'the last frame is a flat background: hold content on the last frame',
    'caption a leaves an empty caption slot of 400 ms before b',
  ]);
  assert.equal(
    firstFrameJumpMessage(failing.openingSteps),
    'frame 0 is a one-frame glitch: frame 0 to 1 differs by 3.36 gray levels on average, frame 1 to 2 by 0.62 (limit 3x): render again',
  );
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
  assert.match(rows[1][1], /^JUMP \(one-frame glitch\): frame 0 to 1/);
  assert.match(rows[3][1], /empty caption slot of 400 ms/);
});
