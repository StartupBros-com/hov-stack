import { spawnSync } from 'node:child_process';

import type { RecordedResolvedManifest } from './recorded-contracts';
import { maxClosedCaptionGapMs } from './recorded-timeline';

export const emptyFrameCheckSize = { width: 192, height: 108 } as const;

/** A pixel counts as content when it differs from the median by more than this many levels. */
export const emptyFrameLevel = 12;

/** A frame is empty when fewer than this fraction of its pixels are content. */
export const emptyFrameFraction = 0.005;

/**
 * Frame 0 is a one-frame glitch when its mean gray difference from frame 1
 * is at least this many levels...
 */
export const openingJumpFloor = 1.5;

/**
 * ...and more than this many times the difference from frame 1 to frame 2.
 * Measured at the check size on 33 render files, some copies of one cut (#987):
 * a macOS render whose frame 0 showed a tiled copy of the title card's eyebrow
 * stepped 3.36 then 0.62 (5.4x). Every clean render whose first step reached the
 * floor stepped at most 1.63x, the largest a card entrance of 3.38 then 2.07, so
 * a fixed limit on the first step alone cannot separate those two. The floor
 * keeps near-static openings (0.02 then 0.00) from failing on the ratio.
 */
export const openingJumpRatio = 3;

export const firstFrameEmptyMessage =
  'frame 0 is a flat background: open on content';
export const lastFrameEmptyMessage =
  'the last frame is a flat background: hold content on the last frame';

function medianOf(pixels: Uint8Array) {
  const histogram = new Uint32Array(256);
  for (const value of pixels) {
    histogram[value] = (histogram[value] ?? 0) + 1;
  }
  const half = pixels.length / 2;
  let seen = 0;
  for (let level = 0; level < 256; level += 1) {
    seen += histogram[level] ?? 0;
    if (seen >= half) {
      return level;
    }
  }
  return 0;
}

/**
 * An empty frame is a flat background: fewer than 0.5% of its gray pixels
 * differ from the frame's median by more than 12 levels. A frame with no
 * pixels is empty.
 */
export function isEmptyFrame(grayPixels: Uint8Array) {
  if (grayPixels.length === 0) {
    return true;
  }
  const median = medianOf(grayPixels);
  let content = 0;
  for (const value of grayPixels) {
    if (Math.abs(value - median) > emptyFrameLevel) {
      content += 1;
    }
  }
  return content / grayPixels.length < emptyFrameFraction;
}

/** The opening steps: mean gray difference from frame 0 to 1 and from frame 1 to 2. */
export type OpeningSteps = { firstStep: number; secondStep: number };

function meanAbsoluteDifference(a: Uint8Array, b: Uint8Array) {
  let total = 0;
  for (let index = 0; index < a.length; index += 1) {
    total += Math.abs((a[index] ?? 0) - (b[index] ?? 0));
  }
  return total / a.length;
}

/** Steps between the first three frames, or null when any of them did not decode at full size. */
export function measureOpeningSteps(
  frames: readonly Uint8Array[],
): OpeningSteps | null {
  const [first, second, third] = frames;
  const size = emptyFrameCheckSize.width * emptyFrameCheckSize.height;
  if (
    !first ||
    !second ||
    !third ||
    [first, second, third].some((frame) => frame.length !== size)
  ) {
    return null;
  }
  return {
    firstStep: meanAbsoluteDifference(first, second),
    secondStep: meanAbsoluteDifference(second, third),
  };
}

/** Frame 0 jumps when its step is at least the floor and more than the ratio times the next step. */
export function isOpeningJump(steps: OpeningSteps | null) {
  return (
    steps !== null &&
    steps.firstStep >= openingJumpFloor &&
    steps.firstStep > openingJumpRatio * steps.secondStep
  );
}

function formatSteps(steps: OpeningSteps) {
  return `frame 0 to 1 differs by ${steps.firstStep.toFixed(2)} gray levels on average, frame 1 to 2 by ${steps.secondStep.toFixed(2)}`;
}

export function firstFrameJumpMessage(steps: OpeningSteps) {
  return `frame 0 is a one-frame glitch: ${formatSteps(steps)} (limit ${openingJumpRatio}x): render again`;
}

/** Empty-slot failures: consecutive captions of one scene with a gap over a frame and under a second. */
export function findEmptyCaptionSlots(
  manifest: Pick<RecordedResolvedManifest, 'canvas' | 'captions'>,
) {
  const frameMs = 1_000 / manifest.canvas.fps;
  const failures: string[] = [];
  manifest.captions.forEach((caption, index) => {
    const next = manifest.captions[index + 1];
    if (!next || next.scene !== caption.scene) {
      return;
    }
    const gapMs = next.startMs - caption.endMs;
    if (gapMs > frameMs && gapMs < maxClosedCaptionGapMs) {
      failures.push(
        `caption ${caption.id} leaves an empty caption slot of ${gapMs} ms before ${next.id}`,
      );
    }
  });
  return failures;
}

export type FrameChecks = {
  firstFrameEmpty: boolean;
  openingSteps: OpeningSteps | null;
  lastFrameEmpty: boolean;
  captionSlotFailures: string[];
};

export function getFrameCheckFailures(checks: FrameChecks) {
  return [
    ...(checks.firstFrameEmpty ? [firstFrameEmptyMessage] : []),
    ...(checks.openingSteps && isOpeningJump(checks.openingSteps)
      ? [firstFrameJumpMessage(checks.openingSteps)]
      : []),
    ...(checks.lastFrameEmpty ? [lastFrameEmptyMessage] : []),
    ...checks.captionSlotFailures,
  ];
}

function openingStepRow(steps: OpeningSteps | null) {
  if (steps === null) {
    return 'not checked: the first three frames did not decode';
  }
  return `${isOpeningJump(steps) ? 'JUMP (one-frame glitch): ' : ''}${formatSteps(steps)}`;
}

/** The four verification rows: `[check, observed]`. */
export function getFrameCheckRows(checks: FrameChecks) {
  return [
    [
      'First frame',
      checks.firstFrameEmpty ? 'EMPTY (flat background)' : 'content',
    ],
    ['Opening step', openingStepRow(checks.openingSteps)],
    [
      'Last frame',
      checks.lastFrameEmpty ? 'EMPTY (flat background)' : 'content',
    ],
    [
      'Caption swaps',
      checks.captionSlotFailures.length > 0
        ? checks.captionSlotFailures.join('; ')
        : 'hard (no empty slot)',
    ],
  ] as const;
}

/** Decode one output frame of a render to small gray pixels (runner only; needs ffmpeg). */
export function readRenderFrameGray(
  renderPath: string,
  seekMs: number,
): Uint8Array {
  const { width, height } = emptyFrameCheckSize;
  const result = spawnSync(
    'ffmpeg',
    [
      '-hide_banner',
      '-loglevel',
      'error',
      '-ss',
      String(seekMs / 1_000),
      '-i',
      renderPath,
      '-frames:v',
      '1',
      '-vf',
      `scale=${width}:${height}:flags=area,format=gray`,
      '-f',
      'rawvideo',
      '-pix_fmt',
      'gray',
      '-',
    ],
    { maxBuffer: 16 * 1024 * 1024, timeout: 120_000 },
  );
  if (result.status !== 0) {
    throw new Error(
      `ffmpeg frame decode failed: ${result.stderr.toString().trim()}`,
    );
  }
  return new Uint8Array(result.stdout);
}
