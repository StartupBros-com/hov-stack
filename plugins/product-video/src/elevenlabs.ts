import { z } from 'zod';

/**
 * The one ElevenLabs client. The key travels only in the `xi-api-key` header;
 * it never appears in a URL, an error, a log line or a returned value.
 */

export const defaultElevenLabsBaseUrl = 'https://api.elevenlabs.io';
export const defaultOutputFormat = 'mp3_44100_192';
export const defaultNarrationModel = 'eleven_v4';
export const defaultMusicModel = 'music_v2_5';

const missingKeyMessage =
  'ELEVENLABS_API_KEY is required for narration and music. product-video narrates only with ElevenLabs and never falls back to an operating-system voice.';

export function loadApiKeyFromEnv(
  environment: Readonly<Record<string, string | undefined>> = process.env,
) {
  const key = environment.ELEVENLABS_API_KEY?.trim();
  if (!key) {
    throw new Error(missingKeyMessage);
  }
  return key;
}

const alignmentSchema = z.object({
  characters: z.array(z.string()),
  character_start_times_seconds: z.array(z.number()),
  character_end_times_seconds: z.array(z.number()),
});

export type Alignment = z.output<typeof alignmentSchema>;

const timestampResponseSchema = z.object({
  audio_base64: z.string().min(1),
  alignment: alignmentSchema,
});

const subscriptionSchema = z.object({
  tier: z.string().nullish(),
  character_count: z.number(),
  character_limit: z.number(),
  next_character_count_reset_unix: z.number().nullish(),
});

export type ElevenLabsSubscription = z.output<typeof subscriptionSchema>;

const modelSchema = z.object({
  model_id: z.string(),
  name: z.string().nullish(),
  can_do_text_to_speech: z.boolean().nullish(),
  maximum_text_length_per_request: z.number().nullish(),
  max_characters_request_subscribed_user: z.number().nullish(),
  model_rates: z
    .object({ character_cost_multiplier: z.number().nullish() })
    .nullish(),
});

export type ElevenLabsModel = z.output<typeof modelSchema>;

const voiceSchema = z.object({
  voice_id: z.string(),
  name: z.string().nullish(),
  category: z.string().nullish(),
  labels: z.record(z.string(), z.string().nullish()).nullish(),
  created_at_unix: z.number().nullish(),
  fine_tuning: z
    .object({ state: z.record(z.string(), z.string().nullish()).nullish() })
    .nullish(),
  is_owner: z.boolean().nullish(),
});

export type ElevenLabsVoice = z.output<typeof voiceSchema>;

const voicePageSchema = z.object({
  voices: z.array(voiceSchema),
  has_more: z.boolean().nullish(),
  next_page_token: z.string().nullish(),
});

export type TimestampedRead = {
  audio: Buffer;
  alignment: Alignment;
  charactersCharged: number | null;
};

export type ComposedMusic = {
  audio: Buffer;
  songId: string | null;
};

const musicRefusalStatuses = new Set(['bad_prompt', 'bad_composition_plan']);

/** The provider's refusal of a prompt, with the prompt it suggests instead; null for any other body. */
function parseMusicRefusal(bodyText: string, secret: string) {
  let parsed: unknown;
  try {
    parsed = JSON.parse(bodyText);
  } catch {
    return null;
  }
  const detail = (parsed as { detail?: unknown } | null)?.detail as
    | { status?: unknown; message?: unknown; data?: Record<string, unknown> }
    | undefined;
  if (
    typeof detail !== 'object' ||
    detail === null ||
    typeof detail.status !== 'string' ||
    !musicRefusalStatuses.has(detail.status)
  ) {
    return null;
  }
  const suggestion =
    detail.data?.prompt_suggestion ?? detail.data?.composition_plan_suggestion;
  const clean = (value: unknown) =>
    typeof value === 'string'
      ? value.replaceAll(secret, '[redacted]').slice(0, 1_000)
      : null;
  return {
    status: detail.status,
    message: clean(detail.message),
    suggestion:
      typeof suggestion === 'string'
        ? clean(suggestion)
        : suggestion === undefined || suggestion === null
          ? null
          : clean(JSON.stringify(suggestion)),
  };
}

export type ElevenLabsClient = ReturnType<typeof createElevenLabsClient>;

function parseCharacterHeader(headers: Headers) {
  for (const name of ['x-character-count', 'character-cost']) {
    const value = headers.get(name);
    if (value !== null && /^\d+$/u.test(value.trim())) {
      return Number(value.trim());
    }
  }
  return null;
}

export function createElevenLabsClient({
  apiKey,
  fetch: fetchImplementation = globalThis.fetch,
  baseUrl = defaultElevenLabsBaseUrl,
}: {
  apiKey: string;
  fetch?: typeof globalThis.fetch;
  baseUrl?: string;
}) {
  if (!apiKey) {
    throw new Error(missingKeyMessage);
  }

  async function request(
    method: 'GET' | 'POST',
    pathname: string,
    {
      query = '',
      body,
      accept,
      timeoutMs,
      onRefusal,
    }: {
      query?: string;
      body?: unknown;
      accept?: string;
      timeoutMs?: number;
      onRefusal?: (bodyText: string) => Error | null;
    } = {},
  ) {
    const headers: Record<string, string> = { 'xi-api-key': apiKey };
    if (body !== undefined) {
      headers['content-type'] = 'application/json';
    }
    if (accept) {
      headers.accept = accept;
    }
    const response = await fetchImplementation(
      `${baseUrl}${pathname}${query ? `?${query}` : ''}`,
      {
        method,
        headers,
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
        ...(timeoutMs === undefined
          ? {}
          : { signal: AbortSignal.timeout(timeoutMs) }),
      },
    );
    if (!response.ok) {
      const bodyText = await response.text();
      const refusal = onRefusal?.(bodyText);
      if (refusal) {
        throw refusal;
      }
      const detail = bodyText.replaceAll(apiKey, '[redacted]').slice(0, 300);
      throw new Error(
        `ElevenLabs ${pathname} returned ${response.status}: ${detail}`,
      );
    }
    return response;
  }

  function speechPath(voiceId: string) {
    return `/v1/text-to-speech/${encodeURIComponent(voiceId)}`;
  }

  return {
    async readWithTimestamps({
      voiceId,
      modelId,
      text,
      outputFormat = defaultOutputFormat,
    }: {
      voiceId: string;
      modelId: string;
      text: string;
      outputFormat?: string;
    }): Promise<TimestampedRead> {
      const response = await request(
        'POST',
        `${speechPath(voiceId)}/with-timestamps`,
        {
          query: `output_format=${encodeURIComponent(outputFormat)}`,
          body: { text, model_id: modelId },
        },
      );
      const parsed = timestampResponseSchema.safeParse(await response.json());
      if (!parsed.success) {
        throw new Error(
          `ElevenLabs ${speechPath(voiceId)}/with-timestamps returned an unreadable body: ${parsed.error.issues[0]?.message ?? 'unknown'}`,
        );
      }
      return {
        audio: Buffer.from(parsed.data.audio_base64, 'base64'),
        alignment: parsed.data.alignment,
        charactersCharged: parseCharacterHeader(response.headers),
      };
    },

    async synthesize({
      voiceId,
      modelId,
      text,
    }: {
      voiceId: string;
      modelId: string;
      text: string;
    }) {
      const response = await request('POST', speechPath(voiceId), {
        body: { text, model_id: modelId },
        accept: 'audio/mpeg',
      });
      return Buffer.from(await response.arrayBuffer());
    },

    /** One paid music generation. Never retried: a retry is a spend decision. */
    async composeMusic({
      prompt,
      musicLengthMs,
      modelId = defaultMusicModel,
      outputFormat = defaultOutputFormat,
    }: {
      prompt: string;
      musicLengthMs: number;
      modelId?: string;
      outputFormat?: string;
    }): Promise<ComposedMusic> {
      const response = await request('POST', '/v1/music', {
        query: `output_format=${encodeURIComponent(outputFormat)}`,
        body: {
          prompt,
          music_length_ms: musicLengthMs,
          model_id: modelId,
          force_instrumental: true,
        },
        accept: 'audio/mpeg',
        timeoutMs: 300_000,
        onRefusal: (bodyText) => {
          const refusal = parseMusicRefusal(bodyText, apiKey);
          if (!refusal) {
            return null;
          }
          return new Error(
            `ElevenLabs refused the music prompt (${refusal.status})${
              refusal.message ? `: ${refusal.message}` : ''
            }. Prompts must not name artists, bands, songs, albums, labels or lyrics.${
              refusal.suggestion
                ? ` Suggested prompt: ${refusal.suggestion}`
                : ''
            }`,
          );
        },
      });
      const songId = response.headers.get('song-id')?.trim() || null;
      return {
        audio: Buffer.from(await response.arrayBuffer()),
        songId,
      };
    },

    async getSubscription(): Promise<ElevenLabsSubscription> {
      const response = await request('GET', '/v1/user/subscription');
      return subscriptionSchema.parse(await response.json());
    },

    async listModels(): Promise<ElevenLabsModel[]> {
      const response = await request('GET', '/v1/models');
      return z.array(modelSchema).parse(await response.json());
    },

    async listVoices(): Promise<ElevenLabsVoice[]> {
      const voices: ElevenLabsVoice[] = [];
      let pageToken: string | null | undefined;
      // A bounded walk: a server that keeps answering has_more must not loop forever.
      for (let page = 0; page < 50; page += 1) {
        const query = `page_size=100${
          pageToken ? `&next_page_token=${encodeURIComponent(pageToken)}` : ''
        }`;
        const response = await request('GET', '/v2/voices', { query });
        const parsed = voicePageSchema.parse(await response.json());
        voices.push(...parsed.voices);
        if (!parsed.has_more || !parsed.next_page_token) {
          break;
        }
        pageToken = parsed.next_page_token;
      }
      return voices;
    },
  };
}

/**
 * The read is cut and captioned from these times, so a text that differs from
 * what the provider aligned, even by one character, would shift every cut.
 */
export function assertAlignmentMatches(text: string, alignment: Alignment) {
  const characters = alignment.characters;
  const starts = alignment.character_start_times_seconds;
  const ends = alignment.character_end_times_seconds;
  if (
    starts.length !== characters.length ||
    ends.length !== characters.length
  ) {
    throw new Error(
      `Alignment arrays differ in length: ${characters.length} characters, ${starts.length} start times, ${ends.length} end times`,
    );
  }
  const expected = Array.from(text);
  const limit = Math.min(expected.length, characters.length);
  for (let index = 0; index < limit; index += 1) {
    if (characters[index] !== expected[index]) {
      throw new Error(
        `Alignment does not match the text at character ${index}: expected ${JSON.stringify(expected[index])}, got ${JSON.stringify(characters[index])}`,
      );
    }
  }
  if (characters.join('') !== text || characters.length !== expected.length) {
    const index = limit;
    throw new Error(
      `Alignment does not match the text at character ${index}: the text has ${expected.length} characters, the alignment ${characters.length}`,
    );
  }
  let previousStart = -Infinity;
  for (let index = 0; index < characters.length; index += 1) {
    const start = starts[index]!;
    const end = ends[index]!;
    if (!(start <= end)) {
      throw new Error(
        `Alignment character ${index} ends (${end}s) before it starts (${start}s)`,
      );
    }
    if (start < previousStart) {
      throw new Error(
        `Alignment character ${index} starts at ${start}s, before the previous character at ${previousStart}s`,
      );
    }
    previousStart = start;
  }
}

export function assertModelCanRead(
  models: readonly ElevenLabsModel[],
  modelId: string,
  characters: number,
) {
  const model = models.find((candidate) => candidate.model_id === modelId);
  if (!model) {
    const available = models
      .filter((candidate) => candidate.can_do_text_to_speech)
      .map((candidate) => candidate.model_id)
      .join(', ');
    throw new Error(
      `ElevenLabs model "${modelId}" is not available to this account. Text-to-speech models: ${available || 'none'}`,
    );
  }
  if (!model.can_do_text_to_speech) {
    throw new Error(
      `ElevenLabs model "${modelId}" cannot do text to speech; pick a text-to-speech model`,
    );
  }
  const limit =
    model.maximum_text_length_per_request ??
    model.max_characters_request_subscribed_user ??
    undefined;
  if (limit !== undefined && characters > limit) {
    throw new Error(
      `ElevenLabs model "${modelId}" accepts at most ${limit} characters per request, and this text has ${characters}`,
    );
  }
}
