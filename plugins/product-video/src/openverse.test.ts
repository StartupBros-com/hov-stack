import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  createOpenverseClient,
  mapOpenverseLicence,
  openverseUserAgent,
  searchOpenverseMusic,
} from './openverse';

function track(overrides: Record<string, unknown> = {}) {
  return {
    id: 'track-1',
    title: 'Calm Piano',
    creator: 'A. Composer',
    license: 'by',
    license_version: '3.0',
    foreign_landing_url: 'https://example.org/track-1',
    url: 'https://cdn.example.org/track-1.mp3',
    duration: 120_000,
    source: 'jamendo',
    provider: 'jamendo',
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

test('mapOpenverseLicence allows cc0, pdm and by and refuses the rest', () => {
  assert.deepEqual(mapOpenverseLicence('cc0', '1.0'), {
    licence: 'cc0',
    licenceVersion: '1.0',
  });
  assert.equal(mapOpenverseLicence('pdm', '1.0')?.licence, 'pdm');
  assert.deepEqual(mapOpenverseLicence('by', '3.0'), {
    licence: 'cc-by',
    licenceVersion: '3.0',
  });
  for (const refused of [
    'by-sa',
    'by-nd',
    'by-nc',
    'by-nc-sa',
    'by-nc-nd',
    'sampling+',
    'nc-sampling+',
    '',
    null,
  ]) {
    assert.equal(mapOpenverseLicence(refused, '4.0'), null, String(refused));
  }
});

test('search sends the explicit licence list, a generic user agent and a page size', async () => {
  const requests: { url: URL; headers: Record<string, string> }[] = [];
  const client = createOpenverseClient({
    fetch: async (input, init) => {
      requests.push({
        url: new URL(String(input)),
        headers: init?.headers as Record<string, string>,
      });
      return jsonResponse({ results: [track()] });
    },
  });
  const results = await searchOpenverseMusic(client, {
    query: ' calm piano ',
    limit: 5,
  });
  assert.equal(requests.length, 1);
  const { url, headers } = requests[0]!;
  assert.equal(url.origin, 'https://api.openverse.org');
  assert.equal(url.pathname, '/v1/audio/');
  assert.equal(url.searchParams.get('q'), 'calm piano');
  assert.equal(url.searchParams.get('license'), 'cc0,pdm,by');
  assert.equal(url.searchParams.get('category'), 'music');
  assert.equal(url.searchParams.get('mature'), 'false');
  assert.equal(url.searchParams.get('page_size'), '5');
  assert.equal(headers['user-agent'], openverseUserAgent);
  assert.deepEqual(results, [
    {
      id: 'track-1',
      title: 'Calm Piano',
      creator: 'A. Composer',
      licence: 'cc-by',
      licenceVersion: '3.0',
      durationMs: 120_000,
      source: 'jamendo',
      landingUrl: 'https://example.org/track-1',
      creditRequired: true,
    },
  ]);
});

test('search drops disallowed licences, null durations and out-of-bounds tracks', async () => {
  const client = createOpenverseClient({
    fetch: async () =>
      jsonResponse({
        results: [
          track({ id: 'ok', license: 'cc0', license_version: '1.0' }),
          track({ id: 'nd', license: 'by-nd' }),
          track({ id: 'nc', license: 'by-nc' }),
          track({ id: 'sa', license: 'by-sa' }),
          track({ id: 'no-duration', duration: null }),
          track({ id: 'short', duration: 10_000 }),
          track({ id: 'long', duration: 900_000 }),
          { not: 'a track' },
        ],
      }),
  });
  const results = await searchOpenverseMusic(client, {
    query: 'piano',
    minSeconds: 30,
    maxSeconds: 300,
  });
  assert.deepEqual(
    results.map((item) => item.id),
    ['ok'],
  );
  assert.equal(results[0]!.creditRequired, false);
});

test('search refuses a page size above the anonymous limit and surfaces HTTP errors', async () => {
  let calls = 0;
  const client = createOpenverseClient({
    fetch: async () => {
      calls += 1;
      return jsonResponse({}, 401);
    },
  });
  await assert.rejects(client.search({ query: 'x', limit: 21 }), /1 to 20/);
  assert.equal(calls, 0);
  await assert.rejects(client.search({ query: 'x', limit: 20 }), /HTTP 401/);
});

test('download accepts Ogg served as application/ogg and refuses a redirect away from https', async () => {
  const client = createOpenverseClient({
    fetch: async (input) => {
      const response = new Response(new Uint8Array(10), {
        status: 200,
        headers: { 'content-type': 'application/ogg' },
      });
      if (String(input).endsWith('/redirected')) {
        // What fetch reports after following a redirect to plain http.
        Object.defineProperty(response, 'url', {
          value: 'http://cdn.example.org/plain.ogg',
        });
      }
      return response;
    },
  });
  const ok = await client.download('https://cdn.example.org/piece.ogg');
  assert.equal(ok.contentType, 'application/ogg');
  assert.equal(ok.bytes.length, 10);
  await assert.rejects(
    client.download('https://cdn.example.org/redirected'),
    /redirected away from https/,
  );
});

test('download enforces https, audio content type and the size cap', async () => {
  const audioResponse = (headers: Record<string, string>, body: Buffer) =>
    new Response(new Uint8Array(body), { status: 200, headers });
  const client = createOpenverseClient({
    fetch: async (input) => {
      const url = String(input);
      if (url.endsWith('/html')) {
        return audioResponse({ 'content-type': 'text/html' }, Buffer.from('x'));
      }
      if (url.endsWith('/declared')) {
        return audioResponse(
          { 'content-type': 'audio/mpeg', 'content-length': '5000' },
          Buffer.alloc(10),
        );
      }
      return audioResponse({ 'content-type': 'audio/mpeg' }, Buffer.alloc(100));
    },
  });
  await assert.rejects(
    client.download('http://cdn.example.org/a.mp3'),
    /https/,
  );
  await assert.rejects(
    client.download('https://cdn.example.org/html'),
    /not audio/,
  );
  await assert.rejects(
    client.download('https://cdn.example.org/declared', 1_000),
    /cap/,
  );
  await assert.rejects(
    client.download('https://cdn.example.org/streamed', 50),
    /cap/,
  );
  const ok = await client.download('https://cdn.example.org/ok', 1_000);
  assert.equal(ok.bytes.length, 100);
  assert.equal(ok.contentType, 'audio/mpeg');
});
