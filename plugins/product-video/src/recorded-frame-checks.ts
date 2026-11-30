import { spawnSync } from 'node:child_process';

import type { RecordedResolvedManifest } from './recorded-contracts';
import { maxClosedCaptionGapMs } from './recorded-timeline';

/** Size the first and last frames are decoded at for the emptiness check. */
export const emptyFrameCheckSize = { width: 192, height: 108 } as const;

/** A pixel counts as content when it differs from the median by more than this many levels. */
export const emptyFrameLevel = 12;

/** A frame is empty when fewer than this fraction of its pixels are content. */
export const emptyFrameFraction = 0.005;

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
  lastFrameEmpty: boolean;
  captionSlotFailures: string[];
};

export function getFrameCheckFailures(checks: FrameChecks) {
  return [
    ...(checks.firstFrameEmpty ? [firstFrameEmptyMessage] : []),
    ...(checks.lastFrameEmpty ? [lastFrameEmptyMessage] : []),
    ...checks.captionSlotFailures,
  ];
}

/** The three verification rows: `[check, observed]`. */
export function getFrameCheckRows(checks: FrameChecks) {
  return [
    [
      'First frame',
      checks.firstFrameEmpty ? 'EMPTY (flat background)' : 'content',
    ],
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
