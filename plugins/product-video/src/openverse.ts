import { z } from 'zod';

/**
 * Anonymous Openverse client for the audio index. One search per call and one
 * track per download: Openverse's terms forbid scraping and bulk download.
 */

export const defaultOpenverseBaseUrl = 'https://api.openverse.org';
export const openverseUserAgent =
  'product-video (+https://github.com/StartupBros-com/hov-stack)';
/** Openverse `license` query values we ask for. Re-checked on every result. */
export const openverseLicenceQuery = 'cc0,pdm,by';
export const openverseMaxPageSize = 20;
export const openverseMaxDownloadBytes = 60 * 1024 * 1024;

/**
 * Audio sources serve `audio/*`, except Wikimedia, which serves Ogg files as
 * `application/ogg`. ffprobe checks for an audio stream after the download.
 */
export function isAudioContentType(contentType: string) {
  return contentType.startsWith('audio/') || contentType === 'application/ogg';
}

export type OpenverseMusicLicence = {
  licence: 'cc0' | 'pdm' | 'cc-by';
  licenceVersion: string | undefined;
};

/** cc0, pdm and by (any version) pass; every other Openverse licence is refused. */
export function mapOpenverseLicence(
  license: string | null | undefined,
  version: string | null | undefined,
): OpenverseMusicLicence | null {
  const cleanVersion = version?.trim() || undefined;
  switch (license?.trim().toLowerCase()) {
    case 'cc0':
      return { licence: 'cc0', licenceVersion: cleanVersion };
    case 'pdm':
      return { licence: 'pdm', licenceVersion: cleanVersion };
    case 'by':
      return { licence: 'cc-by', licenceVersion: cleanVersion };
    default:
      return null;
  }
}

const nullableString = z.string().nullish();

export const openverseAudioSchema = z.object({
  id: z.string().min(1),
  title: nullableString,
  creator: nullableString,
  creator_url: nullableString,
  license: nullableString,
  license_version: nullableString,
  license_url: nullableString,
  foreign_landing_url: nullableString,
  url: nullableString,
  filetype: nullableString,
  filesize: z.union([z.number(), z.string()]).nullish(),
  duration: z.number().nullish(),
  category: nullableString,
  attribution: nullableString,
  source: nullableString,
  provider: nullableString,
});

export type OpenverseAudio = z.output<typeof openverseAudioSchema>;

const searchResponseSchema = z.object({
  results: z.array(z.unknown()),
});

export type OpenverseDownload = {
  bytes: Buffer;
  contentType: string;
  finalUrl: string;
};

export type OpenverseClient = {
  search(options: { query: string; limit: number }): Promise<OpenverseAudio[]>;
  getDetail(id: string): Promise<OpenverseAudio>;
  download(url: string, maxBytes?: number): Promise<OpenverseDownload>;
};

export function createOpenverseClient({
  baseUrl = defaultOpenverseBaseUrl,
  fetch: fetchImplementation = globalThis.fetch,
}: {
  baseUrl?: string;
  fetch?: typeof globalThis.fetch;
} = {}): OpenverseClient {
  async function getJson(url: URL) {
    const response = await fetchImplementation(url, {
      headers: { accept: 'application/json', 'user-agent': openverseUserAgent },
      signal: AbortSignal.timeout(30_000),
    });
    if (!response.ok) {
      throw new Error(`Openverse request failed with HTTP ${response.status}`);
    }
    return (await response.json()) as unknown;
  }

  return {
    async search({ query, limit }) {
      if (
        !Number.isInteger(limit) ||
        limit < 1 ||
        limit > openverseMaxPageSize
      ) {
        throw new Error(
          `Openverse limit must be an integer from 1 to ${openverseMaxPageSize}`,
        );
      }
      const url = new URL('/v1/audio/', baseUrl);
      url.searchParams.set('q', query);
      url.searchParams.set('license', openverseLicenceQuery);
      url.searchParams.set('category', 'music');
      url.searchParams.set('mature', 'false');
      url.searchParams.set('page_size', String(limit));
      const body = searchResponseSchema.parse(await getJson(url));
      const results: OpenverseAudio[] = [];
      for (const item of body.results) {
        const parsed = openverseAudioSchema.safeParse(item);
        if (parsed.success) {
          results.push(parsed.data);
        }
      }
      return results;
    },

    async getDetail(id) {
      const url = new URL(`/v1/audio/${encodeURIComponent(id)}/`, baseUrl);
      return openverseAudioSchema.parse(await getJson(url));
    },

    async download(url, maxBytes = openverseMaxDownloadBytes) {
      if (new URL(url).protocol !== 'https:') {
        throw new Error('Openverse audio must be downloaded over https');
      }
      const response = await fetchImplementation(url, {
        headers: { 'user-agent': openverseUserAgent },
        signal: AbortSignal.timeout(120_000),
      });
      // fetch follows redirects; the bytes must still have come over https.
      if (response.url && new URL(response.url).protocol !== 'https:') {
        await response.body?.cancel();
        throw new Error('Openverse audio redirected away from https');
      }
      if (!response.ok) {
        throw new Error(`Audio download failed with HTTP ${response.status}`);
      }
      const contentType = (response.headers.get('content-type') ?? '')
        .split(';')[0]!
        .trim()
        .toLowerCase();
      if (!isAudioContentType(contentType)) {
        throw new Error(
          `Audio download is not audio (content type ${contentType || 'missing'})`,
        );
      }
      const declared = Number(response.headers.get('content-length'));
      if (Number.isFinite(declared) && declared > maxBytes) {
        throw new Error(
          `Audio download is larger than the ${maxBytes} byte cap`,
        );
      }
      if (!response.body) {
        throw new Error('Audio download had no body');
      }
      const chunks: Buffer[] = [];
      let total = 0;
      const reader = response.body.getReader();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        total += value.byteLength;
        if (total > maxBytes) {
          await reader.cancel();
          throw new Error(
            `Audio download is larger than the ${maxBytes} byte cap`,
          );
        }
        chunks.push(Buffer.from(value));
      }
      return {
        bytes: Buffer.concat(chunks),
        contentType,
        finalUrl: response.url || url,
      };
    },
  };
}

export type MusicSearchResult = {
  id: string;
  title: string;
  creator: string | null;
  licence: 'cc0' | 'pdm' | 'cc-by';
  licenceVersion: string | null;
  durationMs: number;
  source: string;
  landingUrl: string | null;
  creditRequired: boolean;
};

export async function searchOpenverseMusic(
  client: Pick<OpenverseClient, 'search'>,
  {
    query,
    minSeconds,
    maxSeconds,
    limit = openverseMaxPageSize,
  }: {
    query: string;
    minSeconds?: number;
    maxSeconds?: number;
    limit?: number;
  },
): Promise<MusicSearchResult[]> {
  if (!query.trim()) {
    throw new Error('A search query is required');
  }
  const results = await client.search({ query: query.trim(), limit });
  const kept: MusicSearchResult[] = [];
  for (const item of results) {
    const licence = mapOpenverseLicence(item.license, item.license_version);
    if (!licence || typeof item.duration !== 'number' || item.duration <= 0) {
      continue;
    }
    if (minSeconds !== undefined && item.duration < minSeconds * 1_000) {
      continue;
    }
    if (maxSeconds !== undefined && item.duration > maxSeconds * 1_000) {
      continue;
    }
    kept.push({
      id: item.id,
      title: item.title?.trim() || '(untitled)',
      creator: item.creator?.trim() || null,
      licence: licence.licence,
      licenceVersion: licence.licenceVersion ?? null,
      durationMs: Math.round(item.duration),
      source: item.source ?? item.provider ?? 'unknown',
      landingUrl: item.foreign_landing_url ?? null,
      creditRequired: licence.licence === 'cc-by',
    });
  }
  return kept;
}
