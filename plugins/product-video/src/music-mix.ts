// Pure gain curve for the background music bed.
//
// Frame origin: Remotion evaluates an <Audio volume={fn}> callback with
// `useFrameForVolumeProp`, which returns `useCurrentFrame() + cumulatedNegativeFrom`.
// `useCurrentFrame` is relative to the enclosing <Sequence>, and the negative
// offset is 0 for a Sequence with `from >= 0`. So the callback receives frames
// counted from the START OF THE MUSIC SEQUENCE (0 at the track's `atFrame`),
// not from the composition start. See
// node_modules/remotion/dist/esm/index.mjs, `useFrameForVolumeProp`
// (around line 10235) and `useCurrentFrameWithOptionalSubscription`
// (around line 2062). `buildMusicGain` therefore takes a sequence-relative
// frame and adds `atFrame` to compare it with the absolute `speechFrames`.

export const musicFadeInMs = 500;
export const musicFadeOutMs = 1500;
export const musicDuckAttackMs = 250;
export const musicDuckReleaseMs = 600;
export const musicDuckMergeGapMs = 1500;
export const defaultMusicDuckDb = 15;
export const musicLoudnessTargetLufs = -16;
export const musicTruePeakCeilingDb = -2;

const msToFrames = (ms: number, fps: number): number => (ms * fps) / 1000;

/** The fades take at most this share of the bed, so a short bed keeps its level. */
export const musicFadeMaxShare = 0.25;

/**
 * Fade lengths in frames for a bed of `durationFrames`: the full 500 ms in and
 * 1500 ms out, shrunk together on a bed shorter than 8 s.
 */
export function musicFadeFrames(durationFrames: number, fps: number) {
  const fadeIn = msToFrames(musicFadeInMs, fps);
  const fadeOut = msToFrames(musicFadeOutMs, fps);
  const scale = Math.min(
    1,
    (durationFrames * musicFadeMaxShare) / (fadeIn + fadeOut),
  );
  return { fadeIn: fadeIn * scale, fadeOut: fadeOut * scale };
}

/**
 * The bed's fades as an ffmpeg `volume` filter, so prepare can level the bed
 * as the render will play it. It is `buildMusicGain` with nothing to duck
 * under and a volume of 1, for a track of `durationMs` at `fps`.
 */
export function musicFadeVolumeFilter(durationMs: number, fps: number) {
  const durationFrames = Math.max(1, Math.round((durationMs * fps) / 1_000));
  const { fadeIn, fadeOut } = musicFadeFrames(durationFrames, fps);
  const lastSeconds = (durationFrames - 1) / fps;
  return `volume='min(1,max(0,t/${fadeIn / fps}))*min(1,max(0,(${lastSeconds}-t)/${fadeOut / fps}))':eval=frame`;
}

/**
 * Merge speech ranges (absolute frames, `[fromInclusive, toExclusive]`) whose
 * gap is shorter than `musicDuckMergeGapMs`, so the bed stays down through a
 * paragraph. Input order does not matter; empty ranges are dropped.
 */
export function mergeSpeechFrames(
  ranges: ReadonlyArray<readonly [number, number]>,
  fps: number,
): Array<[number, number]> {
  const maxGap = msToFrames(musicDuckMergeGapMs, fps);
  const sorted = ranges
    .filter(([from, to]) => to > from)
    .map(([from, to]): [number, number] => [from, to])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const merged: Array<[number, number]> = [];
  for (const range of sorted) {
    const last = merged[merged.length - 1];
    if (last && range[0] - last[1] < maxGap) {
      last[1] = Math.max(last[1], range[1]);
    } else {
      merged.push(range);
    }
  }
  return merged;
}

export type MusicGainOptions = {
  fps: number;
  /** Composition frame where the music Sequence starts. */
  atFrame: number;
  /** Length of the music Sequence in frames. */
  durationFrames: number;
  /** Track volume, the ceiling of the returned gain. */
  volume: number;
  duckDb: number;
  /** Absolute composition frames `[fromInclusive, toExclusive]`. */
  speechFrames: ReadonlyArray<readonly [number, number]>;
};

/**
 * Returns the gain for a frame counted from the start of the music Sequence
 * (what Remotion passes to an <Audio volume> callback). The gain is
 * `volume x fade-in x fade-out x duck` and never exceeds `volume`.
 */
export function buildMusicGain(
  options: MusicGainOptions,
): (frame: number) => number {
  const { fps, atFrame, durationFrames, volume, duckDb, speechFrames } =
    options;
  const { fadeIn, fadeOut } = musicFadeFrames(durationFrames, fps);
  const attack = msToFrames(musicDuckAttackMs, fps);
  const release = msToFrames(musicDuckReleaseMs, fps);
  const floor = 10 ** (-Math.max(0, duckDb) / 20);
  const ranges = mergeSpeechFrames(speechFrames, fps);
  const lastFrame = durationFrames - 1;

  return (frame: number): number => {
    const inFactor = Math.min(1, Math.max(0, frame / fadeIn));
    const outFactor = Math.min(1, Math.max(0, (lastFrame - frame) / fadeOut));
    const absolute = atFrame + frame;
    let duck = 1;
    for (const [from, to] of ranges) {
      let factor = 1;
      if (absolute >= from && absolute < to) {
        factor = floor;
      } else if (absolute < from && absolute >= from - attack) {
        factor = 1 - ((1 - floor) * (absolute - (from - attack))) / attack;
      } else if (absolute >= to && absolute < to + release) {
        factor = floor + ((1 - floor) * (absolute - to)) / release;
      }
      duck = Math.min(duck, factor);
    }
    return Math.min(volume, volume * inFactor * outFactor * duck);
  };
}
