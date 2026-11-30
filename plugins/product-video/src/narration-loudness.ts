import { runFfmpegCaptureStderr, parseLoudnormJson } from './narration-audio';

export const narrationLoudnessTargetLufs = -16;
export const narrationLoudnessToleranceLu = 1.5;
export const narrationTruePeakCeilingDb = -1.0;

export type RenderLoudness = { integratedLufs: number; truePeakDb: number };

export type NarrationLoudnessResult =
  { checked: false } | ({ checked: true } & RenderLoudness);

/** Whole-mix loudness of the first audio stream of a render, effects included. */
export function measureRenderLoudness(mp4: string): RenderLoudness {
  const stderr = runFfmpegCaptureStderr([
    '-hide_banner',
    '-nostats',
    '-i',
    mp4,
    '-map',
    '0:a:0',
    '-af',
    'loudnorm=print_format=json',
    '-f',
    'null',
    '-',
  ]);
  const parsed = parseLoudnormJson(stderr);
  return { integratedLufs: parsed.inputI, truePeakDb: parsed.inputTp };
}

function format(value: number) {
  return Number.isFinite(value) ? value.toFixed(1) : '-inf';
}

const boundsText = `bounds ${narrationLoudnessTargetLufs} ±${narrationLoudnessToleranceLu} LUFS, ≤ ${narrationTruePeakCeilingDb.toFixed(1)} dBTP`;

/**
 * Applies only when a track has `role: 'narration'`. Proves the narration is
 * in the render and at a normal level; says nothing about the words.
 * `measured` may be a function so that no ffmpeg runs when it is not needed.
 */
export function checkNarrationLoudness(
  manifest: { audio: readonly { role?: string | undefined }[] },
  measured: RenderLoudness | (() => RenderLoudness),
): NarrationLoudnessResult {
  if (!manifest.audio.some((track) => track.role === 'narration')) {
    return { checked: false };
  }
  const { integratedLufs, truePeakDb } =
    typeof measured === 'function' ? measured() : measured;
  const low = narrationLoudnessTargetLufs - narrationLoudnessToleranceLu;
  const high = narrationLoudnessTargetLufs + narrationLoudnessToleranceLu;
  const observed = `${format(integratedLufs)} LUFS integrated, ${format(truePeakDb)} dBTP true peak`;
  if (!(integratedLufs >= low)) {
    throw new Error(
      `Narration loudness is too quiet: ${observed} (${boundsText}); the narration may be missing or muted in the render`,
    );
  }
  if (!(integratedLufs <= high)) {
    throw new Error(
      `Narration loudness is too loud: ${observed} (${boundsText})`,
    );
  }
  if (!(truePeakDb <= narrationTruePeakCeilingDb)) {
    throw new Error(
      `Narration true peak is too high: ${observed} (${boundsText})`,
    );
  }
  return { checked: true, integratedLufs, truePeakDb };
}

/** The VERIFY.md row for the loudness check. */
export function narrationLoudnessRow(result: NarrationLoudnessResult) {
  if (!result.checked) {
    return '| Narration loudness | not checked: no narration track |';
  }
  return `| Narration loudness | ${format(result.integratedLufs)} LUFS integrated, ${format(result.truePeakDb)} dBTP true peak (${boundsText}) |`;
}
