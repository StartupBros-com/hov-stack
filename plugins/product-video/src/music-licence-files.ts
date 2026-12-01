import { randomUUID } from 'node:crypto';
import {
  chmod,
  link,
  lstat,
  readFile,
  rename,
  unlink,
  writeFile,
} from 'node:fs/promises';
import path from 'node:path';

import {
  getMusicLicenceProblems,
  type MusicLicence,
  parseMusicLicence,
} from './music-licence';
import { assertSingleLinkRegularFile } from './narrated-files';
import { getRecordedFileSha256 } from './recorded-files';

export function musicLicencePathFor(audioPath: string): string {
  const parsed = path.parse(audioPath);
  return path.join(parsed.dir, `${parsed.name}.licence.json`);
}

export async function readMusicLicenceFile(
  filePath: string,
): Promise<MusicLicence> {
  await assertSingleLinkRegularFile(filePath);
  let raw: unknown;
  try {
    raw = JSON.parse(await readFile(filePath, 'utf8'));
  } catch {
    throw new Error(`Music licence file is not valid JSON: ${filePath}`);
  }
  const record = parseMusicLicence(raw, `Music licence ${filePath}`);
  const problems = getMusicLicenceProblems(record);
  if (problems.length > 0) {
    throw new Error(
      `Music licence ${filePath} is not usable: ${problems.join('; ')}`,
    );
  }
  return record;
}

function refuseOverwrite(filePath: string) {
  return new Error(
    `Refusing to overwrite ${filePath}; pass force to replace it`,
  );
}

export async function writeMusicLicenceFile(
  filePath: string,
  record: MusicLicence,
  options: { force?: boolean } = {},
): Promise<void> {
  const parsed = parseMusicLicence(record);
  const problems = getMusicLicenceProblems(parsed);
  if (problems.length > 0) {
    throw new Error(`Music licence is not usable: ${problems.join('; ')}`);
  }
  if (!options.force && (await lstat(filePath).catch(() => null))) {
    throw refuseOverwrite(filePath);
  }
  const temporaryPath = path.join(
    path.dirname(filePath),
    `.${path.basename(filePath)}.${randomUUID()}.tmp`,
  );
  await writeFile(temporaryPath, `${JSON.stringify(parsed, null, 2)}\n`, {
    flag: 'wx',
    mode: 0o644,
  });
  try {
    await chmod(temporaryPath, 0o644);
    if (options.force) {
      await rename(temporaryPath, filePath);
    } else {
      // link() fails if the target appeared meanwhile, so there is no race.
      try {
        await link(temporaryPath, filePath);
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'EEXIST') {
          throw refuseOverwrite(filePath);
        }
        throw error;
      }
      await unlink(temporaryPath);
    }
  } catch (error) {
    await unlink(temporaryPath).catch(() => undefined);
    throw error;
  }
}

/** sha256 of a single-link regular file, streamed. */
export function sha256OfFile(filePath: string): Promise<string> {
  return getRecordedFileSha256(filePath);
}
