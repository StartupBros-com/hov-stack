import { chmod, lstat, mkdir, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { runCommand } from './command';
import { musicLicenceEditNote, type MusicLicence } from './music-licence';
import { sha256OfFile, writeMusicLicenceFile } from './music-licence-files';
import { publishMusicFiles, withMusicDirectoryLock } from './music-publication';
import { probeLocalMedia } from './narrated-media';
import {
  mapOpenverseLicence,
  openverseMaxDownloadBytes,
  type OpenverseClient,
} from './openverse';

const keptExtensions = ['mp3', 'wav', 'm4a'] as const;
const idPattern = /^[A-Za-z0-9._-]{1,100}$/;
const maxAttributionLength = 1_000;
const minimumCreditTitleLength = 20;

const contentTypeExtensions: Record<string, string> = {
  'audio/mpeg': 'mp3',
  'audio/mp3': 'mp3',
  'audio/wav': 'wav',
  'audio/x-wav': 'wav',
  'audio/wave': 'wav',
  'audio/mp4': 'm4a',
  'audio/x-m4a': 'm4a',
  'audio/m4a': 'm4a',
  'audio/aac': 'm4a',
  'audio/ogg': 'ogg',
  'audio/vorbis': 'ogg',
  'audio/flac': 'flac',
  'audio/x-flac': 'flac',
  'application/ogg': 'ogg',
};

/** Openverse `filetype` values that are not file extensions (Jamendo reports `mp32`). */
const filetypeAliases: Record<string, string> = {
  mpeg: 'mp3',
  mp32: 'mp3',
  oga: 'ogg',
  ogx: 'ogg',
};

function licenceUrlFor(licence: 'cc0' | 'pdm' | 'cc-by', version?: string) {
  if (licence === 'cc0') {
    return 'https://creativecommons.org/publicdomain/zero/1.0/';
  }
  if (licence === 'pdm') {
    return 'https://creativecommons.org/publicdomain/mark/1.0/';
  }
  return `https://creativecommons.org/licenses/by/${version ?? '4.0'}/`;
}

function isHttps(value: string | null | undefined): value is string {
  if (!value) {
    return false;
  }
  try {
    return new URL(value).protocol === 'https:';
  } catch {
    return false;
  }
}

function detectExtension(
  filetype: string | null | undefined,
  contentType: string,
  url: string,
) {
  // The served content type describes the bytes; Openverse's filetype is
  // catalogue metadata and sometimes not an extension at all.
  const fromContentType = contentTypeExtensions[contentType];
  if (fromContentType) {
    return fromContentType;
  }
  const fromType = filetype?.trim().toLowerCase().replace(/^\./, '');
  if (fromType && /^[a-z0-9]{2,5}$/.test(fromType)) {
    return filetypeAliases[fromType] ?? fromType;
  }
  const fromUrl = path.extname(new URL(url).pathname).slice(1).toLowerCase();
  return /^[a-z0-9]{2,5}$/.test(fromUrl) ? fromUrl : 'bin';
}

async function exists(filePath: string) {
  return (await lstat(filePath).catch(() => null)) !== null;
}

export type FetchMusicOptions = {
  id: string;
  outDirectory: string;
  force?: boolean;
};

export type FetchMusicResult = {
  audioPath: string;
  licencePath: string;
  licence: MusicLicence['licence'];
  title: string;
  durationMs: number;
  transcodedFrom: string | null;
};

export async function fetchOpenverseMusic(
  options: FetchMusicOptions,
  dependencies: {
    client: Pick<OpenverseClient, 'getDetail' | 'download'>;
    now?: () => Date;
    maxBytes?: number;
  },
): Promise<FetchMusicResult> {
  const { id, outDirectory, force = false } = options;
  if (!idPattern.test(id)) {
    throw new Error('--id must be an Openverse audio id');
  }
  const { client, now = () => new Date(), maxBytes } = dependencies;
  const detail = await client.getDetail(id);
  if (detail.id !== id) {
    throw new Error('Openverse returned a different track than requested');
  }
  const mapped = mapOpenverseLicence(detail.license, detail.license_version);
  if (!mapped) {
    throw new Error(
      `Openverse track ${id} has licence ${detail.license ?? 'unknown'}${detail.license_version ? ` ${detail.license_version}` : ''}; only CC0, public domain and CC BY are allowed for a video soundtrack`,
    );
  }
  const { url, foreign_landing_url: sourceUrl } = detail;
  if (!isHttps(url)) {
    throw new Error(`Openverse track ${id} has no https audio url`);
  }
  if (!isHttps(sourceUrl)) {
    throw new Error(`Openverse track ${id} has no https source page`);
  }
  const creator = detail.creator?.trim() || undefined;
  if (mapped.licence === 'cc-by' && !creator) {
    throw new Error(`Openverse track ${id} is CC BY but names no creator`);
  }
  const title = (detail.title?.trim() || `Openverse ${id}`).slice(0, 200);
  const licenceUrl = isHttps(detail.license_url)
    ? detail.license_url
    : licenceUrlFor(mapped.licence, mapped.licenceVersion);
  const licenceLabel =
    mapped.licence === 'cc-by'
      ? `CC BY ${mapped.licenceVersion ?? ''}`.trim()
      : mapped.licence === 'cc0'
        ? 'CC0'
        : 'Public Domain Mark';
  const composeAttribution = (shownTitle: string) =>
    `"${shownTitle}"${creator ? ` by ${creator}` : ''} is licensed under ${licenceLabel}. Source: ${sourceUrl}`;
  const attributionRoom =
    maxAttributionLength - musicLicenceEditNote.length - 1;
  let baseAttribution = detail.attribution?.trim() || composeAttribution(title);
  if (baseAttribution.length > attributionRoom) {
    // Too long to keep whole: rebuild it with a shortened title, so the
    // creator, licence and source always survive in the credit line.
    const titleRoom = attributionRoom - composeAttribution('').length;
    if (titleRoom < minimumCreditTitleLength) {
      throw new Error(
        `Openverse track ${id}: its creator and source page alone are too long for a credit line of ${maxAttributionLength} characters; pick another track`,
      );
    }
    baseAttribution = composeAttribution(
      title.length <= titleRoom ? title : `${title.slice(0, titleRoom - 1)}…`,
    );
  }
  const attribution = `${baseAttribution} ${musicLicenceEditNote}`;

  const resolvedDirectory = path.resolve(outDirectory);
  await mkdir(resolvedDirectory, { recursive: true });
  const licencePath = path.join(resolvedDirectory, 'music.licence.json');

  return withMusicDirectoryLock(resolvedDirectory, async () => {
    // Refuse early, before spending a download.
    if (!force) {
      for (const candidate of [
        licencePath,
        ...keptExtensions.map((extension) =>
          path.join(resolvedDirectory, `music.${extension}`),
        ),
      ]) {
        if (await exists(candidate)) {
          throw new Error(
            `Refusing to overwrite ${candidate}; pass --force to replace it`,
          );
        }
      }
    }
    return publishMusicFiles(resolvedDirectory, force, async (stage) => {
      const downloadPath = path.join(stage, 'download');
      const download = await client.download(
        url,
        maxBytes ?? openverseMaxDownloadBytes,
      );
      await writeFile(downloadPath, download.bytes, { mode: 0o600 });
      const extension = detectExtension(
        detail.filetype,
        download.contentType,
        url,
      );
      const typedPath = path.join(stage, `probe.${extension}`);
      await rename(downloadPath, typedPath);
      const probed = probeLocalMedia(typedPath);
      if (!probed.audio) {
        throw new Error('The downloaded file has no audio stream');
      }

      let finalExtension = extension;
      let stagedPath = typedPath;
      let durationMs = probed.durationMs;
      let transcodedFrom: string | undefined;
      if (!(keptExtensions as readonly string[]).includes(extension)) {
        finalExtension = 'wav';
        transcodedFrom = extension;
        stagedPath = path.join(stage, 'transcoded.wav');
        runCommand(
          'ffmpeg',
          [
            '-v',
            'error',
            '-y',
            '-i',
            typedPath,
            '-vn',
            '-ar',
            '48000',
            '-ac',
            '2',
            '-c:a',
            'pcm_s16le',
            stagedPath,
          ],
          300_000,
        );
        const transcoded = probeLocalMedia(stagedPath);
        if (!transcoded.audio) {
          throw new Error('The transcoded file has no audio stream');
        }
        durationMs = transcoded.durationMs;
      }

      const audioName = `music.${finalExtension}`;
      await chmod(stagedPath, 0o600);
      const sha256 = await sha256OfFile(stagedPath);
      const record: MusicLicence = {
        schemaVersion: 1,
        kind: 'music-licence',
        sha256,
        source: 'openverse',
        licence: mapped.licence,
        ...(mapped.licenceVersion
          ? { licenceVersion: mapped.licenceVersion }
          : {}),
        licenceUrl,
        title,
        ...(creator ? { creator: creator.slice(0, 200) } : {}),
        sourceUrl,
        attribution,
        obtainedAt: now().toISOString(),
        openverse: {
          id: detail.id,
          provider: detail.provider ?? detail.source ?? 'unknown',
          source: detail.source ?? detail.provider ?? 'unknown',
          ...(transcodedFrom ? { transcodedFrom } : {}),
        },
      };
      const licenceName = path.basename(licencePath);
      // force renames instead of hard-linking, which some filesystems refuse.
      await writeMusicLicenceFile(path.join(stage, licenceName), record, {
        force: true,
      });
      await rename(stagedPath, path.join(stage, audioName));
      return {
        files: [audioName, licenceName],
        result: {
          audioPath: path.join(resolvedDirectory, audioName),
          licencePath,
          licence: mapped.licence,
          title,
          durationMs,
          transcodedFrom: transcodedFrom ?? null,
        },
      };
    });
  });
}
