import type { Alignment } from './elevenlabs';
import { partSeparator } from './narration-read';
import { syntheticRecordedTheme } from './recorded-fixture';
import { parseRecordedNarration } from './recorded-narration-contracts';
import { parseRecordedPlan } from './recorded-contracts';

/**
 * Neutral inputs for `recorded:voice-smoke`: a plan, a narration script and a
 * fake saved read made of tone bursts at known times, so the whole voiced
 * path can be checked offline with no provider and no key.
 */

export const smokeVoiceId = 'smoke-voice';
export const smokeModelId = 'eleven_v4';
export const smokePadMs = 500;

/** Where each part's speech sits in the fake read, in seconds. */
export const smokeBursts = [
  { scene: 'intro', startS: 0.4, endS: 2.0 },
  { scene: 'first-look', startS: 3.0, endS: 5.8 },
  { scene: 'second-look', startS: 6.8, endS: 9.8 },
] as const;
export const smokeReadSeconds = 10.3;

export function buildSmokeNarration() {
  return parseRecordedNarration({
    schemaVersion: 1,
    kind: 'recorded-narration',
    parts: [
      { scene: 'intro', text: 'Welcome to the tour.', padMs: 900 },
      {
        scene: 'first-look',
        text: 'Open the first view. Then read the result.',
        captions: ['Open the first view.', 'Then read the result.'],
      },
      {
        scene: 'second-look',
        text: 'Move on to the second view. Then compare the totals.',
        captions: ['Move on to the second view.', 'Then compare the totals.'],
      },
    ],
  });
}

/** Even spread of each part's characters over its burst; separators sit in the gap. */
export function buildFakeAlignment(
  parts: readonly { text: string; startS: number; endS: number }[],
): Alignment {
  const characters: string[] = [];
  const starts: number[] = [];
  const ends: number[] = [];
  const separator = Array.from(partSeparator);
  parts.forEach((part, index) => {
    if (index > 0) {
      const middle = (parts[index - 1]!.endS + part.startS) / 2;
      for (const character of separator) {
        characters.push(character);
        starts.push(middle);
        ends.push(middle);
      }
    }
    const letters = Array.from(part.text);
    const step = (part.endS - part.startS) / letters.length;
    letters.forEach((character, position) => {
      characters.push(character);
      starts.push(part.startS + position * step);
      ends.push(part.startS + (position + 1) * step);
    });
  });
  return {
    characters,
    character_start_times_seconds: starts,
    character_end_times_seconds: ends,
  };
}

/** An ffmpeg `aevalsrc` expression: a tone that sounds only during the bursts. */
export function burstToneExpression(
  bursts: readonly { startS: number; endS: number }[],
) {
  const gates = bursts
    .map((burst) => `between(t\\,${burst.startS}\\,${burst.endS})`)
    .join('+');
  return `0.5*sin(2*PI*220*t)*(${gates})`;
}

/**
 * The smoke plan. The clips sit 4 s apart on the source, so the first can
 * grow by 4 s without reaching the second, and the sound effect sits inside
 * the second clip. `secondStartMs` can be moved to where the first ends to
 * build the overlap control.
 */
export function buildSmokeVoicePlan({
  runId,
  secondStartMs = 6_000,
}: {
  runId: string;
  secondStartMs?: number;
}) {
  return parseRecordedPlan({
    schemaVersion: 1,
    kind: 'recorded-plan',
    runId,
    canvas: { width: 1280, height: 720, fps: 30 },
    theme: syntheticRecordedTheme,
    sources: [{ id: 'source', path: 'source.mp4', label: 'Source' }],
    audio: [
      {
        id: 'tick',
        path: 'tick.wav',
        atMs: 5_000,
        volume: 1,
        role: 'effect',
      },
    ],
    scenes: [
      {
        kind: 'card',
        id: 'intro',
        durationMs: 2_000,
        title: 'Voice smoke',
        lines: ['Generated locally with neutral media'],
      },
      {
        kind: 'clip',
        id: 'first-look',
        layout: 'full',
        durationMs: 2_500,
        primary: { source: 'source', startMs: 2_000, playbackRate: 1 },
      },
      {
        kind: 'clip',
        id: 'second-look',
        layout: 'full',
        durationMs: 2_500,
        primary: { source: 'source', startMs: secondStartMs, playbackRate: 1 },
      },
    ],
  });
}
