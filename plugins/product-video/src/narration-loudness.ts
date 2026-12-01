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

type LoudnessTracks = { audio: readonly { role?: string | undefined }[] };

/** "Narration" when a narration track exists, "Music" for a music-only mix. */
export function wholeMixLoudnessLabel(manifest: LoudnessTracks) {
  const has = (role: string) => manifest.audio.some((t) => t.role === role);
  return !has('narration') && has('music') ? 'Music' : 'Narration';
}

/**
 * Applies when a track has `role: 'narration'` or `role: 'music'` (a music-only
 * mix is labelled "Music loudness"). Proves the narration is
 * in the render and at a normal level; says nothing about the words.
 * `measured` may be a function so that no ffmpeg runs when it is not needed.
 */
export function checkNarrationLoudness(
  manifest: LoudnessTracks,
  measured: RenderLoudness | (() => RenderLoudness),
): NarrationLoudnessResult {
  if (
    !manifest.audio.some(
      (track) => track.role === 'narration' || track.role === 'music',
    )
  ) {
    return { checked: false };
  }
  const label = wholeMixLoudnessLabel(manifest);
  const { integratedLufs, truePeakDb } =
    typeof measured === 'function' ? measured() : measured;
  const low = narrationLoudnessTargetLufs - narrationLoudnessToleranceLu;
  const high = narrationLoudnessTargetLufs + narrationLoudnessToleranceLu;
  const observed = `${format(integratedLufs)} LUFS integrated, ${format(truePeakDb)} dBTP true peak`;
  if (!(integratedLufs >= low)) {
    throw new Error(
      `${label} loudness is too quiet: ${observed} (${boundsText}); the ${label.toLowerCase()} may be missing or muted in the render`,
    );
  }
  if (!(integratedLufs <= high)) {
    throw new Error(
      `${label} loudness is too loud: ${observed} (${boundsText})`,
    );
  }
  if (!(truePeakDb <= narrationTruePeakCeilingDb)) {
    throw new Error(
      `${label} true peak is too high: ${observed} (${boundsText})`,
    );
  }
  return { checked: true, integratedLufs, truePeakDb };
}

export function narrationLoudnessRow(
  result: NarrationLoudnessResult,
  label: 'Narration' | 'Music' = 'Narration',
) {
  if (!result.checked) {
    return '| Narration loudness | not checked: no narration track |';
  }
  return `| ${label} loudness | ${format(result.integratedLufs)} LUFS integrated, ${format(result.truePeakDb)} dBTP true peak (${boundsText}) |`;
}
