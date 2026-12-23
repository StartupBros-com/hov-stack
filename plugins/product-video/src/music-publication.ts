import { constants } from 'node:fs';
import {
  copyFile,
  link,
  lstat,
  mkdtemp,
  open,
  rename,
  rm,
  unlink,
} from 'node:fs/promises';
import path from 'node:path';

// Cleanup happens after outcome is known; don't mask a failure or turn an
// already committed publication into an apparent failure that invites a retry.
async function cleanup(pathToRemove: string, recursive = false) {
  try {
    await rm(pathToRemove, { force: true, recursive });
  } catch (error) {
    process.emitWarning(`Could not clean up ${pathToRemove}: ${String(error)}`);
  }
}

// Keep the existing lock name for compatibility with running generators.
export async function withMusicDirectoryLock<T>(
  outDirectory: string,
  run: () => Promise<T>,
): Promise<T> {
  const lockPath = path.join(outDirectory, '.music-generate.lock');
  const handle = await open(lockPath, 'wx', 0o600).catch(
    (error: NodeJS.ErrnoException) => {
      if (error.code !== 'EEXIST') throw error;
      throw new Error(
        `Another music operation is writing to ${outDirectory}. Wait for it to finish; if none is running, delete ${lockPath} and try again.`,
        { cause: error },
      );
    },
  );
  try {
    await handle.close();
    return await run();
  } finally {
    await cleanup(lockPath);
  }
}

/** A missing target or an existing single-link regular file can be replaced. */
export async function hasReplaceableMusicTarget(
  target: string,
): Promise<boolean> {
  const stat = await lstat(target).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') throw error;
    return undefined;
  });
  if (!stat) return false;
  if (!stat.isFile() || stat.nlink !== 1) {
    throw new Error(
      `Refusing to replace a non-single-link regular file: ${target}`,
    );
  }
  return true;
}

/**
 * Stage a complete set in the destination filesystem, then publish in order.
 * Callers hold the output-directory lock. Undo handled publication errors
 * without touching names we didn't publish.
 * This is not a multi-file atomic commit against process or machine crashes.
 */
export async function publishMusicFiles<T>(
  outDirectory: string,
  force: boolean,
  prepare: (stage: string) => Promise<{ files: string[]; result: T }>,
): Promise<T> {
  const stage = await mkdtemp(path.join(outDirectory, '.music-stage-'));
  let keepStage = false;
  try {
    const { files, result } = await prepare(stage);
    const entries = files.map((name, index) => ({
      staged: path.join(stage, name),
      target: path.join(outDirectory, name),
      backup: path.join(stage, `.previous-${index}`),
      existed: false,
    }));
    if (force) {
      for (const entry of entries) {
        if (!(await hasReplaceableMusicTarget(entry.target))) continue;
        await copyFile(entry.target, entry.backup, constants.COPYFILE_EXCL);
        entry.existed = true;
      }
    }
    const installed: typeof entries = [];
    try {
      for (const entry of entries) {
        if (force) {
          await rename(entry.staged, entry.target);
        } else {
          try {
            await link(entry.staged, entry.target);
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code === 'EEXIST') {
              throw new Error(
                `Refusing to overwrite ${entry.target}; pass --force to replace it`,
                { cause: error },
              );
            }
            throw error;
          }
        }
        installed.push(entry);
        if (!force) await unlink(entry.staged);
      }
    } catch (error) {
      const rollbackErrors: unknown[] = [];
      for (const entry of installed.reverse()) {
        try {
          if (entry.existed) await rename(entry.backup, entry.target);
          else await unlink(entry.target);
        } catch (rollbackError) {
          rollbackErrors.push(rollbackError);
        }
      }
      if (rollbackErrors.length > 0) {
        keepStage = true;
        throw new AggregateError(
          [error, ...rollbackErrors],
          `Music publication could not be rolled back completely; staging and remaining backups kept in ${stage}`,
          { cause: error },
        );
      }
      throw error;
    }
    return result;
  } finally {
    if (!keepStage) await cleanup(stage, true);
  }
}
