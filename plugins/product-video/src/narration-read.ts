import type { Alignment } from './elevenlabs';
import {
  framesToMs,
  getPlanSourceWindowMs,
  msToFrames,
} from './recorded-contracts';

/**
 * Pure timing math for one continuous read cut into scenes. Characters are
 * counted as code points, the unit the provider's alignment arrays use.
 */

export type CharRange = { start: number; end: number };
export type SpeechSpan = { startS: number; endS: number };

export const partSeparator = '\n\n';

export function joinParts(parts: readonly string[]) {
  return parts.join(partSeparator);
}

/** Code-point index of a UTF-16 offset in `text`. */
function codePointIndex(text: string, utf16Offset: number) {
  return Array.from(text.slice(0, utf16Offset)).length;
}

/**
 * Each part's `[start, end)` range in the read text. A part is searched for
 * from the end of the previous one, so a repeated phrase never matches an
 * earlier part.
 */
export function locateParts(
  text: string,
  parts: readonly string[],
): CharRange[] {
  const ranges: CharRange[] = [];
  let cursor = 0;
  parts.forEach((part, index) => {
    const found = text.indexOf(part, cursor);
    if (found < 0) {
      throw new Error(`Narration part ${index + 1} is not in the read text`);
    }
    const start = codePointIndex(text, found);
    ranges.push({ start, end: start + Array.from(part).length });
    cursor = found + part.length;
  });
  return ranges;
}

export function speechSpans(
  alignment: Pick<
    Alignment,
    'character_start_times_seconds' | 'character_end_times_seconds'
  >,
  ranges: readonly CharRange[],
): SpeechSpan[] {
  return ranges.map((range, index) => {
    const startS = alignment.character_start_times_seconds[range.start];
    const endS = alignment.character_end_times_seconds[range.end - 1];
    if (
      startS === undefined ||
      endS === undefined ||
      range.end <= range.start
    ) {
      throw new Error(`Narration part ${index + 1} has no aligned characters`);
    }
    return { startS, endS };
  });
}

/** `[0, midpoint of each gap between speech, totalS]`; one more entry than spans. */
export function cutPoints(spans: readonly SpeechSpan[], totalS: number) {
  const cuts = [0];
  for (let index = 1; index < spans.length; index += 1) {
    cuts.push((spans[index - 1]!.endS + spans[index]!.startS) / 2);
  }
  cuts.push(totalS);
  return cuts;
}

export type SceneTiming = {
  frames: number;
  ms: number;
  speechStartRelMs: number;
  speechEndRelMs: number;
};

/**
 * Frames a narrated scene needs: its planned length, the speech plus the
 * pause, or the whole cut of the read, whichever is longest. Scenes only grow.
 *
 * The planned length counts as the frames the plan already resolves to
 * (`msToFrames`), not as a ceiling: a scene authored as `framesToMs(50)` is
 * 1667 ms, and ceil(1667 * 30 / 1000) would add a frame nobody asked for.
 */
export function planSceneTiming({
  fps,
  floorMs,
  cutStartS,
  cutEndS,
  speechStartS,
  speechEndS,
  padMs,
}: {
  fps: number;
  floorMs: number;
  cutStartS: number;
  cutEndS: number;
  speechStartS: number;
  speechEndS: number;
  padMs: number;
}): SceneTiming {
  const epsilon = 1e-9;
  const floorFrames = Math.max(1, msToFrames(floorMs, fps));
  const speechFrames =
    Math.ceil((speechEndS - cutStartS) * fps - epsilon) +
    msToFrames(padMs, fps);
  const cutFrames = Math.ceil((cutEndS - cutStartS) * fps - epsilon);
  const frames = Math.max(floorFrames, speechFrames, cutFrames);
  return {
    frames,
    ms: framesToMs(frames, fps),
    speechStartRelMs: Math.round((speechStartS - cutStartS) * 1_000),
    speechEndRelMs: Math.round((speechEndS - cutStartS) * 1_000),
  };
}

export type TimedCaption = { text: string; startMs: number; endMs: number };

/**
 * Scene-relative caption times from the read's character times. Each line is
 * a verbatim piece of the part's text, found in order, so the words on screen
 * are the words spoken.
 */
export function captionTiming({
  fps,
  partText,
  partStart,
  lines,
  alignment,
  cutStartS,
  sceneMs,
  speechEndRelMs,
  minCaptionMs = 1_200,
}: {
  fps: number;
  partText: string;
  partStart: number;
  lines: readonly string[];
  alignment: Pick<Alignment, 'character_start_times_seconds'>;
  cutStartS: number;
  sceneMs: number;
  speechEndRelMs: number;
  minCaptionMs?: number;
}): TimedCaption[] {
  const starts: number[] = [];
  let searchFrom = 0;
  for (const [index, line] of lines.entries()) {
    const found = partText.indexOf(line, searchFrom);
    if (found < 0) {
      throw new Error(
        `Caption "${line}" is not in the narration text of its scene, or it comes before the previous caption line. Captions must be verbatim lines of the read, in order.`,
      );
    }
    searchFrom = found + line.length;
    if (index === 0) {
      starts.push(0);
      continue;
    }
    const charStartS =
      alignment.character_start_times_seconds[
        partStart + codePointIndex(partText, found)
      ];
    if (charStartS === undefined) {
      throw new Error(`Caption "${line}" has no aligned characters`);
    }
    starts.push(
      Math.max(
        0,
        Math.round((charStartS - cutStartS) * 1_000) - framesToMs(2, fps),
      ),
    );
  }
  const lastEnd = Math.min(sceneMs, speechEndRelMs + framesToMs(6, fps));
  return lines.map((text, index) => {
    const startMs = starts[index]!;
    const endMs = index + 1 < lines.length ? starts[index + 1]! : lastEnd;
    if (endMs - startMs < minCaptionMs) {
      throw new Error(
        `Caption "${text}" would show for ${endMs - startMs} ms, under the ${minCaptionMs} ms minimum. Merge it with a neighbouring line, shorten the surrounding speech, or lower --min-caption-ms.`,
      );
    }
    return { text, startMs, endMs };
  });
}

/**
 * Where a time on the old timeline lands on the new one: the same offset
 * inside the scene that contains it. A time on a boundary belongs to the later
 * scene; the old total maps to the new total.
 */
export function remapTimelineMs(
  oldDurations: readonly number[],
  newDurations: readonly number[],
  atMs: number,
) {
  if (oldDurations.length !== newDurations.length) {
    throw new Error('Old and new timelines need the same number of scenes');
  }
  let oldStart = 0;
  let newStart = 0;
  for (const [index, oldDuration] of oldDurations.entries()) {
    if (atMs < oldStart + oldDuration) {
      return newStart + (atMs - oldStart);
    }
    oldStart += oldDuration;
    newStart += newDurations[index]!;
  }
  if (atMs === oldStart) {
    return newStart;
  }
  throw new Error(
    `Time ${atMs} ms is past the end of the ${oldStart} ms timeline`,
  );
}

type ClipReference = { source: string; startMs: number; playbackRate: number };

export type SourceShortfall = {
  stream: 'primary' | 'secondary';
  source: string;
  startMs: number;
  playbackRate: number;
  /** Where the window ends on the source clock. */
  endMs: number;
  sourceMs: number;
  shortMs: number;
};

/** Every reference whose window `[startMs, startMs + durationMs * rate)` runs past its source. */
export function sourceWindowShortfalls({
  durationMs,
  primary,
  secondary,
  sourceDurationsMs,
}: {
  durationMs: number;
  primary: ClipReference;
  secondary?: ClipReference | undefined;
  sourceDurationsMs: Readonly<Record<string, number>>;
}): SourceShortfall[] {
  const shortfalls: SourceShortfall[] = [];
  const references = [
    ['primary', primary],
    ...(secondary ? ([['secondary', secondary]] as const) : []),
  ] as const;
  for (const [stream, reference] of references) {
    const sourceMs = sourceDurationsMs[reference.source];
    if (sourceMs === undefined) {
      throw new Error(`No probed duration for source "${reference.source}"`);
    }
    const { endMs } = getPlanSourceWindowMs({ durationMs }, reference);
    if (endMs > sourceMs) {
      shortfalls.push({
        stream,
        source: reference.source,
        startMs: reference.startMs,
        playbackRate: reference.playbackRate,
        endMs,
        sourceMs,
        shortMs: endMs - sourceMs,
      });
    }
  }
  return shortfalls;
}

/** The largest shortfall in ms, 0 when every window fits. */
export function sourceWindowShortfall(
  input: Parameters<typeof sourceWindowShortfalls>[0],
) {
  return Math.max(
    0,
    ...sourceWindowShortfalls(input).map((entry) => entry.shortMs),
  );
}

export type OverlapScene = {
  id: string;
  durationMs: number;
  primary: ClipReference;
  secondary?: ClipReference | undefined;
};

export type NewOverlap = {
  scene: string;
  source: string;
  /** Where the lengthened scene's window now ends on the source clock. */
  endMs: number;
  other: string;
  /** Where the other scene's window starts on the same source. */
  otherStartMs: number;
};

function windowsOf(scene: OverlapScene) {
  return [scene.primary, scene.secondary]
    .filter((reference): reference is ClipReference => reference !== undefined)
    .map((reference) => ({
      source: reference.source,
      ...getPlanSourceWindowMs(scene, reference),
    }));
}

function windowsOverlap(
  a: { startMs: number; endMs: number },
  b: { startMs: number; endMs: number },
) {
  return a.startMs < b.endMs && b.startMs < a.endMs;
}

/**
 * Footage that would play twice because a lengthened clip now reads into
 * another clip's window on the same source. Overlaps the plan already had are
 * not reported.
 */
export function findNewSourceOverlaps({
  before,
  after,
}: {
  before: readonly OverlapScene[];
  after: readonly OverlapScene[];
}): NewOverlap[] {
  const found: NewOverlap[] = [];
  after.forEach((scene, index) => {
    const original = before[index]!;
    if (scene.durationMs <= original.durationMs) {
      return;
    }
    const nowWindows = windowsOf(scene);
    const thenWindows = windowsOf(original);
    nowWindows.forEach((now, windowIndex) => {
      const then = thenWindows[windowIndex]!;
      after.forEach((other, otherIndex) => {
        if (otherIndex === index) {
          return;
        }
        const otherNow = windowsOf(other);
        const otherThen = windowsOf(before[otherIndex]!);
        otherNow.forEach((otherWindow, otherWindowIndex) => {
          if (
            otherWindow.source !== now.source ||
            !windowsOverlap(now, otherWindow)
          ) {
            return;
          }
          if (windowsOverlap(then, otherThen[otherWindowIndex]!)) {
            return;
          }
          // Only this clip's own growth counts: it must have reached forward
          // into a window that started after its old end. An overlap that the
          // other clip's growth made is reported from that clip's side.
          if (otherWindow.startMs < then.endMs) {
            return;
          }
          found.push({
            scene: scene.id,
            source: now.source,
            endMs: now.endMs,
            other: other.id,
            otherStartMs: otherWindow.startMs,
          });
        });
      });
    });
  });
  const seen = new Set<string>();
  return found.filter((entry) => {
    const key = `${entry.scene}|${entry.other}|${entry.source}`;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

export function overlapMessage(entry: NewOverlap) {
  return `scene "${entry.scene}" now reads source "${entry.source}" up to ${entry.endMs} ms, into scene "${entry.other}" which starts at ${entry.otherStartMs} ms: the same footage would play twice. Move "${entry.other}" later, start "${entry.scene}" earlier, or pass --allow-overlap.`;
}

export function shortfallMessage(
  sceneId: string,
  entry: SourceShortfall,
  readDirectory: string,
) {
  return `scene "${sceneId}" now needs ${entry.endMs - entry.startMs} ms of source "${entry.source}" from ${entry.startMs} ms at ${entry.playbackRate}x, but the source ends at ${entry.sourceMs} ms: ${entry.shortMs} ms short. Start the clip earlier, use a longer recording, or shorten the narration. The read is saved in ${readDirectory} and a re-run reuses it.`;
}
