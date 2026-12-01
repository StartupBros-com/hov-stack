import assert from 'node:assert/strict';
import { test } from 'node:test';

import { assertAlignmentMatches } from './elevenlabs';
import { assertAudioFitsTimeline } from './recorded-prepare';
import { narrationTrackDurationMs } from './narration-audio';
import { joinParts } from './narration-read';
import { parseRecordedPlan } from './recorded-contracts';
import {
  buildReadRequest,
  buildTimingReport,
  buildVoicedPlan,
  checkVoicedSourceWindows,
  decideRead,
  planVoicing,
  rebasePath,
  sourcesToProbe,
} from './recorded-voice';
import {
  buildFakeAlignment,
  buildSmokeNarration,
  buildSmokeVoicePlan,
  smokeBursts,
  smokeModelId,
  smokePadMs,
  smokeReadSeconds,
  smokeVoiceId,
} from './recorded-voice-fixture';
import { getTotalFrames, resolveSceneFrames } from './recorded-timeline';

function smokeVoicing(secondStartMs?: number) {
  const plan = buildSmokeVoicePlan({ runId: 'unit-run', secondStartMs });
  const narration = buildSmokeNarration();
  const alignment = buildFakeAlignment(
    narration.parts.map((part, index) => ({
      text: part.text,
      startS: smokeBursts[index]!.startS,
      endS: smokeBursts[index]!.endS,
    })),
  );
  const voicings = planVoicing({
    plan,
    narration,
    alignment,
    readSeconds: smokeReadSeconds,
    defaultPadMs: smokePadMs,
    minCaptionMs: 1_200,
  });
  return { plan, narration, alignment, voicings };
}

test('the fake read of the smoke is a valid alignment of the smoke script', () => {
  const { narration, alignment } = smokeVoicing();
  assertAlignmentMatches(
    joinParts(narration.parts.map((part) => part.text)),
    alignment,
  );
});

test('every narrated scene grows to fit its speech and nothing shrinks', () => {
  const { voicings } = smokeVoicing();
  assert.deepEqual(
    voicings.map((v) => [v.id, v.beforeFrames, v.afterFrames]),
    [
      ['intro', 60, 87],
      ['first-look', 75, 114],
      ['second-look', 75, 120],
    ],
  );
  assert.ok(voicings.every((v) => v.afterFrames >= v.beforeFrames));
  const intro = voicings[0]!;
  assert.equal(intro.speechStartMs, 400);
  assert.equal(intro.speechEndMs, 2_000);
  assert.deepEqual(intro.captions, []);
  const firstLook = voicings[1]!;
  assert.equal(firstLook.captions.length, 2);
  assert.equal(firstLook.captions[0]?.startMs, 0);
});

test('scenes without a part keep their length and take no clip', () => {
  const { plan, narration, alignment } = smokeVoicing();
  const onlyIntro = planVoicing({
    plan,
    narration: { ...narration, parts: [narration.parts[0]!] },
    alignment: buildFakeAlignment([
      { text: narration.parts[0]!.text, startS: 0.4, endS: 2 },
    ]),
    readSeconds: 3,
    defaultPadMs: 0,
    minCaptionMs: 1_200,
  });
  assert.equal(alignment.characters.length > 0, true);
  assert.equal(onlyIntro[1]?.afterFrames, onlyIntro[1]?.beforeFrames);
  assert.equal(onlyIntro[1]?.clip, undefined);
  assert.equal(onlyIntro[2]?.clip, undefined);
});

test('the voiced plan carries longer scenes, source-clock captions, shifted effects and the narration track', () => {
  const { plan, voicings } = smokeVoicing();
  const voiced = buildVoicedPlan({
    plan,
    voicings,
    planDirectory: '/work/in',
    outDirectory: '/work/in/voiced',
    narrationPath: '/work/in/voiced/narration.wav',
  });
  const reparsed = parseRecordedPlan(JSON.parse(JSON.stringify(voiced.plan)));
  assert.deepEqual(
    reparsed.scenes.map((scene) => scene.durationMs),
    [2_900, 3_800, 4_000],
  );

  // The effect sat 500 ms into the third scene; that scene now starts 2200 ms later.
  const tick = reparsed.audio.find((track) => track.id === 'tick');
  assert.equal(tick?.atMs, 7_200);
  assert.equal(tick?.role, 'effect');
  assert.deepEqual(voiced.audioShifts, [
    { id: 'tick', beforeMs: 5_000, afterMs: 7_200 },
  ]);
  const narration = reparsed.audio.find((track) => track.id === 'narration');
  assert.deepEqual(narration, {
    id: 'narration',
    path: 'narration.wav',
    atMs: 0,
    volume: 1,
    role: 'narration',
  });

  // Captions sit on the primary source clock: scene start 2000 plus the relative time.
  const firstLook = reparsed.captions.filter((c) => c.scene === 'first-look');
  assert.deepEqual(
    firstLook.map((c) => c.id),
    ['first-look-voice-1', 'first-look-voice-2'],
  );
  assert.equal(firstLook[0]?.startMs, 2_000);
  assert.equal(
    firstLook[1]?.startMs,
    2_000 + voicings[1]!.captions[1]!.startMs,
  );
  assert.equal(firstLook[1]?.endMs, 2_000 + voicings[1]!.captions[1]!.endMs);
  assert.equal(firstLook[0]?.text, 'Open the first view.');
});

test('caption ids stay unique against the ids already in the plan', () => {
  const { plan, narration } = smokeVoicing();
  const firstTwo = { ...narration, parts: narration.parts.slice(0, 2) };
  const voicings = planVoicing({
    plan,
    narration: firstTwo,
    alignment: buildFakeAlignment(
      firstTwo.parts.map((part, index) => ({
        text: part.text,
        startS: smokeBursts[index]!.startS,
        endS: smokeBursts[index]!.endS,
      })),
    ),
    readSeconds: 6.3,
    defaultPadMs: smokePadMs,
    minCaptionMs: 1_200,
  });
  const result = buildVoicedPlan({
    plan: {
      ...plan,
      captions: [
        {
          id: 'first-look-voice-1',
          scene: 'second-look',
          startMs: 6_000,
          endMs: 7_000,
          text: 'Existing',
        },
      ],
    },
    voicings,
    planDirectory: '/a',
    outDirectory: '/a/out',
    narrationPath: '/a/out/narration.wav',
  });
  assert.deepEqual(
    result.voiceCaptions.map((caption) => caption.id),
    ['first-look-voice-2', 'first-look-voice-3'],
  );
});

test('plan paths are rebased so they resolve from the output directory', () => {
  assert.equal(
    rebasePath('clip.mp4', '/work/in', '/work/in/voiced'),
    '../clip.mp4',
  );
  assert.equal(
    rebasePath('shots/clip.mp4', '/work/in', '/work/out'),
    '../in/shots/clip.mp4',
  );
  assert.equal(rebasePath('clip.mp4', '/work/in', '/work/in'), 'clip.mp4');
  assert.equal(
    rebasePath('/abs/clip.mp4', '/work/in', '/work/out'),
    '/abs/clip.mp4',
  );

  const { plan, voicings } = smokeVoicing();
  const voiced = buildVoicedPlan({
    plan,
    voicings,
    planDirectory: '/work/in',
    outDirectory: '/work/in/voiced',
    narrationPath: '/work/in/voiced/narration.wav',
  });
  assert.equal(voiced.plan.sources[0]?.path, '../source.mp4');
  assert.equal(voiced.plan.audio[0]?.path, '../tick.wav');
});

test('the voiced plan rebases a music licence like its audio and keeps duckDb', () => {
  const { plan, voicings } = smokeVoicing();
  const withMusic = {
    ...plan,
    audio: [
      ...plan.audio,
      {
        id: 'bed',
        path: 'music/bed.mp3',
        atMs: 0,
        volume: 0.5,
        role: 'music' as const,
        licence: 'music/bed.licence.json',
        duckDb: 12,
      },
    ],
  };
  const voiced = buildVoicedPlan({
    plan: parseRecordedPlan(withMusic),
    voicings,
    planDirectory: '/work/in',
    outDirectory: '/work/in/voiced',
    narrationPath: '/work/in/voiced/narration.wav',
  });
  const bed = voiced.plan.audio.find((track) => track.id === 'bed');
  assert.equal(bed?.path, '../music/bed.mp3');
  assert.equal(bed?.licence, '../music/bed.licence.json');
  assert.equal(bed?.duckDb, 12);
  const tick = voiced.plan.audio.find((track) => track.id === 'tick');
  assert.equal('licence' in tick!, false);
});

test('the assembled narration track is never longer than the voiced timeline allows', () => {
  const { plan, voicings } = smokeVoicing();
  const voiced = buildVoicedPlan({
    plan,
    voicings,
    planDirectory: '/a',
    outDirectory: '/a/out',
    narrationPath: '/a/out/narration.wav',
  });
  const totalFrames = getTotalFrames(
    resolveSceneFrames(voiced.plan.scenes, 30),
  );
  assert.equal(
    totalFrames,
    voicings.reduce((sum, v) => sum + v.afterFrames, 0),
  );
  assert.doesNotThrow(() =>
    assertAudioFitsTimeline(
      [
        {
          id: 'narration',
          atFrame: 0,
          durationMs: narrationTrackDurationMs(totalFrames, 30),
        },
      ],
      totalFrames,
      30,
    ),
  );
});

const sourcesLong = { source: 12_000 };

function windowCheck(secondStartMs: number, allowOverlap: boolean) {
  const { plan, voicings } = smokeVoicing(secondStartMs);
  return checkVoicedSourceWindows({
    plan,
    voicings,
    sourceDurationsMs: sourcesLong,
    allowOverlap,
    readDirectory: '/work/out/read',
  });
}

test('a plan laid out with slack between clips passes without the flag', () => {
  assert.deepEqual(windowCheck(6_000, false), []);
  const { plan, voicings } = smokeVoicing();
  assert.deepEqual(sourcesToProbe(plan, voicings), ['source']);
});

test('a lengthened clip that now reads into another is refused, or recorded with --allow-overlap', () => {
  assert.throws(
    () => windowCheck(4_500, false),
    /scene "first-look" now reads source "source" up to 5800 ms, into scene "second-look" which starts at 4500 ms: the same footage would play twice\. Move "second-look" later, start "first-look" earlier, or pass --allow-overlap\./,
  );
  const allowed = windowCheck(4_500, true);
  assert.deepEqual(allowed, [
    {
      scene: 'first-look',
      source: 'source',
      endMs: 5_800,
      other: 'second-look',
      otherStartMs: 4_500,
    },
  ]);
});

test('an overlap already in the input plan is neither refused nor reported', () => {
  assert.deepEqual(windowCheck(3_000, false), []);
});

test('a clip that grows past the end of its source is refused with the numbers', () => {
  const { plan, voicings } = smokeVoicing();
  assert.throws(
    () =>
      checkVoicedSourceWindows({
        plan,
        voicings,
        sourceDurationsMs: { source: 9_500 },
        allowOverlap: false,
        readDirectory: '/work/out/read',
      }),
    /scene "second-look" now needs 4000 ms of source "source" from 6000 ms at 1x, but the source ends at 9500 ms: 500 ms short\. Start the clip earlier, use a longer recording, or shorten the narration\. The read is saved in \/work\/out\/read and a re-run reuses it\./,
  );
});

test('a saved read is reused only when it matches and --fresh is absent', () => {
  const narration = buildSmokeNarration();
  const request = buildReadRequest({
    voiceId: smokeVoiceId,
    modelId: smokeModelId,
    narration,
  });
  const base = {
    fresh: false,
    saved: structuredClone(request),
    hasAlignment: true,
    hasAudio: true,
    request,
  };
  assert.equal(decideRead(base), 'reuse');
  assert.equal(decideRead({ ...base, fresh: true }), 'new');
  assert.equal(decideRead({ ...base, saved: undefined }), 'new');
  assert.equal(decideRead({ ...base, hasAlignment: false }), 'new');
  assert.equal(decideRead({ ...base, hasAudio: false }), 'new');
  assert.equal(
    decideRead({ ...base, saved: { ...request, voiceId: 'other-voice' } }),
    'new',
  );
  assert.equal(
    decideRead({ ...base, saved: { ...request, modelId: 'other-model' } }),
    'new',
  );
  assert.equal(
    decideRead({ ...base, saved: { ...request, text: `${request.text}!` } }),
    'new',
  );
  assert.equal(
    decideRead({
      ...base,
      saved: {
        ...request,
        parts: request.parts.map((part) => ({ ...part, scene: 'moved' })),
      },
    }),
    'new',
  );
  assert.equal(request.outputFormat, 'mp3_44100_192');
  assert.equal(request.text, joinParts(request.parts.map((p) => p.text)));
});

test('the timing report lists model, voice, loudness, scenes, shifts and the read origin', () => {
  const { voicings } = smokeVoicing();
  const request = buildReadRequest({
    voiceId: smokeVoiceId,
    modelId: smokeModelId,
    narration: buildSmokeNarration(),
  });
  const report = buildTimingReport({
    options: { modelId: smokeModelId, voiceId: smokeVoiceId },
    request,
    loudness: {
      inputI: -22,
      inputTp: -9,
      inputLra: 1,
      outputI: -16,
      outputTp: -3,
      gainDb: 6,
    },
    readSeconds: 10.3,
    read: 'reused',
    charactersCharged: 0,
    totalMsBefore: 6_500,
    totalMsAfter: 10_000,
    voicings,
    audioShifts: [{ id: 'tick', beforeMs: 5_000, afterMs: 7_200 }],
    overlaps: [],
  });
  assert.equal(report.read, 'reused');
  assert.equal(report.model, 'eleven_v4');
  assert.equal(report.loudness.gainDb, 6);
  assert.equal(report.scenes[1]?.id, 'first-look');
  assert.equal(report.scenes[1]?.kind, 'clip');
  assert.equal(report.scenes[1]?.beforeMs, 2_500);
  assert.equal(report.scenes[1]?.afterMs, 3_800);
  assert.deepEqual(report.scenes[0]?.captionStartsMs, []);
  assert.equal(report.scenes[1]?.captionStartsMs.length, 2);
  assert.equal(report.audioShifts[0]?.afterMs, 7_200);
});
