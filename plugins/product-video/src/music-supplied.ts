import path from 'node:path';

import { type MusicLicence } from './music-licence';
import {
  musicLicencePathFor,
  sha256OfFile,
  writeMusicLicenceFile,
} from './music-licence-files';
import { assertSingleLinkRegularFile } from './narrated-files';
import { probeLocalMedia } from './narrated-media';

export type SuppliedMusicOptions = {
  file: string;
  statement: string;
  title?: string;
  creator?: string;
  attribution?: string;
  licenceUrl?: string;
  force?: boolean;
};

export type SuppliedMusicResult = {
  audioPath: string;
  licencePath: string;
  sha256: string;
  durationMs: number;
};

/** Records a licence file beside a track the operator handed over. */
export async function recordSuppliedMusic(
  options: SuppliedMusicOptions,
  dependencies: { now?: () => Date } = {},
): Promise<SuppliedMusicResult> {
  const { now = () => new Date() } = dependencies;
  const audioPath = path.resolve(options.file);
  await assertSingleLinkRegularFile(audioPath);
  let probed;
  try {
    probed = probeLocalMedia(audioPath);
  } catch (error) {
    throw new Error(
      `${audioPath} is not readable audio: ${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  }
  if (!probed.audio) {
    throw new Error(`${audioPath} has no audio stream`);
  }
  const sha256 = await sha256OfFile(audioPath);
  const record: MusicLicence = {
    schemaVersion: 1,
    kind: 'music-licence',
    sha256,
    source: 'supplied',
    licence: 'supplied',
    ...(options.licenceUrl ? { licenceUrl: options.licenceUrl } : {}),
    title: options.title?.trim() || path.parse(audioPath).name,
    ...(options.creator?.trim() ? { creator: options.creator.trim() } : {}),
    ...(options.attribution?.trim()
      ? { attribution: options.attribution.trim() }
      : {}),
    obtainedAt: now().toISOString(),
    statement: options.statement.trim(),
  };
  const licencePath = musicLicencePathFor(audioPath);
  await writeMusicLicenceFile(licencePath, record, { force: options.force });
  return { audioPath, licencePath, sha256, durationMs: probed.durationMs };
}
