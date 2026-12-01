import { spawnSync } from 'node:child_process';
import { rm } from 'node:fs/promises';
import path from 'node:path';

import { framesToMs } from './recorded-contracts';
import { probeLocalMedia } from './narrated-media';
import {
  buildNarrationMixArgs,
  narrationSampleRate,
  runCommand,
} from './narrated-voice';

/**
 * The ffmpeg steps of the continuous read. Argument builders and the loudnorm
 * parser are pure; the runners at the bottom spawn ffmpeg and ffprobe.
 */

export const targetIntegratedLufs = -16;
export const targetTruePeakDb = -1.5;
export const targetLoudnessRange = 11;
export const maxNormalizeDriftMs = 5;
export const clipFadeS = 0.015;

/**
 * A read whose peaks sit far above its loudness forces loudnorm into dynamic
 * mode, which lands short of the target: 0.5 to 1.3 LU on six real reads.
 * Each further pass starts again from the decoded read, aimed past the target
 * by the last miss, so the compression never stacks.
 */
export const loudnessToleranceLu = 0.3;
export const maxLoudnormPasses = 3;
const loudnormHighestIntegrated = -5;

/** The next pass's loudnorm target, or `undefined` when the last pass is close enough. */
export function nextLoudnormAim(
  aim: number,
  achieved: number,
  target = targetIntegratedLufs,
) {
  if (
    !Number.isFinite(achieved) ||
    Math.abs(achieved - target) <= loudnessToleranceLu
  ) {
    return undefined;
  }
  return Math.min(
    loudnormHighestIntegrated,
    Number((aim + target - achieved).toFixed(2)),
  );
}

export type Loudness = {
  inputI: number;
  inputTp: number;
  inputLra: number;
  outputI: number;
  outputTp: number;
  gainDb: number;
};

export function loudnormArgs({
  input,
  output,
  channels,
  integrated = targetIntegratedLufs,
  truePeak = targetTruePeakDb,
  lra = targetLoudnessRange,
}: {
  input: string;
  output: string;
  channels: number;
  integrated?: number;
  truePeak?: number;
  lra?: number;
}) {
  return [
    '-hide_banner',
    '-nostats',
    '-i',
    input,
    '-af',
    `loudnorm=I=${integrated}:TP=${truePeak}:LRA=${lra}:print_format=json`,
    '-ar',
    String(narrationSampleRate),
    '-ac',
    String(channels),
    '-c:a',
    'pcm_s16le',
    '-y',
    output,
  ];
}

/** Decode to plain 48 kHz PCM so durations can be compared sample for sample. */
export function decodeToWavArgs({
  input,
  output,
  channels,
  maxDurationMs,
}: {
  input: string;
  output: string;
  channels: number;
  /** Cut the decode after this many milliseconds (music is trimmed to the video). */
  maxDurationMs?: number;
}) {
  return [
    '-v',
    'error',
    '-i',
    input,
    ...(maxDurationMs === undefined
      ? []
      : ['-t', (maxDurationMs / 1_000).toFixed(3)]),
    '-ar',
    String(narrationSampleRate),
    '-ac',
    String(channels),
    '-c:a',
    'pcm_s16le',
    '-y',
    output,
  ];
}

function loudnormNumber(value: unknown, field: string) {
  if (typeof value !== 'string' && typeof value !== 'number') {
    throw new Error(`loudnorm output has no ${field}`);
  }
  const text = String(value).trim().toLowerCase();
  if (text === '-inf') {
    return -Infinity;
  }
  if (text === 'inf') {
    return Infinity;
  }
  const parsed = Number(text);
  if (!Number.isFinite(parsed)) {
    throw new Error(`loudnorm output ${field} is not a number: ${text}`);
  }
  return parsed;
}

/** The last `{...}` block of ffmpeg's stderr, which is where loudnorm prints its summary. */
export function parseLoudnormJson(stderr: string): Loudness {
  const open = stderr.lastIndexOf('{');
  const close = open < 0 ? -1 : stderr.indexOf('}', open);
  if (open < 0 || close < 0) {
    throw new Error('ffmpeg printed no loudnorm summary');
  }
  let block: Record<string, unknown>;
  try {
    block = JSON.parse(stderr.slice(open, close + 1)) as Record<
      string,
      unknown
    >;
  } catch (error) {
    throw new Error('ffmpeg printed an unreadable loudnorm summary', {
      cause: error,
    });
  }
  const inputI = loudnormNumber(block.input_i, 'input_i');
  const outputI = loudnormNumber(block.output_i, 'output_i');
  return {
    inputI,
    inputTp: loudnormNumber(block.input_tp, 'input_tp'),
    inputLra: loudnormNumber(block.input_lra, 'input_lra'),
    outputI,
    outputTp: loudnormNumber(block.output_tp, 'output_tp'),
    gainDb: outputI - inputI,
  };
}

export function clipArgs({
  input,
  output,
  startS,
  endS,
  fadeS = clipFadeS,
}: {
  input: string;
  output: string;
  startS: number;
  endS: number;
  fadeS?: number;
}) {
  const lengthS = endS - startS;
  if (!(lengthS > 2 * fadeS)) {
    throw new Error(
      `A clip of ${lengthS.toFixed(3)} s is too short for ${fadeS} s fades`,
    );
  }
  const filter = [
    `atrim=start=${startS.toFixed(6)}:end=${endS.toFixed(6)}`,
    'asetpts=N/SR/TB',
    `afade=t=in:st=0:d=${fadeS}`,
    `afade=t=out:st=${(lengthS - fadeS).toFixed(6)}:d=${fadeS}`,
  ].join(',');
  return [
    '-v',
    'error',
    '-i',
    input,
    '-af',
    filter,
    '-ar',
    String(narrationSampleRate),
    '-ac',
    '2',
    '-c:a',
    'pcm_s16le',
    '-y',
    output,
  ];
}

/** The track runs exactly as long as the video, derived from frames so rounding never refuses it. */
export function narrationTrackDurationMs(totalFrames: number, fps: number) {
  return framesToMs(totalFrames, fps);
}

export type PlacedClip = { id: string; startMs: number; path: string };

export function buildTrackMixArgs({
  clips,
  totalFrames,
  fps,
  outputPath,
}: {
  clips: readonly PlacedClip[];
  totalFrames: number;
  fps: number;
  outputPath: string;
}) {
  return buildNarrationMixArgs({
    cues: clips.map((clip) => ({
      id: clip.id,
      startMs: clip.startMs,
      endMs: clip.startMs,
      text: '',
    })),
    durationMs: narrationTrackDurationMs(totalFrames, fps),
    segmentPaths: clips.map((clip) => clip.path),
    outputPath,
  });
}

export function runFfmpegCaptureStderr(args: readonly string[]) {
  const result = spawnSync('ffmpeg', [...args], {
    encoding: 'utf8',
    maxBuffer: 50 * 1024 * 1024,
    timeout: 10 * 60 * 1_000,
  });
  if (result.error || result.status !== 0) {
    throw new Error(
      `ffmpeg failed: ${result.error?.message ?? result.stderr.trim().slice(-400)}`,
    );
  }
  return result.stderr;
}

/** Integrated loudness of a file as played through an audio `filter`. */
export function measureIntegratedLufs(input: string, filter: string) {
  return parseLoudnormJson(
    runFfmpegCaptureStderr([
      '-hide_banner',
      '-nostats',
      '-i',
      input,
      '-af',
      `${filter},loudnorm=print_format=json`,
      '-f',
      'null',
      '-',
    ]),
  ).inputI;
}

/**
 * Normalize a whole read once. The input is decoded to plain WAV first and the
 * two WAVs are compared, never the mp3: an mp3 reports 40-50 ms of encoder
 * padding that the decoded audio does not have.
 */
export async function normalizeReadLoudness(
  input: string,
  output: string,
  channels: number,
  options: {
    integrated?: number;
    truePeak?: number;
    maxDurationMs?: number;
    /**
     * Level the read as it will be played through this filter (the music
     * bed's fades), built from the decoded duration. Each pass is then judged
     * on that measurement instead of loudnorm's own output figure.
     */
    measureThrough?: (durationMs: number) => string;
  } = {},
) {
  const integrated = options.integrated ?? targetIntegratedLufs;
  const decoded = path.join(
    path.dirname(output),
    `.${path.basename(output)}.decoded.wav`,
  );
  try {
    await runCommand(
      'ffmpeg',
      decodeToWavArgs({
        input,
        output: decoded,
        channels,
        maxDurationMs: options.maxDurationMs,
      }),
    );
    const decodedMs = probeLocalMedia(decoded).durationMs;
    let aim = integrated;
    let loudness: Loudness;
    let measuredLufs: number;
    for (let pass = 1; ; pass += 1) {
      loudness = parseLoudnormJson(
        runFfmpegCaptureStderr(
          loudnormArgs({
            input: decoded,
            output,
            channels,
            integrated: aim,
            truePeak: options.truePeak,
          }),
        ),
      );
      measuredLufs = options.measureThrough
        ? measureIntegratedLufs(output, options.measureThrough(decodedMs))
        : loudness.outputI;
      const next = nextLoudnormAim(aim, measuredLufs, integrated);
      if (next === undefined || pass === maxLoudnormPasses) {
        break;
      }
      aim = next;
    }
    const normalizedMs = probeLocalMedia(output).durationMs;
    if (Math.abs(decodedMs - normalizedMs) > maxNormalizeDriftMs) {
      throw new Error(
        `Loudness normalization changed the read from ${decodedMs} ms to ${normalizedMs} ms (more than ${maxNormalizeDriftMs} ms); refusing to cut a drifted read`,
      );
    }
    return { loudness, measuredLufs, durationMs: normalizedMs };
  } finally {
    await rm(decoded, { force: true });
  }
}

export async function cutClip(args: Parameters<typeof clipArgs>[0]) {
  await runCommand('ffmpeg', clipArgs(args));
}

export async function assembleNarrationTrack(
  args: Parameters<typeof buildTrackMixArgs>[0],
) {
  await runCommand('ffmpeg', buildTrackMixArgs(args));
}
