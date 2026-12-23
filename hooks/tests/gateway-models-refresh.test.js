'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { spawnNode, runHook, mkTmp, rmTmp } = require('./lib/harness');

const HOOK = 'SessionStart/gateway-models-refresh.js';
// Fake credential values: every output is scanned for them.
const SECRET = 'sekret-header-value-0123456789';
const HEADERS = `x-gateway-key: ${SECRET}\nx-extra: a:b:c`;

// Fake gateway on a random high port. handler(req, res) decides the answer;
// every request is recorded.
async function gateway(handler) {
  const seen = [];
  const server = http.createServer((req, res) => {
    seen.push({ url: req.url, method: req.method, headers: req.headers });
    handler(req, res, seen.length);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  return { base, seen, close: () => new Promise((r) => { server.closeAllConnections(); server.close(r); }) };
}

const MODELS = {
  data: [
    { id: 'claude-sonnet-5-5', display_name: 'Sonnet', description: 'daily' },
    { id: 'Vertex_AI/Claude-Opus', display_name: 'Opus' },
    { id: 'my-ANTHROPIC-route' },
    { id: 'gemini-neon', display_name: 'Gemini' },
    { id: 'gpt-5' },
    { display_name: 'no id' },
  ],
};
const ok = (body) => (_req, res) => {
  res.writeHead(200, { 'content-type': 'application/json' });
  res.end(JSON.stringify(body));
};

function fixture() {
  const home = mkTmp('gmr-home-');
  const cfg = path.join(home, '.claude');
  fs.mkdirSync(cfg, { recursive: true });
  const cache = path.join(cfg, 'cache', 'gateway-models.json');
  return { home, cfg, cache, done: () => rmTmp(home) };
}

function envFor(fx, base, extra = {}) {
  return {
    HOME: fx.home,
    ANTHROPIC_BASE_URL: base,
    ANTHROPIC_CUSTOM_HEADERS: HEADERS,
    CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '1',
    ...extra,
  };
}

// The child does the work; --fetch runs it in the foreground for the test.
const fetchNow = (env) => spawnNode(HOOK, { argv: ['--fetch'], env });

function noSecret(res) {
  assert.ok(!res.stdout.includes(SECRET) && !res.stderr.includes(SECRET), 'header value leaked to output');
}

test('success: writes the filtered list, mode 600, same shape, no leftovers', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    const before = Date.now();
    const res = await fetchNow(envFor(fx, gw.base));
    assert.strictEqual(res.code, 0);
    assert.strictEqual(res.stdout, '');
    assert.strictEqual(res.stderr, '');
    assert.strictEqual(gw.seen.length, 1);
    assert.strictEqual(gw.seen[0].url, '/v1/models?limit=1000');
    assert.strictEqual(gw.seen[0].method, 'GET');
    assert.strictEqual(gw.seen[0].headers['x-gateway-key'], SECRET);
    assert.strictEqual(gw.seen[0].headers['x-extra'], 'a:b:c');
    const c = JSON.parse(fs.readFileSync(fx.cache, 'utf8'));
    assert.deepStrictEqual(Object.keys(c), ['baseUrl', 'fetchedAt', 'models']);
    assert.strictEqual(c.baseUrl, gw.base);
    assert.ok(c.fetchedAt >= before && c.fetchedAt <= Date.now());
    assert.deepStrictEqual(c.models, [
      { id: 'claude-sonnet-5-5', display_name: 'Sonnet', description: 'daily' },
      { id: 'Vertex_AI/Claude-Opus', display_name: 'Opus' },
      { id: 'my-ANTHROPIC-route' },
    ]);
    assert.strictEqual(fs.statSync(fx.cache).mode & 0o777, 0o600);
    assert.deepStrictEqual(fs.readdirSync(path.dirname(fx.cache)), ['gateway-models.json']);
  } finally {
    await gw.close();
    fx.done();
  }
});

test('trailing slash on the base URL is normalized in the request and the cache', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    await fetchNow(envFor(fx, `${gw.base}/`));
    assert.strictEqual(gw.seen[0].url, '/v1/models?limit=1000');
    assert.strictEqual(JSON.parse(fs.readFileSync(fx.cache, 'utf8')).baseUrl, gw.base);
  } finally {
    await gw.close();
    fx.done();
  }
});

test('CLAUDE_CONFIG_DIR moves the cache', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  const other = path.join(fx.home, 'elsewhere');
  try {
    await fetchNow(envFor(fx, gw.base, { CLAUDE_CONFIG_DIR: other }));
    assert.ok(fs.existsSync(path.join(other, 'cache', 'gateway-models.json')));
    assert.ok(!fs.existsSync(fx.cache));
  } finally {
    await gw.close();
    fx.done();
  }
});

test('settings.json env is the fallback when the process env lacks the values', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    fs.writeFileSync(path.join(fx.cfg, 'settings.json'), JSON.stringify({
      env: {
        ANTHROPIC_BASE_URL: gw.base,
        ANTHROPIC_CUSTOM_HEADERS: HEADERS,
        CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '1',
      },
    }));
    const res = await fetchNow({ HOME: fx.home });
    assert.strictEqual(gw.seen.length, 1);
    assert.strictEqual(gw.seen[0].headers['x-gateway-key'], SECRET);
    noSecret(res);
    assert.ok(fs.existsSync(fx.cache));
  } finally {
    await gw.close();
    fx.done();
  }
});

test('an environment API key alone does not stop the refresh', async () => {
  // Interactive Claude Code uses ANTHROPIC_API_KEY only once the user approves it at its prompt
  // (customApiKeyResponses in ~/.claude.json), and still logs "skipped: no credential" for a
  // rejected one, so the key's presence says nothing about whether discovery ran.
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    const res = await fetchNow(envFor(fx, gw.base, { ANTHROPIC_API_KEY: 'k' }));
    assert.strictEqual(res.code, 0);
    assert.strictEqual(gw.seen.length, 1);
    assert.strictEqual(gw.seen[0].headers['x-gateway-key'], SECRET);
    assert.ok(!('x-api-key' in gw.seen[0].headers), 'the env key is never sent');
    assert.ok(fs.existsSync(fx.cache));
    noSecret(res);
  } finally {
    await gw.close();
    fx.done();
  }
});

test('skip conditions: no request, no file', async (t) => {
  const cases = {
    'discovery switched off': { CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '' },
    'no custom headers': { ANTHROPIC_CUSTOM_HEADERS: '' },
    'only malformed header lines': { ANTHROPIC_CUSTOM_HEADERS: 'no colon here\n: empty name\nname-only:' },
    'auth token present': { ANTHROPIC_AUTH_TOKEN: 't' },
    'provider variable set': { CLAUDE_CODE_USE_BEDROCK: '1' },
    'base URL is the Anthropic API': { ANTHROPIC_BASE_URL: 'https://api.anthropic.com' },
    'base URL carries credentials': { _userinfo: true },
    'base URL not http(s)': { ANTHROPIC_BASE_URL: 'ftp://example.invalid' },
  };
  for (const [name, extra] of Object.entries(cases)) {
    await t.test(name, async () => {
      const gw = await gateway(ok(MODELS));
      const fx = fixture();
      try {
        const e = { ...extra };
        if (e._userinfo) { delete e._userinfo; e.ANTHROPIC_BASE_URL = gw.base.replace('//', '//user:pw@'); }
        const res = await fetchNow(envFor(fx, gw.base, e));
        assert.strictEqual(res.code, 0);
        assert.strictEqual(gw.seen.length, 0, 'no request expected');
        assert.ok(!fs.existsSync(fx.cache));
        noSecret(res);
      } finally {
        await gw.close();
        fx.done();
      }
    });
  }
  await t.test('base URL unset', async () => {
    const fx = fixture();
    try {
      const res = await fetchNow({ HOME: fx.home, ANTHROPIC_CUSTOM_HEADERS: HEADERS, CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY: '1' });
      assert.strictEqual(res.code, 0);
      assert.ok(!fs.existsSync(fx.cache));
    } finally {
      fx.done();
    }
  });
  await t.test('apiKeyHelper in settings', async () => {
    const gw = await gateway(ok(MODELS));
    const fx = fixture();
    try {
      fs.writeFileSync(path.join(fx.cfg, 'settings.json'), JSON.stringify({ apiKeyHelper: 'echo x' }));
      await fetchNow(envFor(fx, gw.base));
      assert.strictEqual(gw.seen.length, 0);
    } finally {
      await gw.close();
      fx.done();
    }
  });
});

test('failures leave an existing cache byte-for-byte untouched', async (t) => {
  const OLD = '{"baseUrl":"http://old.invalid","fetchedAt":1,"models":[{"id":"claude-old"}]}';
  const cases = {
    'non-200 (401)': (_q, res) => { res.writeHead(401); res.end('{"error":"no"}'); },
    'non-200 (500)': (_q, res) => { res.writeHead(500); res.end(); },
    'redirect': (_q, res) => { res.writeHead(302, { location: 'http://127.0.0.1:1/x' }); res.end(); },
    'garbage body': (_q, res) => { res.writeHead(200); res.end('<html>nope'); },
    'wrong shape': ok({ models: [{ id: 'claude-x' }] }),
    'data not an array': ok({ data: {} }),
    'empty list': ok({ data: [] }),
    'nothing passes the filter': ok({ data: [{ id: 'gpt-5' }, { id: 'gemini' }] }),
    'timeout': () => { /* never answers */ },
  };
  for (const [name, handler] of Object.entries(cases)) {
    await t.test(name, async () => {
      const gw = await gateway(handler);
      const fx = fixture();
      try {
        fs.mkdirSync(path.dirname(fx.cache), { recursive: true });
        fs.writeFileSync(fx.cache, OLD, { mode: 0o600 });
        const res = await fetchNow(envFor(fx, gw.base, { CLAUDE_CODE_GATEWAY_MODEL_DISCOVERY_TIMEOUT_MS: '400' }));
        assert.strictEqual(res.code, 0);
        assert.strictEqual(fs.readFileSync(fx.cache, 'utf8'), OLD);
        assert.deepStrictEqual(fs.readdirSync(path.dirname(fx.cache)), ['gateway-models.json']);
        noSecret(res);
      } finally {
        await gw.close();
        fx.done();
      }
    });
  }
  await t.test('connection refused creates no cache', async () => {
    const gw = await gateway(ok(MODELS));
    const base = gw.base;
    await gw.close();
    const fx = fixture();
    try {
      const res = await fetchNow(envFor(fx, base));
      assert.strictEqual(res.code, 0);
      assert.ok(!fs.existsSync(fx.cache));
      noSecret(res);
    } finally {
      fx.done();
    }
  });
});

test('a cache for the same baseUrl under 60 s old is not refetched; another baseUrl is', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    fs.mkdirSync(path.dirname(fx.cache), { recursive: true });
    const recent = { baseUrl: gw.base, fetchedAt: Date.now() - 5000, models: [{ id: 'claude-keep' }] };
    fs.writeFileSync(fx.cache, JSON.stringify(recent), { mode: 0o600 });
    await fetchNow(envFor(fx, gw.base));
    assert.strictEqual(gw.seen.length, 0);
    assert.deepStrictEqual(JSON.parse(fs.readFileSync(fx.cache, 'utf8')), recent);

    fs.writeFileSync(fx.cache, JSON.stringify({ ...recent, fetchedAt: Date.now() - 120000 }), { mode: 0o600 });
    await fetchNow(envFor(fx, gw.base));
    assert.strictEqual(gw.seen.length, 1);

    fs.writeFileSync(fx.cache, JSON.stringify({ ...recent, baseUrl: 'http://other.invalid' }), { mode: 0o600 });
    await fetchNow(envFor(fx, gw.base));
    assert.strictEqual(gw.seen.length, 2);
  } finally {
    await gw.close();
    fx.done();
  }
});

test('the hook itself returns quietly and promptly while a slow gateway is still answering', async () => {
  let release;
  const held = new Promise((r) => { release = r; });
  const gw = await gateway((_q, res) => held.then(() => ok(MODELS)(_q, res)));
  const fx = fixture();
  try {
    const t0 = Date.now();
    const res = await runHook(HOOK, { hook_event_name: 'SessionStart', source: 'startup' }, { env: envFor(fx, gw.base) });
    assert.strictEqual(res.code, 0);
    assert.strictEqual(res.stdout, '');
    assert.strictEqual(res.stderr, '');
    assert.ok(Date.now() - t0 < 2000, 'hook must not wait for the gateway');
    noSecret(res);
    release();
    for (let i = 0; i < 100 && !fs.existsSync(fx.cache); i++) await new Promise((r) => setTimeout(r, 50));
    const c = JSON.parse(fs.readFileSync(fx.cache, 'utf8'));
    assert.strictEqual(c.models.length, 3);
    assert.strictEqual(fs.statSync(fx.cache).mode & 0o777, 0o600);
  } finally {
    release();
    await gw.close();
    fx.done();
  }
});

test('the hook is silent and starts nothing when the skip conditions hold', async () => {
  const gw = await gateway(ok(MODELS));
  const fx = fixture();
  try {
    const res = await runHook(HOOK, 'not-json{{{', { env: envFor(fx, gw.base, { ANTHROPIC_AUTH_TOKEN: 't' }) });
    assert.strictEqual(res.code, 0);
    assert.strictEqual(res.stdout, '');
    await new Promise((r) => setTimeout(r, 300));
    assert.strictEqual(gw.seen.length, 0);
    assert.ok(!fs.existsSync(fx.cache));
  } finally {
    await gw.close();
    fx.done();
  }
});
