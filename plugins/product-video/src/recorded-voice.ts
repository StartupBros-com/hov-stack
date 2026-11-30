import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

import {
  type Alignment,
  type ElevenLabsClient,
  assertAlignmentMatches,
  assertModelCanRead,
  defaultOutputFormat,
} from './elevenlabs';
import {
  type Loudness,
  assembleNarrationTrack,
  cutClip,
  normalizeReadLoudness,
} from './narration-audio';
import {
  type NewOverlap,
  type OverlapScene,
  type TimedCaption,
  captionTiming,
  cutPoints,
  findNewSourceOverlaps,
  joinParts,
  locateParts,
  overlapMessage,
  planSceneTiming,
  remapTimelineMs,
  shortfallMessage,
  sourceWindowShortfalls,
  speechSpans,
} from './narration-read';
import { assertSingleLinkRegularFile } from './narrated-files';
import { probeLocalMedia } from './narrated-media';
import { framesToMs } from './recorded-contracts';
import {
  type RecordedNarration,
  assertNarrationMatchesPlan,
  narrationTrackId,
  parseRecordedNarration,
} from './recorded-narration-contracts';
import { type RecordedPlan, parseRecordedPlan } from './recorded-contracts';
import { getTotalFrames, resolveSceneFrames } from './recorded-timeline';

export type ReadRequest = {
  voiceId: string;
  modelId: string;
  outputFormat: string;
  text: string;
  parts: { scene: string; text: string }[];
};

export function buildReadRequest({
  voiceId,
  modelId,
  outputFormat = defaultOutputFormat,
  narration,
}: {
  voiceId: string;
  modelId: string;
  outputFormat?: string;
  narration: RecordedNarration;
}): ReadRequest {
  return {
    voiceId,
    modelId,
    outputFormat,
    text: joinParts(narration.parts.map((part) => part.text)),
    parts: narration.parts.map((part) => ({
      scene: part.scene,
      text: part.text,
    })),
  };
}

function canonicalRequest(request: ReadRequest) {
  return JSON.stringify({
    voiceId: request.voiceId,
    modelId: request.modelId,
    outputFormat: request.outputFormat,
    text: request.text,
    parts: request.parts.map((part) => ({
      scene: part.scene,
      text: part.text,
    })),
  });
}

/** A saved read is reused only when all three files exist and it was made for exactly this request. */
export function decideRead({
  fresh,
  saved,
  hasAlignment,
  hasAudio,
  request,
}: {
  fresh: boolean;
  saved: ReadRequest | undefined;
  hasAlignment: boolean;
  hasAudio: boolean;
  request: ReadRequest;
}): 'reuse' | 'new' {
  if (fresh || !saved || !hasAlignment || !hasAudio) {
    return 'new';
  }
  return canonicalRequest(saved) === canonicalRequest(request)
    ? 'reuse'
    : 'new';
}

/** A plan path that resolved from `fromDirectory` must resolve to the same file from `toDirectory`. */
export function rebasePath(
  value: string,
  fromDirectory: string,
  toDirectory: string,
) {
  if (path.isAbsolute(value)) {
    return value;
  }
  return path.relative(toDirectory, path.resolve(fromDirectory, value));
}

export type SceneVoicing = {
  id: string;
  kind: 'card' | 'clip';
  beforeFrames: number;
  afterFrames: number;
  beforeMs: number;
  afterMs: number;
  /** The slice of the normalized read this scene plays, when narrated. */
  clip?: { startS: number; endS: number };
  speechStartMs?: number;
  speechEndMs?: number;
  captions: TimedCaption[];
};

/** New length, clip window and captions for every scene; pure. */
export function planVoicing({
  plan,
  narration,
  alignment,
  readSeconds,
  defaultPadMs,
  minCaptionMs,
}: {
  plan: RecordedPlan;
  narration: RecordedNarration;
  alignment: Alignment;
  readSeconds: number;
  defaultPadMs: number;
  minCaptionMs: number;
}): SceneVoicing[] {
  const { fps } = plan.canvas;
  const texts = narration.parts.map((part) => part.text);
  const text = joinParts(texts);
  const ranges = locateParts(text, texts);
  const spans = speechSpans(alignment, ranges);
  const lastSpeechS = spans.at(-1)?.endS ?? 0;
  const cuts = cutPoints(spans, Math.max(readSeconds, lastSpeechS));
  const oldFrames = resolveSceneFrames(plan.scenes, fps);

  return plan.scenes.map((scene, sceneIndex) => {
    const beforeFrames = oldFrames[sceneIndex]!.durationFrames;
    const beforeMs = framesToMs(beforeFrames, fps);
    const partIndex = narration.parts.findIndex(
      (part) => part.scene === scene.id,
    );
    const part = narration.parts[partIndex];
    if (!part) {
      return {
        id: scene.id,
        kind: scene.kind,
        beforeFrames,
        afterFrames: beforeFrames,
        beforeMs,
        afterMs: beforeMs,
        captions: [],
      };
    }
    const span = spans[partIndex]!;
    const cutStartS = cuts[partIndex]!;
    const cutEndS = cuts[partIndex + 1]!;
    const timing = planSceneTiming({
      fps,
      floorMs: scene.durationMs,
      cutStartS,
      cutEndS,
      speechStartS: span.startS,
      speechEndS: span.endS,
      padMs: part.padMs ?? defaultPadMs,
    });
    const captions = part.captions?.length
      ? captionTiming({
          fps,
          partText: part.text,
          partStart: ranges[partIndex]!.start,
          lines: part.captions,
          alignment,
          cutStartS,
          sceneMs: timing.ms,
          speechEndRelMs: timing.speechEndRelMs,
          minCaptionMs,
        })
      : [];
    return {
      id: scene.id,
      kind: scene.kind,
      beforeFrames,
      afterFrames: timing.frames,
      beforeMs,
      afterMs: timing.ms,
      clip: { startS: cutStartS, endS: cutEndS },
      speechStartMs: timing.speechStartRelMs,
      speechEndMs: timing.speechEndRelMs,
      captions,
    };
  });
}

/**
 * A scene whose planned frames are unchanged keeps its authored duration,
 * unless it carries voice captions, which end at the frame-exact scene length.
 */
function sceneDurationAfter(
  scene: RecordedPlan['scenes'][number],
  voicing: SceneVoicing,
) {
  return voicing.afterFrames > voicing.beforeFrames ||
    voicing.captions.length > 0
    ? voicing.afterMs
    : scene.durationMs;
}

function overlapScenes(
  plan: RecordedPlan,
  durations: readonly number[],
): OverlapScene[] {
  return plan.scenes.flatMap((scene, index) =>
    scene.kind === 'clip'
      ? [
          {
            id: scene.id,
            durationMs: durations[index]!,
            primary: scene.primary,
            secondary: scene.secondary,
          },
        ]
      : [],
  );
}

/**
 * Refuses a lengthened clip that now runs past its source or into footage
 * another clip already shows; returns the overlaps `--allow-overlap` let through.
 */
export function checkVoicedSourceWindows({
  plan,
  voicings,
  sourceDurationsMs,
  allowOverlap,
  readDirectory,
}: {
  plan: RecordedPlan;
  voicings: readonly SceneVoicing[];
  sourceDurationsMs: Readonly<Record<string, number>>;
  allowOverlap: boolean;
  readDirectory: string;
}): NewOverlap[] {
  const afterDurations = plan.scenes.map((scene, index) =>
    sceneDurationAfter(scene, voicings[index]!),
  );
  plan.scenes.forEach((scene, index) => {
    if (scene.kind !== 'clip' || afterDurations[index]! <= scene.durationMs) {
      return;
    }
    const [shortfall] = sourceWindowShortfalls({
      durationMs: afterDurations[index]!,
      primary: scene.primary,
      secondary: scene.secondary,
      sourceDurationsMs,
    });
    if (shortfall) {
      throw new Error(shortfallMessage(scene.id, shortfall, readDirectory));
    }
  });
  const overlaps = findNewSourceOverlaps({
    before: overlapScenes(
      plan,
      plan.scenes.map((scene) => scene.durationMs),
    ),
    after: overlapScenes(plan, afterDurations),
  });
  const [first] = overlaps;
  if (first && !allowOverlap) {
    throw new Error(overlapMessage(first));
  }
  return overlaps;
}

/** Sources that a lengthened clip reads, to probe only what is needed. */
export function sourcesToProbe(
  plan: RecordedPlan,
  voicings: readonly SceneVoicing[],
) {
  const ids = new Set<string>();
  plan.scenes.forEach((scene, index) => {
    if (
      scene.kind === 'clip' &&
      voicings[index]!.afterFrames > voicings[index]!.beforeFrames
    ) {
      ids.add(scene.primary.source);
      if (scene.secondary) {
        ids.add(scene.secondary.source);
      }
    }
  });
  return [...ids];
}

export type AudioShift = { id: string; beforeMs: number; afterMs: number };

/** The voiced plan: longer scenes, voice captions, shifted sound effects, the narration track. */
export function buildVoicedPlan({
  plan,
  voicings,
  planDirectory,
  outDirectory,
  narrationPath,
}: {
  plan: RecordedPlan;
  voicings: readonly SceneVoicing[];
  planDirectory: string;
  outDirectory: string;
  narrationPath: string;
}) {
  const oldDurations = voicings.map((voicing) => voicing.beforeMs);
  const newDurations = voicings.map((voicing) => voicing.afterMs);
  const audioShifts: AudioShift[] = plan.audio.map((track) => ({
    id: track.id,
    beforeMs: track.atMs,
    afterMs: remapTimelineMs(oldDurations, newDurations, track.atMs),
  }));

  const usedIds = new Set(plan.captions.map((caption) => caption.id));
  const voiceCaptions: RecordedPlan['captions'] = [];
  plan.scenes.forEach((scene, index) => {
    const voicing = voicings[index]!;
    if (scene.kind !== 'clip' || voicing.captions.length === 0) {
      return;
    }
    const { startMs, playbackRate } = scene.primary;
    let counter = 0;
    for (const caption of voicing.captions) {
      let id: string;
      do {
        counter += 1;
        id = `${scene.id}-voice-${counter}`;
      } while (usedIds.has(id));
      usedIds.add(id);
      voiceCaptions.push({
        id,
        scene: scene.id,
        startMs: startMs + Math.round(caption.startMs * playbackRate),
        endMs: startMs + Math.round(caption.endMs * playbackRate),
        text: caption.text,
      });
    }
  });

  const rebase = (value: string) =>
    rebasePath(value, planDirectory, outDirectory);
  const voiced = {
    ...plan,
    sources: plan.sources.map((source) => ({
      ...source,
      path: rebase(source.path),
    })),
    audio: [
      ...plan.audio.map((track, index) => ({
        ...track,
        path: rebase(track.path),
        atMs: audioShifts[index]!.afterMs,
      })),
      {
        id: narrationTrackId,
        path: path.relative(outDirectory, narrationPath),
        atMs: 0,
        volume: 1,
        role: 'narration' as const,
      },
    ],
    scenes: plan.scenes.map((scene, index) => ({
      ...scene,
      durationMs: sceneDurationAfter(scene, voicings[index]!),
    })),
    captions: [...plan.captions, ...voiceCaptions],
  };
  return { plan: parseRecordedPlan(voiced), audioShifts, voiceCaptions };
}

export type VoiceOptions = {
  planPath: string;
  scriptPath: string;
  voiceId: string;
  outDirectory: string;
  modelId: string;
  padMs: number;
  minCaptionMs: number;
  fresh: boolean;
  allowOverlap: boolean;
};

export type VoiceResult = {
  planPath: string;
  narrationPath: string;
  totalMs: number;
  scenesLengthened: number;
  read: 'new' | 'reused';
  charactersCharged: number | null;
};

async function readJsonIfPresent(filePath: string) {
  try {
    return JSON.parse(await readFile(filePath, 'utf8')) as unknown;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return undefined;
    }
    throw new Error(`Could not read ${filePath}: a saved read is damaged`, {
      cause: error,
    });
  }
}

async function exists(filePath: string) {
  try {
    await assertSingleLinkRegularFile(filePath);
    return true;
  } catch {
    return false;
  }
}

async function writeJson(filePath: string, value: unknown, mode = 0o600) {
  await writeFile(filePath, `${JSON.stringify(value, null, 2)}\n`, { mode });
}

function isReadRequest(value: unknown): value is ReadRequest {
  const candidate = value as Partial<ReadRequest> | undefined;
  return (
    typeof candidate === 'object' &&
    candidate !== null &&
    typeof candidate.voiceId === 'string' &&
    typeof candidate.modelId === 'string' &&
    typeof candidate.outputFormat === 'string' &&
    typeof candidate.text === 'string' &&
    Array.isArray(candidate.parts)
  );
}

function isAlignment(value: unknown): value is Alignment {
  const candidate = value as Partial<Alignment> | undefined;
  return (
    typeof candidate === 'object' &&
    candidate !== null &&
    Array.isArray(candidate.characters) &&
    Array.isArray(candidate.character_start_times_seconds) &&
    Array.isArray(candidate.character_end_times_seconds)
  );
}

/** Reuse a saved read, or pay for a new one and save it before anything else can fail. */
async function obtainRead({
  readDirectory,
  request,
  fresh,
  createClient,
}: {
  readDirectory: string;
  request: ReadRequest;
  fresh: boolean;
  createClient: () => ElevenLabsClient;
}) {
  const requestPath = path.join(readDirectory, 'request.json');
  const alignmentPath = path.join(readDirectory, 'alignment.json');
  const audioPath = path.join(readDirectory, 'narration.mp3');
  const savedRequest = await readJsonIfPresent(requestPath);
  const savedAlignment = await readJsonIfPresent(alignmentPath);
  const decision = decideRead({
    fresh,
    saved: isReadRequest(savedRequest) ? savedRequest : undefined,
    hasAlignment: isAlignment(savedAlignment),
    hasAudio: await exists(audioPath),
    request,
  });
  if (decision === 'reuse' && isAlignment(savedAlignment)) {
    assertAlignmentMatches(request.text, savedAlignment);
    return {
      read: 'reused' as const,
      alignment: savedAlignment,
      audioPath,
      charactersCharged: 0,
    };
  }

  const client = createClient();
  const characters = Array.from(request.text).length;
  assertModelCanRead(await client.listModels(), request.modelId, characters);
  const result = await client.readWithTimestamps({
    voiceId: request.voiceId,
    modelId: request.modelId,
    text: request.text,
    outputFormat: request.outputFormat,
  });
  assertAlignmentMatches(request.text, result.alignment);
  await writeFile(audioPath, result.audio, { mode: 0o600 });
  await writeJson(alignmentPath, result.alignment);
  // The request is written last: a half-written read is never reused.
  await writeJson(requestPath, request);
  return {
    read: 'new' as const,
    alignment: result.alignment,
    audioPath,
    charactersCharged: result.charactersCharged,
  };
}

export async function voiceRecordedPlan(
  options: VoiceOptions,
  { createClient }: { createClient: () => ElevenLabsClient },
): Promise<VoiceResult> {
  const planPath = path.resolve(options.planPath);
  const outDirectory = path.resolve(options.outDirectory);
  const planDirectory = path.dirname(planPath);
  if (path.join(outDirectory, 'plan.json') === planPath) {
    throw new Error(
      'The output directory would overwrite the input plan; pass a different --out-dir',
    );
  }

  await assertSingleLinkRegularFile(planPath);
  const plan = parseRecordedPlan(JSON.parse(await readFile(planPath, 'utf8')));
  await assertSingleLinkRegularFile(path.resolve(options.scriptPath));
  const narration = parseRecordedNarration(
    JSON.parse(await readFile(path.resolve(options.scriptPath), 'utf8')),
  );
  assertNarrationMatchesPlan(narration, plan);

  const readDirectory = path.join(outDirectory, 'read');
  await mkdir(readDirectory, { recursive: true, mode: 0o700 });
  const request = buildReadRequest({
    voiceId: options.voiceId,
    modelId: options.modelId,
    narration,
  });
  const obtained = await obtainRead({
    readDirectory,
    request,
    fresh: options.fresh,
    createClient,
  });

  const normalizedPath = path.join(outDirectory, 'narration-16lufs.wav');
  const { loudness, durationMs: readMs } = await normalizeReadLoudness(
    obtained.audioPath,
    normalizedPath,
    1,
  );
  const voicings = planVoicing({
    plan,
    narration,
    alignment: obtained.alignment,
    readSeconds: readMs / 1_000,
    defaultPadMs: options.padMs,
    minCaptionMs: options.minCaptionMs,
  });

  const sourceDurationsMs: Record<string, number> = {};
  for (const sourceId of sourcesToProbe(plan, voicings)) {
    const source = plan.sources.find((candidate) => candidate.id === sourceId)!;
    sourceDurationsMs[sourceId] = probeLocalMedia(
      path.resolve(planDirectory, source.path),
    ).durationMs;
  }
  const overlaps = checkVoicedSourceWindows({
    plan,
    voicings,
    sourceDurationsMs,
    allowOverlap: options.allowOverlap,
    readDirectory,
  });

  const clipDirectory = path.join(outDirectory, 'clips');
  await mkdir(clipDirectory, { recursive: true, mode: 0o700 });
  const { fps } = plan.canvas;
  const newFrames = voicings.map((voicing) => voicing.afterFrames);
  const totalFrames = newFrames.reduce((sum, frames) => sum + frames, 0);
  const placed = [];
  let startFrame = 0;
  for (const voicing of voicings) {
    if (voicing.clip) {
      const clipPath = path.join(clipDirectory, `${voicing.id}.wav`);
      await cutClip({
        input: normalizedPath,
        output: clipPath,
        startS: voicing.clip.startS,
        endS: voicing.clip.endS,
      });
      placed.push({
        id: voicing.id,
        startMs: framesToMs(startFrame, fps),
        path: clipPath,
      });
    }
    startFrame += voicing.afterFrames;
  }
  const narrationPath = path.join(outDirectory, 'narration.wav');
  await assembleNarrationTrack({
    clips: placed,
    totalFrames,
    fps,
    outputPath: narrationPath,
  });

  const voiced = buildVoicedPlan({
    plan,
    voicings,
    planDirectory,
    outDirectory,
    narrationPath,
  });
  const voicedFrames = getTotalFrames(
    resolveSceneFrames(voiced.plan.scenes, fps),
  );
  if (voicedFrames !== totalFrames) {
    throw new Error(
      `Voiced plan resolves to ${voicedFrames} frames, expected ${totalFrames}`,
    );
  }
  const voicedPlanPath = path.join(outDirectory, 'plan.json');
  await writeJson(voicedPlanPath, voiced.plan, 0o644);

  const totalBefore = voicings.reduce((sum, v) => sum + v.beforeFrames, 0);
  const lengthened = voicings.filter(
    (voicing) => voicing.afterFrames > voicing.beforeFrames,
  ).length;
  const totalMs = framesToMs(totalFrames, fps);
  await writeJson(
    path.join(outDirectory, 'timing.json'),
    buildTimingReport({
      options,
      request,
      loudness,
      readSeconds: readMs / 1_000,
      read: obtained.read,
      charactersCharged: obtained.charactersCharged,
      totalMsBefore: framesToMs(totalBefore, fps),
      totalMsAfter: totalMs,
      voicings,
      audioShifts: voiced.audioShifts,
      overlaps,
    }),
    0o644,
  );

  return {
    planPath: voicedPlanPath,
    narrationPath,
    totalMs,
    scenesLengthened: lengthened,
    read: obtained.read,
    charactersCharged: obtained.charactersCharged,
  };
}

export function buildTimingReport({
  options,
  request,
  loudness,
  readSeconds,
  read,
  charactersCharged,
  totalMsBefore,
  totalMsAfter,
  voicings,
  audioShifts,
  overlaps,
}: {
  options: Pick<VoiceOptions, 'modelId' | 'voiceId'>;
  request: ReadRequest;
  loudness: Loudness;
  readSeconds: number;
  read: 'new' | 'reused';
  charactersCharged: number | null;
  totalMsBefore: number;
  totalMsAfter: number;
  voicings: readonly SceneVoicing[];
  audioShifts: readonly AudioShift[];
  overlaps: readonly NewOverlap[];
}) {
  return {
    model: options.modelId,
    voiceId: options.voiceId,
    characters: Array.from(request.text).length,
    charactersCharged,
    readSeconds,
    read,
    loudness: {
      inputI: loudness.inputI,
      inputTp: loudness.inputTp,
      outputI: loudness.outputI,
      outputTp: loudness.outputTp,
      gainDb: loudness.gainDb,
    },
    totalMsBefore,
    totalMsAfter,
    scenes: voicings.map((voicing) => ({
      id: voicing.id,
      kind: voicing.kind,
      beforeMs: voicing.beforeMs,
      afterMs: voicing.afterMs,
      clipMs: voicing.clip
        ? Math.round((voicing.clip.endS - voicing.clip.startS) * 1_000)
        : null,
      speechStartMs: voicing.speechStartMs ?? null,
      speechEndMs: voicing.speechEndMs ?? null,
      captionStartsMs: voicing.captions.map((caption) => caption.startMs),
    })),
    audioShifts,
    overlaps,
  };
}
