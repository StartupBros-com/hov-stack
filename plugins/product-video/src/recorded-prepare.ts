import { createHash, randomUUID } from 'node:crypto';
import { readFile, rm } from 'node:fs/promises';
import path from 'node:path';

import { probeMediaStreams } from './media-evidence';
import { type MusicLicence } from './music-licence';
import { readMusicLicenceFile, sha256OfFile } from './music-licence-files';
import {
  defaultMusicDuckDb,
  musicFadeVolumeFilter,
  musicLoudnessTargetLufs,
  musicTruePeakCeilingDb,
} from './music-mix';
import { detectSpeechFrames } from './music-speech';
import { normalizeReadLoudness } from './narration-audio';
import { runNarratedCommand as run } from './narrated-command';
import {
  assertSingleLinkRegularFile,
  publishNarratedFileAtomically,
  writeNarratedJsonAtomically,
} from './narrated-files';
import { normalizeNarrationAudio, probeLocalMedia } from './narrated-media';
import {
  type RecordedPlan,
  type RecordedResolvedManifest,
  type RecordedScene,
  parseRecordedPlan,
  parseRecordedResolvedManifest,
  recordedCompositionId,
  recordedSchemaVersion,
} from './recorded-contracts';
import {
  createRecordedRun,
  getRecordedFileSha256,
  getRecordedRunPaths,
  recordedAudioFileName,
  recordedPublicAssetPath,
  recordedSourceFileName,
} from './recorded-files';
import {
  framesToMs,
  getTotalFrames,
  msToFrames,
  closeShortCaptionGaps,
  resolveCaptionsToOutput,
  resolveSceneFrames,
} from './recorded-timeline';
type ProbedSource = {
  width: number;
  height: number;
  frameCount: number;
  durationMs: number;
};

/**
 * Every source is re-encoded to one shape the composition can seek exactly:
 * H264, yuv420p, constant frame rate at the canvas fps, timestamps from zero,
 * even dimensions, square pixels, no audio.
 */
export function buildSourceNormalizationArguments({
  fps,
  inputPath,
  outputPath,
}: {
  fps: number;
  inputPath: string;
  outputPath: string;
}) {
  return [
    '-hide_banner',
    '-loglevel',
    'error',
    '-n',
    '-i',
    inputPath,
    '-an',
    '-vf',
    `setpts=PTS-STARTPTS,fps=${fps},scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p`,
    '-fps_mode',
    'cfr',
    '-c:v',
    'libx264',
    '-preset',
    'medium',
    '-crf',
    '12',
    '-movflags',
    '+faststart',
    '-video_track_timescale',
    String(fps * 1_000),
    outputPath,
  ];
}

function assertHasVideoStream(inputPath: string, field: string) {
  const probe = probeMediaStreams(inputPath, false);
  const video = probe.streams?.find(
    (stream) => stream.codec_type === 'video' && stream.width !== undefined,
  );
  if (!video) {
    throw new Error(`${field}: ${inputPath} has no video stream`);
  }
}

async function normalizeSource({
  fps,
  inputPath,
  outputPath,
}: {
  fps: number;
  inputPath: string;
  outputPath: string;
}) {
  const temporaryPath = path.join(
    path.dirname(outputPath),
    `.${path.basename(outputPath, '.mp4')}.${randomUUID()}.tmp.mp4`,
  );
  try {
    run(
      'ffmpeg',
      buildSourceNormalizationArguments({
        fps,
        inputPath,
        outputPath: temporaryPath,
      }),
    );
    await publishNarratedFileAtomically(temporaryPath, outputPath);
  } catch (error) {
    await rm(temporaryPath, { force: true });
    throw error;
  }
}

function probeNormalizedSource(filePath: string, field: string): ProbedSource {
  const probe = probeMediaStreams(filePath, true);
  const video = probe.streams?.find((stream) => stream.codec_type === 'video');
  if (
    !video ||
    video.codec_name !== 'h264' ||
    video.pix_fmt !== 'yuv420p' ||
    !video.width ||
    !video.height
  ) {
    throw new Error(`${field}: normalized source is not H264 yuv420p video`);
  }
  const frameCount = Number(video.nb_read_frames);
  const durationSeconds = Number(probe.format?.duration);
  if (!Number.isInteger(frameCount) || frameCount < 1) {
    throw new Error(`${field}: normalized source has no decodable frames`);
  }
  if (!Number.isFinite(durationSeconds) || durationSeconds <= 0) {
    throw new Error(`${field}: normalized source has no positive duration`);
  }
  return {
    width: video.width,
    height: video.height,
    frameCount,
    durationMs: Math.max(1, Math.round(durationSeconds * 1_000)),
  };
}

/** A music bed shorter than this after trimming is a plan mistake, not a bed. */
const minimumMusicMs = 1_000;

/**
 * Read the licence record of a music track and prove it covers this very file:
 * the record is refused when it is unusable or was written for other audio.
 */
async function readMusicTrackLicence({
  index,
  licencePath,
  audioPath,
}: {
  index: number;
  licencePath: string;
  audioPath: string;
}): Promise<MusicLicence> {
  let record: MusicLicence;
  try {
    record = await readMusicLicenceFile(licencePath);
  } catch (error) {
    throw new Error(
      `audio.${index}.licence: ${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  }
  const actual = await sha256OfFile(audioPath);
  if (record.sha256 !== actual) {
    throw new Error(
      `audio.${index}.licence: the licence record belongs to another file (record sha256 ${record.sha256}, ${path.basename(audioPath)} is ${actual})`,
    );
  }
  return record;
}

export type PreparedRecorded = {
  manifest: RecordedResolvedManifest;
  manifestPath: string;
  runId: string;
  /** Caption gaps shorter than a second that were closed into hard swaps. */
  captionGapsClosed: number;
};

/** Resolve plan scenes into frames; source windows are checked by the caller. */
export function resolvePlanScenes(plan: RecordedPlan): RecordedScene[] {
  const { fps } = plan.canvas;
  const frames = resolveSceneFrames(plan.scenes, fps);
  return plan.scenes.map((scene, index) => {
    const range = frames[index]!;
    if (scene.kind === 'card') {
      return {
        kind: 'card',
        id: scene.id,
        fromFrame: range.fromFrame,
        durationFrames: range.durationFrames,
        ...(scene.eyebrow ? { eyebrow: scene.eyebrow } : {}),
        title: scene.title,
        lines: scene.lines,
        statement: scene.statement,
        ...(scene.emphasis ? { emphasis: scene.emphasis } : {}),
        ...(scene.note ? { note: scene.note } : {}),
        align: scene.align,
      };
    }
    const reference = (value: NonNullable<typeof scene.secondary>) => ({
      source: value.source,
      startFrame: msToFrames(value.startMs, fps),
      playbackRate: value.playbackRate,
    });
    return {
      kind: 'clip',
      id: scene.id,
      layout: scene.layout,
      fromFrame: range.fromFrame,
      durationFrames: range.durationFrames,
      ...(scene.heading ? { heading: scene.heading } : {}),
      primary: reference(scene.primary),
      ...(scene.secondary ? { secondary: reference(scene.secondary) } : {}),
    };
  });
}

/** Refuse a clip that reads past the end of its normalized source. */
export function assertSceneWindowsInsideSources(
  scenes: readonly RecordedScene[],
  sources: readonly { id: string; frameCount: number; durationMs: number }[],
) {
  scenes.forEach((scene, index) => {
    if (scene.kind !== 'clip') {
      return;
    }
    for (const key of ['primary', 'secondary'] as const) {
      const reference = scene[key];
      if (!reference) {
        continue;
      }
      const source = sources.find(
        (candidate) => candidate.id === reference.source,
      );
      if (!source) {
        throw new Error(
          `scenes.${index}.${key}.source: unknown source "${reference.source}"`,
        );
      }
      const lastFrame =
        reference.startFrame +
        (scene.durationFrames - 1) * reference.playbackRate;
      if (lastFrame >= source.frameCount) {
        throw new Error(
          `scenes.${index}.${key}: scene "${scene.id}" reads source frame ${lastFrame} but source "${source.id}" has ${source.frameCount} frames (${source.durationMs}ms); shorten the scene, lower startMs or playbackRate`,
        );
      }
    }
  });
}

/** One plan audio track as the resolved manifest records it; `role` is carried through. */
export function resolvePlanAudioTrack({
  runId,
  fps,
  track,
  sha256,
  durationMs,
  licence,
  loudnessLufs,
  speechFrames,
}: {
  runId: string;
  fps: number;
  track: RecordedPlan['audio'][number];
  sha256: string;
  durationMs: number;
  /** The parsed licence record of a music track, embedded in the manifest. */
  licence?: MusicLicence;
  /** Integrated loudness measured after normalisation (music). */
  loudnessLufs?: number;
  /** Absolute speech frames of a narration track, computed only when the plan has music. */
  speechFrames?: Array<[number, number]>;
}): RecordedResolvedManifest['audio'][number] {
  const isMusic = track.role === 'music';
  return {
    id: track.id,
    asset: recordedPublicAssetPath(runId, recordedAudioFileName(track.id)),
    sha256,
    atFrame: msToFrames(track.atMs, fps),
    durationMs,
    volume: track.volume,
    ...(track.role ? { role: track.role } : {}),
    ...(isMusic ? { duckDb: track.duckDb ?? defaultMusicDuckDb } : {}),
    ...(licence ? { licence } : {}),
    ...(loudnessLufs === undefined ? {} : { loudnessLufs }),
    ...(speechFrames ? { speechFrames } : {}),
  };
}

export function assertAudioFitsTimeline(
  tracks: readonly { id: string; atFrame: number; durationMs: number }[],
  durationFrames: number,
  fps: number,
) {
  const totalMs = framesToMs(durationFrames, fps);
  const frameMs = 1_000 / fps;
  tracks.forEach((track, index) => {
    const atMs = framesToMs(track.atFrame, fps);
    if (atMs + track.durationMs > totalMs + frameMs) {
      throw new Error(
        `audio.${index}.atMs: track "${track.id}" ends at ${atMs + track.durationMs}ms but the video is ${totalMs}ms; refusing to clip it`,
      );
    }
  });
}

export async function prepareRecordedPlan(
  planPath: string,
): Promise<PreparedRecorded> {
  const absolutePlanPath = path.resolve(planPath);
  await assertSingleLinkRegularFile(absolutePlanPath);
  const planBytes = await readFile(absolutePlanPath);
  const planText = planBytes.toString('utf8');
  const planSha256 = createHash('sha256').update(planBytes).digest('hex');
  let planJson: unknown;
  try {
    planJson = JSON.parse(planText);
  } catch (error) {
    throw new Error(
      `Could not parse ${absolutePlanPath}: ${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  }
  const plan = parseRecordedPlan(planJson);
  const planDirectory = path.dirname(absolutePlanPath);
  const { fps } = plan.canvas;

  const sourceInputs: string[] = [];
  for (const [index, source] of plan.sources.entries()) {
    const inputPath = path.resolve(planDirectory, source.path);
    try {
      await assertSingleLinkRegularFile(inputPath);
    } catch (error) {
      throw new Error(
        `sources.${index}.path: ${error instanceof Error ? error.message : String(error)}`,
        { cause: error },
      );
    }
    assertHasVideoStream(inputPath, `sources.${index}.path`);
    sourceInputs.push(inputPath);
  }
  const audioInputs: string[] = [];
  const musicLicences = new Map<number, MusicLicence>();
  for (const [index, track] of plan.audio.entries()) {
    const inputPath = path.resolve(planDirectory, track.path);
    try {
      await assertSingleLinkRegularFile(inputPath);
    } catch (error) {
      throw new Error(
        `audio.${index}.path: ${error instanceof Error ? error.message : String(error)}`,
        { cause: error },
      );
    }
    if (!probeLocalMedia(inputPath).audio) {
      throw new Error(`audio.${index}.path: ${inputPath} has no audio stream`);
    }
    audioInputs.push(inputPath);
    if (track.role === 'music') {
      musicLicences.set(
        index,
        await readMusicTrackLicence({
          index,
          licencePath: path.resolve(planDirectory, track.licence!),
          audioPath: inputPath,
        }),
      );
    }
  }

  const paths = await createRecordedRun(plan.runId);
  try {
    const sources: RecordedResolvedManifest['sources'] = [];
    for (const [index, source] of plan.sources.entries()) {
      const outputPath = path.join(
        paths.runDirectory,
        recordedSourceFileName(source.id),
      );
      const originalSha256 = await getRecordedFileSha256(sourceInputs[index]!);
      await normalizeSource({
        fps,
        inputPath: sourceInputs[index]!,
        outputPath,
      });
      const probed = probeNormalizedSource(outputPath, `sources.${index}`);
      sources.push({
        id: source.id,
        ...(source.label ? { label: source.label } : {}),
        asset: recordedPublicAssetPath(
          plan.runId,
          recordedSourceFileName(source.id),
        ),
        sha256: await getRecordedFileSha256(outputPath),
        originalSha256,
        ...probed,
      });
    }

    const scenes = resolvePlanScenes(plan);
    assertSceneWindowsInsideSources(scenes, sources);
    const sceneFrames = resolveSceneFrames(plan.scenes, fps);
    const durationFrames = getTotalFrames(sceneFrames);

    const audio: RecordedResolvedManifest['audio'] = [];
    for (const [index, track] of plan.audio.entries()) {
      const outputPath = path.join(
        paths.runDirectory,
        recordedAudioFileName(track.id),
      );
      let loudnessLufs: number | undefined;
      if (track.role === 'music') {
        // Music is trimmed to the video and brought to a fixed level; every
        // other role keeps its own level and is refused when it overruns.
        const remainingMs =
          framesToMs(durationFrames, fps) -
          framesToMs(msToFrames(track.atMs, fps), fps);
        if (remainingMs < minimumMusicMs) {
          throw new Error(
            `audio.${index}.atMs: music track "${track.id}" starts with only ${remainingMs}ms of video left`,
          );
        }
        // Levelled as the render plays it, fades included: on a short cut the
        // fades are most of the bed, so levelling the flat file leaves it quiet.
        const { measuredLufs } = await normalizeReadLoudness(
          audioInputs[index]!,
          outputPath,
          2,
          {
            integrated: musicLoudnessTargetLufs,
            truePeak: musicTruePeakCeilingDb,
            maxDurationMs: remainingMs,
            measureThrough: (durationMs) =>
              musicFadeVolumeFilter(durationMs, fps),
          },
        );
        loudnessLufs = Number(measuredLufs.toFixed(2));
      } else {
        await normalizeNarrationAudio(audioInputs[index]!, outputPath);
      }
      const probed = probeLocalMedia(outputPath);
      if (!probed.audio || probed.audio.sampleRate !== 48_000) {
        throw new Error(`audio.${index}: normalized audio must be 48kHz`);
      }
      audio.push(
        resolvePlanAudioTrack({
          runId: plan.runId,
          fps,
          track,
          sha256: await getRecordedFileSha256(outputPath),
          durationMs: probed.durationMs,
          licence: musicLicences.get(index),
          loudnessLufs,
        }),
      );
    }
    assertAudioFitsTimeline(audio, durationFrames, fps);
    if (musicLicences.size > 0) {
      // The mix ducks the bed under speech, so it needs to know where the
      // narration speaks; measured on the normalised WAV the render plays.
      for (const track of audio) {
        if (track.role !== 'narration') {
          continue;
        }
        track.speechFrames = detectSpeechFrames(
          path.join(paths.runDirectory, recordedAudioFileName(track.id)),
          { fps, atFrame: track.atFrame, totalFrames: durationFrames },
        );
      }
    }

    const captions = closeShortCaptionGaps(
      resolveCaptionsToOutput(plan, sceneFrames, fps),
    );
    const manifest = parseRecordedResolvedManifest({
      schemaVersion: recordedSchemaVersion,
      compositionId: recordedCompositionId,
      runId: plan.runId,
      planSha256,
      canvas: plan.canvas,
      theme: plan.theme,
      durationFrames,
      durationMs: framesToMs(durationFrames, fps),
      sources,
      audio,
      scenes,
      captions: captions.cues,
    });
    await writeNarratedJsonAtomically(paths.resolvedManifestPath, manifest);
    return {
      manifest,
      manifestPath: getRecordedRunPaths(plan.runId).resolvedManifestPath,
      runId: plan.runId,
      captionGapsClosed: captions.closed,
    };
  } catch (error) {
    // The run directory was created by this call, so a failed prepare leaves
    // nothing behind and the run id stays usable.
    await rm(paths.runDirectory, { force: true, recursive: true });
    throw error;
  }
}
