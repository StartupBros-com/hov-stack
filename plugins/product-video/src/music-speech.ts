import { spawnSync } from 'node:child_process';

import { probeLocalMedia } from './narrated-media';

/** Silence below this level for at least `speechSilenceMinS` seconds is a pause, not speech. */
export const speechSilenceNoiseDb = -45;
export const speechSilenceMinS = 0.35;

export type SpeechDetectionOptions = {
  fps: number;
  /** Composition frame where the track starts; ranges come back offset by it. */
  atFrame: number;
  /** Length of the composition; ranges are clamped to it. */
  totalFrames: number;
};

export function buildSilenceDetectArgs(wavPath: string) {
  return [
    '-hide_banner',
    '-nostats',
    '-i',
    wavPath,
    '-af',
    `silencedetect=noise=${speechSilenceNoiseDb}dB:d=${speechSilenceMinS}`,
    '-f',
    'null',
    '-',
  ];
}

/** `[start, end]` pairs in seconds from silencedetect's stderr; an unclosed silence runs to `durationS`. */
export function parseSilences(
  stderr: string,
  durationS: number,
): Array<[number, number]> {
  const silences: Array<[number, number]> = [];
  let open: number | undefined;
  for (const line of stderr.split('\n')) {
    const start = /silence_start: (-?[0-9.]+)/.exec(line);
    if (start) {
      open = Math.max(0, Number(start[1]));
      continue;
    }
    const end = /silence_end: (-?[0-9.]+)/.exec(line);
    if (end && open !== undefined) {
      silences.push([open, Number(end[1])]);
      open = undefined;
    }
  }
  if (open !== undefined) {
    silences.push([open, durationS]);
  }
  return silences;
}

/** The complement of the silences inside `[0, durationS]`, in seconds. */
export function speechRangesFromSilences(
  silences: ReadonlyArray<readonly [number, number]>,
  durationS: number,
): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  let cursor = 0;
  for (const [start, end] of [...silences].sort((a, b) => a[0] - b[0])) {
    if (start > cursor) {
      ranges.push([cursor, start]);
    }
    cursor = Math.max(cursor, end);
  }
  if (cursor < durationS) {
    ranges.push([cursor, durationS]);
  }
  return ranges;
}

/**
 * Where a normalised narration WAV is speaking, as absolute composition frames
 * `[fromInclusive, toExclusive]`. The mix ducks the music bed under these.
 */
export function detectSpeechFrames(
  wavPath: string,
  { fps, atFrame, totalFrames }: SpeechDetectionOptions,
): Array<[number, number]> {
  const durationS = probeLocalMedia(wavPath).durationMs / 1_000;
  const result = spawnSync('ffmpeg', buildSilenceDetectArgs(wavPath), {
    encoding: 'utf8',
    maxBuffer: 50 * 1024 * 1024,
    timeout: 5 * 60 * 1_000,
  });
  if (result.error || result.status !== 0) {
    throw new Error(
      `ffmpeg silencedetect failed: ${result.error?.message ?? result.stderr.trim().slice(-400)}`,
    );
  }
  const frames: Array<[number, number]> = [];
  for (const [start, end] of speechRangesFromSilences(
    parseSilences(result.stderr, durationS),
    durationS,
  )) {
    const from = atFrame + Math.floor(start * fps);
    const to = Math.min(totalFrames, atFrame + Math.ceil(end * fps));
    if (to > from) {
      frames.push([from, to]);
    }
  }
  return frames;
}
