import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  type Alignment,
  assertAlignmentMatches,
  assertModelCanRead,
  createElevenLabsClient,
  defaultMusicModel,
  loadApiKeyFromEnv,
} from './elevenlabs';

const secret = 'sk-test-secret-value-123';

type Call = { url: string; init: RequestInit };

function fakeFetch(respond: (call: Call) => Response): {
  fetch: typeof globalThis.fetch;
  calls: Call[];
} {
  const calls: Call[] = [];
  const fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    const call = { url: String(url), init: init ?? {} };
    calls.push(call);
    return respond(call);
  }) as typeof globalThis.fetch;
  return { fetch, calls };
}

const json = (value: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(value), {
    status: 200,
    headers: { 'content-type': 'application/json', ...headers },
  });

function headerOf(call: Call, name: string) {
  return new Headers(call.init.headers).get(name);
}

test('a timestamped read posts exactly text and model_id, with the key only in the header', async () => {
  const alignment = {
    characters: ['H', 'i'],
    character_start_times_seconds: [0, 0.1],
    character_end_times_seconds: [0.1, 0.2],
  };
  const { fetch, calls } = fakeFetch(() =>
    json(
      {
        audio_base64: Buffer.from('mp3-bytes').toString('base64'),
        alignment,
        normalized_alignment: { characters: ['x'] },
      },
      { 'x-character-count': '2' },
    ),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const read = await client.readWithTimestamps({
    voiceId: 'voice-1',
    modelId: 'model-1',
    text: 'Hi',
  });
  assert.equal(calls.length, 1);
  const call = calls[0]!;
  assert.equal(
    call.url,
    'https://api.elevenlabs.io/v1/text-to-speech/voice-1/with-timestamps?output_format=mp3_44100_192',
  );
  assert.equal(call.init.method, 'POST');
  assert.deepEqual(JSON.parse(String(call.init.body)), {
    text: 'Hi',
    model_id: 'model-1',
  });
  assert.equal(String(call.init.body).includes('voice_settings'), false);
  assert.equal(headerOf(call, 'xi-api-key'), secret);
  assert.equal(call.url.includes(secret), false);
  assert.equal(String(call.init.body).includes(secret), false);
  assert.equal(read.audio.toString(), 'mp3-bytes');
  assert.deepEqual(read.alignment, alignment);
  assert.equal(read.charactersCharged, 2);
  assert.equal(JSON.stringify(read).includes(secret), false);
});

test('charged characters fall back to character-cost, then null', async () => {
  const body = {
    audio_base64: 'AA==',
    alignment: {
      characters: [],
      character_start_times_seconds: [],
      character_end_times_seconds: [],
    },
  };
  for (const [headers, expected] of [
    [{ 'character-cost': '7' }, 7],
    [{}, null],
    [{ 'x-character-count': 'many' }, null],
  ] as const) {
    const { fetch } = fakeFetch(() => json(body, headers));
    const client = createElevenLabsClient({ apiKey: secret, fetch });
    const read = await client.readWithTimestamps({
      voiceId: 'v',
      modelId: 'm',
      text: '',
      outputFormat: 'mp3_22050_32',
    });
    assert.equal(read.charactersCharged, expected);
  }
});

test('synthesize posts text and model_id and asks for mp3', async () => {
  const { fetch, calls } = fakeFetch(
    () => new Response(new Uint8Array([1, 2, 3])),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const audio = await client.synthesize({
    voiceId: 'voice-2',
    modelId: 'model-2',
    text: 'Hello',
  });
  assert.deepEqual([...audio], [1, 2, 3]);
  const call = calls[0]!;
  assert.equal(call.url, 'https://api.elevenlabs.io/v1/text-to-speech/voice-2');
  assert.equal(headerOf(call, 'accept'), 'audio/mpeg');
  assert.equal(headerOf(call, 'xi-api-key'), secret);
  assert.deepEqual(JSON.parse(String(call.init.body)), {
    text: 'Hello',
    model_id: 'model-2',
  });
});

test('subscription and models are plain GETs with the key header', async () => {
  const { fetch, calls } = fakeFetch((call) =>
    call.url.endsWith('/v1/models')
      ? json([
          {
            model_id: 'm1',
            name: 'M one',
            can_do_text_to_speech: true,
            maximum_text_length_per_request: 5000,
            model_rates: { character_cost_multiplier: 0.5 },
          },
        ])
      : json({
          tier: 'creator',
          character_count: 10,
          character_limit: 100,
          next_character_count_reset_unix: 1_800_000_000,
        }),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const subscription = await client.getSubscription();
  const models = await client.listModels();
  assert.equal(subscription.character_limit, 100);
  assert.equal(models[0]?.model_rates?.character_cost_multiplier, 0.5);
  assert.deepEqual(
    calls.map((call) => [call.init.method, call.url]),
    [
      ['GET', 'https://api.elevenlabs.io/v1/user/subscription'],
      ['GET', 'https://api.elevenlabs.io/v1/models'],
    ],
  );
  assert.ok(calls.every((call) => headerOf(call, 'xi-api-key') === secret));
});

test('voices are listed 100 at a time, following the page token', async () => {
  const { fetch, calls } = fakeFetch((call) =>
    call.url.includes('next_page_token=tok%201')
      ? json({ voices: [{ voice_id: 'b', name: 'B' }], has_more: false })
      : json({
          voices: [{ voice_id: 'a', name: 'A' }],
          has_more: true,
          next_page_token: 'tok 1',
        }),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const voices = await client.listVoices();
  assert.deepEqual(
    voices.map((voice) => voice.voice_id),
    ['a', 'b'],
  );
  assert.deepEqual(
    calls.map((call) => call.url),
    [
      'https://api.elevenlabs.io/v2/voices?page_size=100',
      'https://api.elevenlabs.io/v2/voices?page_size=100&next_page_token=tok%201',
    ],
  );
});

test('an error names the path without the query and never carries the key', async () => {
  const { fetch } = fakeFetch(
    () => new Response(`bad key ${secret} ${'x'.repeat(400)}`, { status: 401 }),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  await assert.rejects(
    client.readWithTimestamps({ voiceId: 'v1', modelId: 'm', text: 'a' }),
    (error: Error) => {
      assert.equal(error.message.includes(secret), false);
      assert.match(
        error.message,
        /^ElevenLabs \/v1\/text-to-speech\/v1\/with-timestamps returned 401: bad key \[redacted\] x+$/u,
      );
      assert.equal(error.message.includes('output_format'), false);
      assert.ok(error.message.split(': ')[1]!.length <= 300);
      assert.equal(JSON.stringify(error).includes(secret), false);
      return true;
    },
  );
});

test('the key comes from the environment, and its absence names the rule', () => {
  assert.equal(loadApiKeyFromEnv({ ELEVENLABS_API_KEY: ' abc ' }), 'abc');
  assert.throws(
    () => loadApiKeyFromEnv({}),
    new Error(
      'ELEVENLABS_API_KEY is required for narration and music. product-video narrates only with ElevenLabs and never falls back to an operating-system voice.',
    ),
  );
  assert.throws(() => loadApiKeyFromEnv({ ELEVENLABS_API_KEY: '  ' }));
});

function alignmentFor(text: string): Alignment {
  const characters = Array.from(text);
  return {
    characters,
    character_start_times_seconds: characters.map((_, index) => index * 0.1),
    character_end_times_seconds: characters.map(
      (_, index) => index * 0.1 + 0.1,
    ),
  };
}

test('an alignment must carry the text exactly, with ordered times', () => {
  assert.doesNotThrow(() =>
    assertAlignmentMatches('Hi there', alignmentFor('Hi there')),
  );

  const wrong = alignmentFor('Hi there');
  wrong.characters[3] = 'T';
  assert.throws(
    () => assertAlignmentMatches('Hi there', wrong),
    /does not match the text at character 3/,
  );

  assert.throws(
    () => assertAlignmentMatches('Hi there!', alignmentFor('Hi there')),
    /does not match the text at character 8/,
  );

  const short = alignmentFor('Hi');
  short.character_end_times_seconds.pop();
  assert.throws(() => assertAlignmentMatches('Hi', short), /differ in length/);

  const backwards = alignmentFor('Hi');
  backwards.character_end_times_seconds[1] = 0.05;
  assert.throws(
    () => assertAlignmentMatches('Hi', backwards),
    /character 1 ends/,
  );

  const unordered = alignmentFor('Hi');
  unordered.character_start_times_seconds[1] = -1;
  unordered.character_end_times_seconds[1] = -0.5;
  assert.throws(
    () => assertAlignmentMatches('Hi', unordered),
    /character 1 starts at -1s, before the previous/,
  );
});

test('a model that is unknown, cannot read, or is too short is refused', () => {
  const models = [
    {
      model_id: 'tts-a',
      can_do_text_to_speech: true,
      maximum_text_length_per_request: 100,
    },
    {
      model_id: 'tts-b',
      can_do_text_to_speech: true,
      max_characters_request_subscribed_user: 50,
    },
    { model_id: 'other', can_do_text_to_speech: false },
  ];
  assert.doesNotThrow(() => assertModelCanRead(models, 'tts-a', 100));
  assert.throws(
    () => assertModelCanRead(models, 'missing', 10),
    /"missing" is not available.*tts-a, tts-b$/,
  );
  assert.throws(
    () => assertModelCanRead(models, 'other', 10),
    /"other" cannot do text to speech/,
  );
  assert.throws(
    () => assertModelCanRead(models, 'tts-a', 101),
    /at most 100 characters per request, and this text has 101/,
  );
  assert.throws(
    () => assertModelCanRead(models, 'tts-b', 51),
    /at most 50 characters/,
  );
});

function audioResponse(bytes: string, headers: Record<string, string> = {}) {
  return new Response(Buffer.from(bytes), {
    status: 200,
    headers: { 'content-type': 'audio/mpeg', ...headers },
  });
}

test('composeMusic posts the instrumental request and captures the song id', async () => {
  const { fetch, calls } = fakeFetch(() =>
    audioResponse('mp3-music', { 'song-id': 'song-123' }),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const music = await client.composeMusic({
    prompt: 'calm ambient pads',
    musicLengthMs: 12_000,
  });
  assert.equal(calls.length, 1);
  const call = calls[0]!;
  assert.equal(
    call.url,
    'https://api.elevenlabs.io/v1/music?output_format=mp3_44100_192',
  );
  assert.equal(call.init.method, 'POST');
  assert.deepEqual(JSON.parse(String(call.init.body)), {
    prompt: 'calm ambient pads',
    music_length_ms: 12_000,
    model_id: defaultMusicModel,
    force_instrumental: true,
  });
  assert.equal(String(call.init.body).includes('seed'), false);
  assert.equal(headerOf(call, 'xi-api-key'), secret);
  assert.equal(headerOf(call, 'accept'), 'audio/mpeg');
  assert.ok(call.init.signal instanceof AbortSignal);
  assert.equal(music.audio.toString(), 'mp3-music');
  assert.equal(music.songId, 'song-123');
  assert.equal(JSON.stringify(music).includes(secret), false);
});

test('composeMusic sends a chosen model and format, and tolerates a missing song id', async () => {
  const { fetch, calls } = fakeFetch(() => audioResponse('x'));
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  const music = await client.composeMusic({
    prompt: 'p',
    musicLengthMs: 3_000,
    modelId: 'music_next',
    outputFormat: 'mp3_44100_128',
  });
  assert.equal(music.songId, null);
  assert.ok(calls[0]!.url.endsWith('/v1/music?output_format=mp3_44100_128'));
  assert.equal(JSON.parse(String(calls[0]!.init.body)).model_id, 'music_next');
});

test('a refused music prompt names the refusal and carries the suggestion, never the key', async () => {
  const { fetch } = fakeFetch(
    () =>
      new Response(
        JSON.stringify({
          detail: {
            status: 'bad_prompt',
            message: `Prompt names an artist ${secret}`,
            data: { prompt_suggestion: 'warm acoustic guitar, mellow' },
          },
        }),
        { status: 400 },
      ),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  await assert.rejects(
    client.composeMusic({ prompt: 'like Some Band', musicLengthMs: 5_000 }),
    (error: Error) => {
      assert.match(error.message, /bad_prompt/);
      assert.match(error.message, /Suggested prompt: warm acoustic guitar/);
      assert.equal(error.message.includes(secret), false);
      return true;
    },
  );
});

test('other music failures keep the redacted, truncated provider body', async () => {
  const { fetch } = fakeFetch(
    () => new Response(`denied ${secret} ${'x'.repeat(500)}`, { status: 401 }),
  );
  const client = createElevenLabsClient({ apiKey: secret, fetch });
  await assert.rejects(
    client.composeMusic({ prompt: 'p', musicLengthMs: 5_000 }),
    (error: Error) => {
      assert.match(
        error.message,
        /\/v1\/music returned 401: denied \[redacted\]/,
      );
      assert.equal(error.message.includes(secret), false);
      assert.ok(error.message.split(': ')[1]!.length <= 300);
      return true;
    },
  );
});
