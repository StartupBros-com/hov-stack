import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

import {
  type ElevenLabsClient,
  defaultMusicModel,
  defaultOutputFormat,
} from './elevenlabs';
import { type MusicLicence, elevenLabsMusicTermsUrl } from './music-licence';
import {
  musicLicencePathFor,
  readMusicLicenceFile,
  sha256OfFile,
  writeMusicLicenceFile,
} from './music-licence-files';
import {
  hasReplaceableMusicTarget,
  publishMusicFiles,
  withMusicDirectoryLock,
} from './music-publication';
import { assertSingleLinkRegularFile } from './narrated-files';

export const minMusicLengthMs = 3_000;
export const maxMusicLengthMs = 300_000;
const maxPromptCharacters = 4_000;

export type MusicRequest = {
  modelId: string;
  prompt: string;
  musicLengthMs: number;
  forceInstrumental: true;
  outputFormat: string;
};

export function buildMusicRequest({
  prompt,
  musicLengthMs,
  modelId = defaultMusicModel,
  outputFormat = defaultOutputFormat,
}: {
  prompt: string;
  musicLengthMs: number;
  modelId?: string;
  outputFormat?: string;
}): MusicRequest {
  const trimmed = prompt.trim();
  if (!trimmed) {
    throw new Error('--prompt must not be empty');
  }
  if (Array.from(trimmed).length > maxPromptCharacters) {
    throw new Error(
      `--prompt must be at most ${maxPromptCharacters} characters`,
    );
  }
  if (
    !Number.isInteger(musicLengthMs) ||
    musicLengthMs < minMusicLengthMs ||
    musicLengthMs > maxMusicLengthMs
  ) {
    throw new Error(
      `--length-ms must be an integer from ${minMusicLengthMs} to ${maxMusicLengthMs}`,
    );
  }
  if (!modelId.trim()) {
    throw new Error('--model must not be empty');
  }
  return {
    modelId: modelId.trim(),
    prompt: trimmed,
    musicLengthMs,
    forceInstrumental: true,
    outputFormat,
  };
}

function canonicalRequest(request: MusicRequest) {
  return JSON.stringify({
    modelId: request.modelId,
    prompt: request.prompt,
    musicLengthMs: request.musicLengthMs,
    forceInstrumental: request.forceInstrumental,
    outputFormat: request.outputFormat,
  });
}

function isMusicRequest(value: unknown): value is MusicRequest {
  const candidate = value as Partial<MusicRequest> | undefined;
  return (
    typeof candidate === 'object' &&
    candidate !== null &&
    typeof candidate.modelId === 'string' &&
    typeof candidate.prompt === 'string' &&
    typeof candidate.musicLengthMs === 'number' &&
    candidate.forceInstrumental === true &&
    typeof candidate.outputFormat === 'string'
  );
}

/** A saved generation is reused only when both files exist and it was made for exactly this request. */
export function decideMusic({
  fresh,
  saved,
  hasAudio,
  hasLicence,
  request,
}: {
  fresh: boolean;
  saved: MusicRequest | undefined;
  hasAudio: boolean;
  hasLicence: boolean;
  request: MusicRequest;
}): 'reuse' | 'new' {
  if (fresh || !saved || !hasAudio || !hasLicence) {
    return 'new';
  }
  return canonicalRequest(saved) === canonicalRequest(request)
    ? 'reuse'
    : 'new';
}

export type MusicGenerateOptions = {
  prompt: string;
  musicLengthMs: number;
  outDirectory: string;
  modelId?: string;
  fresh?: boolean;
};

export type MusicGenerateResult = {
  audioPath: string;
  licencePath: string;
  songId: string | null;
  musicLengthMs: number;
  receivedMs: number;
  generation: 'new' | 'reused';
  planTier: string;
};

async function readJsonIfPresent(filePath: string) {
  try {
    return JSON.parse(await readFile(filePath, 'utf8')) as unknown;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return undefined;
    }
    throw new Error(
      `Could not read ${filePath}: a saved generation is damaged`,
      {
        cause: error,
      },
    );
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

/** The saved licence record when it is usable and covers the saved audio file. */
async function readSavedLicence(audioPath: string, licencePath: string) {
  try {
    const record = await readMusicLicenceFile(licencePath);
    return record.sha256 === (await sha256OfFile(audioPath)) &&
      record.elevenlabs
      ? record
      : undefined;
  } catch {
    return undefined;
  }
}

/** The saved record was made for this request, whatever request.json says. */
function licenceCoversRequest(record: MusicLicence, request: MusicRequest) {
  const generation = record.elevenlabs;
  return (
    generation !== undefined &&
    generation.prompt === request.prompt &&
    generation.musicLengthMs === request.musicLengthMs &&
    generation.modelId === request.modelId
  );
}

function describeTitle(prompt: string) {
  const oneLine = prompt.replace(/\s+/gu, ' ').trim();
  const clipped =
    oneLine.length > 120 ? `${oneLine.slice(0, 117).trimEnd()}...` : oneLine;
  return `Generated music: ${clipped}`;
}

/**
 * Reuse a saved generation, or pay for a new one. The output folder is locked
 * for the whole run. Order of a new one: refuse a free plan, compose, write the
 * audio, licence and request into staging, then publish request.json last.
 */
export async function generateMusic(
  options: MusicGenerateOptions,
  {
    createClient,
    now = () => new Date(),
  }: { createClient: () => ElevenLabsClient; now?: () => Date },
): Promise<MusicGenerateResult> {
  const request = buildMusicRequest(options);
  const outDirectory = path.resolve(options.outDirectory);
  await mkdir(outDirectory, { recursive: true, mode: 0o700 });
  return withMusicDirectoryLock(outDirectory, () =>
    generateMusicLocked(request, outDirectory, {
      fresh: options.fresh ?? false,
      createClient,
      now,
    }),
  );
}

async function generateMusicLocked(
  request: MusicRequest,
  outDirectory: string,
  {
    fresh,
    createClient,
    now,
  }: {
    fresh: boolean;
    createClient: () => ElevenLabsClient;
    now: () => Date;
  },
): Promise<MusicGenerateResult> {
  const audioPath = path.join(outDirectory, 'music.mp3');
  const licencePath = musicLicencePathFor(audioPath);
  const requestPath = path.join(outDirectory, 'request.json');

  // Local shape failures must not trigger a paid replacement or block reading
  // on an unsuitable cache marker. Publication checks the same shape again.
  const destinations = [audioPath, licencePath, requestPath];
  for (const target of destinations) await hasReplaceableMusicTarget(target);

  const saved = await readJsonIfPresent(requestPath);
  const hasAudio = await exists(audioPath);
  const savedLicence =
    hasAudio && (await exists(licencePath))
      ? await readSavedLicence(audioPath, licencePath)
      : undefined;
  const decision = decideMusic({
    fresh,
    saved: isMusicRequest(saved) ? saved : undefined,
    hasAudio,
    hasLicence:
      savedLicence !== undefined && licenceCoversRequest(savedLicence, request),
    request,
  });
  if (decision === 'reuse' && savedLicence?.elevenlabs) {
    return {
      audioPath,
      licencePath,
      songId: savedLicence.elevenlabs.songId,
      musicLengthMs: request.musicLengthMs,
      receivedMs: 0,
      generation: 'reused',
      planTier: savedLicence.elevenlabs.planTier,
    };
  }

  const client = createClient();
  const subscription = await client.getSubscription();
  const planTier = subscription.tier?.trim();
  if (!planTier) {
    throw new Error(
      "ElevenLabs did not report this account's plan, so the music licence cannot be recorded. Check the plan, then try again.",
    );
  }
  if (planTier.toLowerCase() === 'free') {
    throw new Error(
      `ElevenLabs Music needs a paid plan and this account is on the free plan. Nothing was generated. Terms: ${elevenLabsMusicTermsUrl}`,
    );
  }

  const startedAt = Date.now();
  const composed = await client.composeMusic({
    prompt: request.prompt,
    musicLengthMs: request.musicLengthMs,
    modelId: request.modelId,
    outputFormat: request.outputFormat,
  });
  const receivedMs = Date.now() - startedAt;
  if (composed.audio.length === 0) {
    throw new Error('ElevenLabs returned an empty music file');
  }

  const record: MusicLicence = {
    schemaVersion: 1,
    kind: 'music-licence',
    sha256: createHash('sha256').update(composed.audio).digest('hex'),
    source: 'elevenlabs',
    licence: 'elevenlabs-paid-plan',
    licenceUrl: elevenLabsMusicTermsUrl,
    title: describeTitle(request.prompt),
    obtainedAt: now().toISOString(),
    elevenlabs: {
      modelId: request.modelId,
      songId: composed.songId,
      prompt: request.prompt,
      musicLengthMs: request.musicLengthMs,
      forceInstrumental: true,
      planTier,
    },
  };
  const files = destinations.map((file) => path.basename(file));
  return publishMusicFiles(outDirectory, true, async (stage) => {
    await writeFile(
      path.join(stage, path.basename(audioPath)),
      composed.audio,
      { mode: 0o600 },
    );
    // force renames instead of hard-linking, which some filesystems refuse. The
    // stage is new and private, so there is nothing to overwrite.
    await writeMusicLicenceFile(
      path.join(stage, path.basename(licencePath)),
      record,
      { force: true },
    );
    // Publish the cache marker after both of the files it describes.
    await writeFile(
      path.join(stage, path.basename(requestPath)),
      `${JSON.stringify(request, null, 2)}\n`,
      {
        mode: 0o600,
      },
    );
    return {
      files,
      result: {
        audioPath,
        licencePath,
        songId: composed.songId,
        musicLengthMs: request.musicLengthMs,
        receivedMs,
        generation: 'new',
        planTier,
      },
    };
  });
}
