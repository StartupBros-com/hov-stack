'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');

const BIN = path.resolve(__dirname, '../../bin/hov-advise');
const advise = require(BIN);

function mkTempDir(prefix = 'hov-advise-test-') {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

function writeExecutable(filePath, content) {
  fs.writeFileSync(filePath, content, { mode: 0o755 });
  return filePath;
}

function writeGatewayCatalog(dir, entries, baseUrl = 'http://127.0.0.1:8788') {
  const cacheDir = path.join(dir, 'cache');
  fs.mkdirSync(cacheDir, { recursive: true });
  const file = path.join(cacheDir, 'gateway-models.json');
  const models = entries.map((e) => (typeof e === 'string' ? { id: e } : e));
  fs.writeFileSync(file, JSON.stringify({ baseUrl, models }));
  return file;
}

function makeClaudeStub(dir, {
  name = 'stub-claude',
  resultText,
  servedModel,
  modelUsage,
  isError = false,
  subtype,
  type = 'result',
  exitCode = 0,
  delayMs = 0,
  captureFile,
}) {
  const usageObj = modelUsage !== undefined
    ? modelUsage
    : (servedModel ? { [servedModel]: { inputTokens: 1500, outputTokens: 180 } } : {});
  const sub = subtype !== undefined ? subtype : (isError ? 'error' : 'success');
  const script = `#!/usr/bin/env node
'use strict';
const fs = require('node:fs');
const prompt = fs.readFileSync(0, 'utf8');
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: process.argv.slice(2), env: process.env, prompt }, null, 2));` : ''}
const finish = () => {
  const envelope = {
    type: ${JSON.stringify(type)},
    subtype: ${JSON.stringify(sub)},
    is_error: ${Boolean(isError)},
    result: ${JSON.stringify(resultText)},
    usage: { input_tokens: 1200, cache_read_input_tokens: 300, output_tokens: 180 },
    modelUsage: ${JSON.stringify(usageObj)},
  };
  process.stdout.write(JSON.stringify(envelope));
  process.exit(${exitCode});
};
if (${Number(delayMs)} > 0) setTimeout(finish, ${Number(delayMs)});
else finish();
`;
  return writeExecutable(path.join(dir, name), script);
}

function makeCodexStub(dir, {
  name = 'stub-codex',
  outputText,
  stdoutNoise = '',
  bannerModel = 'gpt-6.3-astra',
  captureFile,
  exitCode = 0,
}) {
  const script = `#!/usr/bin/env node
'use strict';
const fs = require('node:fs');
const args = process.argv.slice(2);
const prompt = fs.readFileSync(0, 'utf8');
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: args, envKeys: Object.keys(process.env), prompt }, null, 2));` : ''}
const oIdx = args.indexOf('-o');
if (oIdx >= 0 && args[oIdx + 1]) {
  fs.writeFileSync(args[oIdx + 1], ${JSON.stringify(outputText)});
}
if (${JSON.stringify(bannerModel)} !== null) {
  process.stderr.write('OpenAI Codex v0.179.0\\n--------\\nmodel: ' + ${JSON.stringify(bannerModel)} + '\\nprovider: hov_router\\n--------\\n');
}
if (${JSON.stringify(stdoutNoise)}) {
  process.stdout.write(${JSON.stringify(stdoutNoise)});
} else if (oIdx < 0) {
  process.stdout.write(${JSON.stringify(outputText)});
}
process.exit(${exitCode});
`;
  return writeExecutable(path.join(dir, name), script);
}

function makeDeepThinkStub(dir, {
  name = 'stub-deep-think',
  analysisText,
  packetAnalysisText,
  actualModel = 'gemini-4-carbon',
  writeAnswerFile = true,
  state = 'succeeded',
  exitCode = 0,
  captureFile,
}) {
  const pktBody = packetAnalysisText !== undefined ? packetAnalysisText : analysisText;
  const script = `#!/usr/bin/env node
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const args = process.argv.slice(2);
const outIdx = args.indexOf('--out-dir');
const promptIdx = args.indexOf('--prompt-file');
const outDir = outIdx >= 0 ? args[outIdx + 1] : process.cwd();
const promptText = promptIdx >= 0 ? fs.readFileSync(args[promptIdx + 1], 'utf8') : '';
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: args, envKeys: Object.keys(process.env), promptText }, null, 2));` : ''}
const packetPath = path.join(outDir, 'packet.md');
const answerPath = path.join(outDir, 'answer.md');
fs.writeFileSync(packetPath, '# Packet\\n\\n## Prompt\\n\\n' + promptText + '\\n\\n## Gemini Analysis\\n\\n' + ${JSON.stringify(pktBody)} + '\\n');
if (${Boolean(writeAnswerFile)}) fs.writeFileSync(answerPath, ${JSON.stringify(analysisText)} + '\\n');
const receipt = {
  state: ${JSON.stringify(state)},
  packet_path: packetPath,
};
if (${Boolean(writeAnswerFile)}) receipt.answer_path = answerPath;
if (${JSON.stringify(actualModel)} !== null) receipt.actual_model = ${JSON.stringify(actualModel)};
process.stdout.write(JSON.stringify(receipt));
process.exit(${exitCode});
`;
  return writeExecutable(path.join(dir, name), script);
}

test('modelFamily closes claude-bccf-route-* namespace and classifies gateway/bare slugs accurately', () => {
  assert.equal(advise.modelFamily('claude-bccf-route-codex-pool-astra[1m]'), 'codex');
  assert.equal(advise.modelFamily('claude-bccf-route-pro-primary-sol[1m]'), 'codex');
  assert.equal(advise.modelFamily('claude-bccf-route-acct-a-sol[1m]'), 'codex');
  assert.equal(advise.modelFamily('claude-bccf-route-gemini-neon'), 'gemini');
  assert.equal(advise.modelFamily('claude-bccf-route-grok-primary'), 'grok');
  assert.equal(advise.modelFamily('claude-bccf-route-cvp-opus'), 'claude');
  assert.equal(advise.modelFamily('claude-bccf-route-cvp-mythos'), 'claude');
  // Unrecognized gateway aliases MUST fail closed as unknown (never fall through to claude-).
  assert.equal(advise.modelFamily('claude-bccf-route-ai-gateway-chat[1m]'), 'unknown');
  assert.equal(advise.modelFamily('claude-bccf-route-mystery-route'), 'unknown');
  // Catalog metadata can classify custom gateway aliases cleanly.
  assert.equal(
    advise.modelFamily('claude-bccf-route-custom-pool[1m]', [
      { id: 'claude-bccf-route-custom-pool[1m]', display_name: 'GPT-6.2-Sol (1M)', description: 'codex pool' },
    ]),
    'codex'
  );
  // Bare Claude aliases & first-party slugs
  for (const alias of ['sonnet', 'opus', 'haiku', 'fable', 'mythos', 'claude-fable-5-2', 'claude-pro3', 'claude-sol-v1']) {
    assert.equal(advise.modelFamily(alias), 'claude', alias);
  }
  assert.equal(advise.modelFamily('gemini-4-carbon'), 'gemini');
  assert.equal(advise.modelFamily('gpt-6.3-astra'), 'codex');
  assert.equal(advise.modelFamily('o3-pro'), 'codex');
  assert.equal(advise.modelFamily('unknown-alias'), 'unknown');
  assert.equal(advise.modelFamily(''), 'unknown');
});

test('inferSessionId honors CLAUDE_CODE_SESSION_ID and CODEX_THREAD_ID and rejects empty --session', async () => {
  assert.equal(advise.inferSessionId({ CLAUDE_CODE_SESSION_ID: 'sess-real-1' }), 'sess-real-1');
  assert.equal(advise.inferSessionId({ CODEX_THREAD_ID: 'codex-thread-9' }), 'codex-thread-9');
  assert.equal(advise.inferSessionId({ CLAUDE_CODE_SESSION_ID: '../escape' }), '');
  assert.equal(advise.parseArgs(['--question', 'q'], { CLAUDE_CODE_SESSION_ID: 'sess-real-1' }).session, 'sess-real-1');

  // --session "" must fail with exit 2 instead of silently clearing CLAUDE_CODE_SESSION_ID to ad-hoc.
  const emptySessEnv = { CLAUDE_CODE_SESSION_ID: 'sess-real-1' };
  const opts = advise.parseArgs(['--session', '', '--question', 'q'], emptySessEnv);
  const res = await advise.runAdvise(opts, emptySessEnv);
  assert.equal(res.exitCode, 2);
  assert.match(res.stderr, /invalid --session/);
});

test('isSecretPath blocks host credential stores, case variants, and unanchored secret names', () => {
  const blocked = [
    '/repo/.env',
    '/repo/.env.local',
    '/repo/prod.env.bak',
    '/repo/.envrc',
    '/home/u/.secrets',
    '/home/u/.claude.json',
    '/home/u/.claude/settings.local.json',
    '/home/u/.claude/claude-env.sh',
    '/home/u/.docker/config.json',
    '/home/u/.kube/config',
    '/home/u/.pgpass',
    '/home/u/.gemini/oauth_creds.json',
    '/home/u/.config/slack-admin.env',
    '/home/u/.claude/.credentials.json',
    '/home/u/.config/gcloud/application_default_credentials.json',
    '/repo/.mcp.json',
    '/repo/certs/prod.pem',
    '/repo/keys/signing.key',
    '/home/u/.ssh/id_ed25519',
    '/home/u/.ssh/.env.example',
    '/mnt/c/Users/u/.AWS/credentials',
    '/mnt/c/Users/u/.SSH/config',
    '/mnt/c/Users/u/.CONFIG/gh/hosts.yml',
    '/home/u/.gemini/antigravity-cli/antigravity-oauth-token',
    '/repo/credentials.json',
    '/repo/prod-secrets.json',
    '/repo/aws-credentials.yml',
  ];
  for (const p of blocked) {
    assert.equal(advise.isSecretPath(p), true, `expected blocked: ${p}`);
  }

  for (const ok of ['/repo/.env.example', '/repo/src/token-counter.js', '/repo/hooks/lib/outside-read.js']) {
    assert.equal(advise.isSecretPath(ok), false, `expected allowed: ${ok}`);
  }
});

test('sanitizeText redacts diff +/- lines, JSON/YAML/code assignments, headers, cred URLs, JWTs, stack tokens, and PGP blocks', () => {
  const pemBegin = '-----BEGIN ' + 'RSA PRIVATE KEY-----';
  const pemEnd = '-----END ' + 'RSA PRIVATE KEY-----';
  const pgpBegin = '-----BEGIN ' + 'PGP PRIVATE KEY BLOCK-----';
  const pgpEnd = '-----END ' + 'PGP PRIVATE KEY BLOCK-----';
  const stripeKey = 'sk_' + 'live_' + 'A1B2C3D4E5F6G7H8I9J0';
  const ghPat = 'github_' + 'pat_' + '11ABCDEFG22HIJKLMNOP33';
  const sbpTok = 'sbp_' + '0123456789abcdef0123456789';
  const bareJwt = 'eyJhbGciOiJIUzI1NiJ9.' + 'eyJzdWIiOiIxMjM0NTY3ODkwIn0.' + 'SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c';
  const fakeExportVal = 'abcdef' + '1234567890';
  const fakeGwTok = 'my-gateway-' + 'secret-token-12345';
  const fakeHdrVal = 'secret-' + 'hdr-987654321';
  const fakeConstVal = 'const_internal_' + 'key_12345678';
  const fakeBasicVal = 'dXNlcjpw' + 'YXNzMTIzNDU=';
  const input = [
    'normal line',
    pemBegin,
    'MIIEpAIBAAKCAQEAtotallyfakekeybodyline1',
    pemEnd,
    pgpBegin,
    'secretpgpbodyline',
    pgpEnd,
    `stripe=${stripeKey}`,
    `gh=${ghPat}`,
    `const tok = "${sbpTok}";`,
    `const jwt = "${bareJwt}";`,
    '+DB_PASSWORD=MyProdPassword9876',
    '-API_KEY=custom_internal_key_12345678',
    `+export MY_TOKEN=${fakeExportVal}`,
    `  "ANTHROPIC_AUTH_TOKEN": "${fakeGwTok}",`,
    `  "ANTHROPIC_CUSTOM_HEADERS": "X-Api-Key: ${fakeHdrVal}",`,
    'db_password: supersecretpassword123',
    `const API_KEY = "${fakeConstVal}";`,
    `Authorization: Basic ${fakeBasicVal}`,
    'https://user:MyPass123@localhost:8443/api',
    'rediss://default:my$ecret!Pass@upstash.example.com:6379',
    'postgres://admin:superpass123@db.example.com:5432/prod',
    'contact user@example.com',
  ].join('\n');

  const clean = advise.sanitizeText(input);
  assert.match(clean, /normal line/);
  assert.match(clean, /\[redacted private key block\]/);
  for (const leaked of [
    'totallyfakekeybodyline1', 'secretpgpbodyline', 'A1B2C3D4E5F6G7H8I9J0',
    '11ABCDEFG22HIJKLMNOP33', '0123456789abcdef0123456789', 'SflKxwRJSMeKKF2QT4',
    'MyProdPassword9876', 'custom_internal_key_12345678', fakeExportVal,
    fakeGwTok, fakeHdrVal, 'supersecretpassword123',
    fakeConstVal, fakeBasicVal, 'MyPass123',
    'my$ecret!Pass', 'superpass123', 'user@example.com',
  ]) {
    assert.equal(clean.includes(leaked), false, `secret leaked: ${leaked}`);
  }
  assert.match(clean, /\[address\]/);
});

test('resolveRoute enforces bare auth, gateway baseUrl match, closed Sol provenance, and settings.json fallback for Codex callers', () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, [
      'claude-bccf-route-cvp-mythos',
      'claude-bccf-route-pro-primary-sol[1m]',
      'claude-bccf-route-codex-pool-astra[1m]',
      'claude-bccf-route-gemini-neon',
      'claude-bccf-route-ai-gateway-chat[1m]',
    ], 'http://127.0.0.1:8788');
    const fakeBinDir = path.join(dir, 'bin');
    fs.mkdirSync(fakeBinDir);
    const fakeClaude = writeExecutable(path.join(fakeBinDir, 'claude'), '#!/bin/sh\nexit 0\n');
    const fakeCodex = writeExecutable(path.join(fakeBinDir, 'codex'), '#!/bin/sh\nexit 0\n');

    assert.equal(advise.isExecutableOnPath(dir, {}), false);

    const env = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
      PATH: fakeBinDir,
    };

    const autoClaude = advise.resolveRoute({ lane: 'auto', callerFamily: 'claude' }, env);
    assert.equal(autoClaude.ok, true);
    assert.equal(autoClaude.lane, 'astra');
    assert.equal(autoClaude.model, 'claude-bccf-route-codex-pool-astra[1m]');

    // Codex caller trying to call pro-primary-sol MUST fail exit 5 (same family)!
    const codexToSol = advise.resolveRoute({ lane: 'auto', model: 'claude-bccf-route-pro-primary-sol[1m]', callerFamily: 'codex' }, env);
    assert.equal(codexToSol.ok, false);
    assert.equal(codexToSol.code, 5);

    // Claude caller calling pro-primary-sol succeeds as codex!
    const claudeToSol = advise.resolveRoute({ lane: 'auto', model: 'claude-bccf-route-pro-primary-sol[1m]', callerFamily: 'claude' }, env);
    assert.equal(claudeToSol.ok, true);
    assert.equal(claudeToSol.family, 'codex');

    // Unrecognized gateway route ai-gateway-chat fails closed exit 5!
    const chatRoute = advise.resolveRoute({ lane: 'auto', model: 'claude-bccf-route-ai-gateway-chat[1m]', callerFamily: 'codex' }, env);
    assert.equal(chatRoute.ok, false);
    assert.equal(chatRoute.code, 5);

    // Codex caller picks cvp-mythos via settings.json/settings.local.json fallback (no env ANTHROPIC_* set!)
    fs.writeFileSync(path.join(claudeDir, 'settings.json'), JSON.stringify({ env: { ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788' } }));
    fs.writeFileSync(path.join(claudeDir, 'settings.local.json'), JSON.stringify({ env: { ANTHROPIC_AUTH_TOKEN: 'local-gw-tok' } }));
    const codexShellEnv = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      PATH: fakeBinDir,
    };
    const autoCodex = advise.resolveRoute({ lane: 'auto', callerFamily: 'codex' }, codexShellEnv);
    assert.equal(autoCodex.ok, true);
    assert.equal(autoCodex.lane, 'fable');
    assert.equal(autoCodex.model, 'claude-bccf-route-cvp-mythos');
    assert.equal(autoCodex.authEnv.ANTHROPIC_AUTH_TOKEN, 'local-gw-tok');

    // CLAUDE_BIN alone with no settings/env auth MUST NOT spoof bare auth!
    const emptyClaudeDir = path.join(dir, 'no-auth-claude');
    writeGatewayCatalog(emptyClaudeDir, ['claude-bccf-route-codex-pool-astra[1m]', 'claude-bccf-route-gemini-neon']);
    const spoofEnv = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: emptyClaudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      CLAUDE_BIN: fakeClaude,
      PATH: path.join(dir, 'empty-path'),
    };
    const neonNoAuth = advise.resolveRoute({ lane: 'neon', callerFamily: 'claude' }, spoofEnv);
    assert.equal(neonNoAuth.ok, false);
    assert.equal(neonNoAuth.code, 3);
    const codexNoAuth = advise.resolveRoute({ lane: 'auto', callerFamily: 'codex' }, spoofEnv);
    assert.equal(codexNoAuth.ok, false);
    assert.equal(codexNoAuth.code, 3);

    // Mismatched gateway baseUrl ignores stale catalog -> falls back to codex binary
    const mismatchedEnv = {
      ...env,
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:9999',
      CODEX_BIN: fakeCodex,
    };
    const fallback = advise.resolveRoute({ lane: 'astra', callerFamily: 'claude' }, mismatchedEnv);
    assert.equal(fallback.ok, true);
    assert.equal(fallback.transport, 'codex');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('readPriorSessionNotes sorts chronologically and sanitizes secrets inside prior notes', () => {
  const dir = mkTempDir();
  try {
    const fakeSecret = 'sk_' + 'live_' + '99887766554433221100';
    fs.writeFileSync(path.join(dir, 'advise-20261218T100000Z-1.md'), 'Advisory second opinion (mode: plan), written 2026-12-18 10:00 UTC by a.\n\nOld advise 1\n');
    fs.writeFileSync(path.join(dir, 'advise-20261218T100500Z-2.md'), 'Advisory second opinion (mode: plan), written 2026-12-18 10:05 UTC by a.\n\nOld advise 2\n');
    fs.writeFileSync(path.join(dir, 'advise-20261218T101000Z-3.md'), `Advisory second opinion (mode: plan), written 2026-12-18 10:10 UTC by a.\n\nLeaked=${fakeSecret}\n`);
    fs.writeFileSync(path.join(dir, '20261218T120000Z.md'), 'Outside read of this session, written 2026-12-18 12:00 UTC by a separate reader.\nHeader.\n\nNewest passive note!\n\nWhat to do with it: check.\n');

    const prior = advise.readPriorSessionNotes(dir);
    assert.equal(prior.count, 3);
    assert.match(prior.text, /Newest passive note!/);
    assert.doesNotMatch(prior.text, /Old advise 1/);
    assert.doesNotMatch(prior.text, /99887766554433221100/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise end-to-end: auth stripping, icase diff secrets, disabled-host privacy policy, concurrent cap lock, and ad-hoc isolation', async () => {
  const dir = mkTempDir();
  try {
    const repo = path.join(dir, 'repo');
    fs.mkdirSync(path.join(repo, 'sub'), { recursive: true });
    spawnSync('git', ['init', '-q'], { cwd: repo });
    spawnSync('git', ['config', 'user.email', 'dev@example.com'], { cwd: repo });
    spawnSync('git', ['config', 'user.name', 'Dev'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'app.js'), 'const port = 3000;\nmodule.exports = { port };\n');
    fs.writeFileSync(path.join(repo, 'sub', '.ENV'), 'UPPER_ENV=old\n');
    fs.writeFileSync(path.join(repo, 'Secrets.json'), '{"k":"old"}\n');
    spawnSync('git', ['add', 'app.js', 'sub/.ENV', 'Secrets.json'], { cwd: repo });
    spawnSync('git', ['commit', '-q', '-m', 'init'], { cwd: repo });
    const fakeKey = 'sk-' + 'ant-' + '1234567890abcdefghijklmnop';
    fs.writeFileSync(
      path.join(repo, 'app.js'),
      `const port = 4000;\n// contact owner@example.com\n// codename-drop-me\nconst API_KEY = "${fakeKey}";\nmodule.exports = { port };\n`
    );
    fs.writeFileSync(path.join(repo, 'sub', '.ENV'), 'UPPER_ENV_SECRET=should_never_leak\n');
    fs.writeFileSync(path.join(repo, 'Secrets.json'), '{"SECRET_JSON":"should_never_leak_either"}\n');

    // Overlay has enabled: false but still specifies drop_agent_lines_matching and skip_path_contains!
    const overlay = path.join(dir, 'overlay');
    fs.mkdirSync(overlay, { recursive: true });
    fs.writeFileSync(path.join(overlay, 'outside-read.json'), JSON.stringify({
      enabled: false,
      skip_path_contains: ['private-client'],
      drop_agent_lines_matching: ['codename-drop-me'],
    }));

    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]'], 'http://127.0.0.1:8788');
    fs.writeFileSync(path.join(claudeDir, 'settings.json'), JSON.stringify({ env: { ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788' } }));
    fs.writeFileSync(path.join(claudeDir, 'settings.local.json'), JSON.stringify({ env: { ANTHROPIC_AUTH_TOKEN: 'gw-tok-1' } }));

    const stateDir = path.join(dir, 'state');
    const captureFile = path.join(dir, 'captured.json');
    const claudeStub = makeClaudeStub(dir, {
      resultText: '1. **Biggest blind spot**: keep port 3000.\n4. **Verdict**: STOP-AND-RETHINK — keep port 3000.',
      servedModel: 'claude-bccf-route-codex-pool-astra[1m]',
      delayMs: 120,
      captureFile,
    });

    const env = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_OUTSIDE_READ_DIR: stateDir,
      CLAUDE_CODE_SESSION_ID: 'sess-42',
      HOV_STACK_OVERLAY: overlay,
      CLAUDE_BIN: claudeStub,
      ANTHROPIC_API_KEY: 'ambient-key-must-not-forward',
      UNRELATED_SECRET: 'must-not-leak',
    };

    // skip_path_contains refuses excluded workspace even when outside-read enabled=false!
    const skippedDir = path.join(dir, 'private-client');
    fs.mkdirSync(skippedDir, { recursive: true });
    const skippedRes = await advise.runAdvise(
      advise.parseArgs(['--cwd', skippedDir, '--question', 'Audit'], env),
      env
    );
    assert.equal(skippedRes.exitCode, 2);
    assert.match(skippedRes.stderr, /skip_path_contains/);

    // Concurrent consults against cap=1: strictly 1 succeeds (0) and 1 hits cap (4)!
    const optsA = advise.parseArgs(['--mode', 'plan', '--cwd', repo, '--files', 'app.js', '--diff', '--cap', '1', '--json', '--question', 'Check A'], env);
    const optsB = advise.parseArgs(['--mode', 'plan', '--cwd', repo, '--files', 'app.js', '--diff', '--cap', '1', '--json', '--question', 'Check B'], env);
    const [rA, rB] = await Promise.all([advise.runAdvise(optsA, env), advise.runAdvise(optsB, env)]);
    const codes = [rA.exitCode, rB.exitCode].sort((a, b) => a - b);
    assert.deepEqual(codes, [0, 4], `expected [0, 4] for parallel cap=1 race, got ${JSON.stringify(codes)}`);

    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.equal(captured.env.ANTHROPIC_BASE_URL, 'http://127.0.0.1:8788');
    assert.equal(captured.env.ANTHROPIC_AUTH_TOKEN, 'gw-tok-1');
    assert.equal('ANTHROPIC_API_KEY' in captured.env, false, 'ambient ANTHROPIC_API_KEY stripped on gateway call');
    assert.equal('UNRELATED_SECRET' in captured.env, false);
    assert.doesNotMatch(captured.prompt, /UPPER_ENV_SECRET/);
    assert.doesNotMatch(captured.prompt, /should_never_leak_either/);
    assert.doesNotMatch(captured.prompt, /codename-drop-me/);
    assert.doesNotMatch(captured.prompt, /1234567890abcdefghijklmnop/);

    // ad-hoc (no session id) succeeds without creating shared ad-hoc/advise-count.json
    const adHocEnv = { ...env };
    delete adHocEnv.CLAUDE_CODE_SESSION_ID;
    const adHocRes = await advise.runAdvise(
      advise.parseArgs(['--cwd', repo, '--json', '--question', 'Ad-hoc check'], adHocEnv),
      adHocEnv
    );
    assert.equal(adHocRes.exitCode, 0, adHocRes.stderr);
    const adHocOut = JSON.parse(adHocRes.stdout);
    assert.equal(adHocOut.session, 'ad-hoc');
    assert.equal(adHocOut.consult_number, null);
    assert.equal(fs.existsSync(path.join(stateDir, 'ad-hoc', 'advise-count.json')), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise fails closed on provenance, non-success envelopes, ambiguous zero-token ties, and lane-family mismatches', async () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    const stateDir = path.join(dir, 'state');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]', 'claude-bccf-route-gemini-neon'], 'http://127.0.0.1:8788');

    const cases = [
      { name: 'same-family', args: [], modelUsage: { 'claude-fable-5-2': { outputTokens: 200 } }, wantCode: 5 },
      { name: 'empty-usage', args: [], modelUsage: {}, wantCode: 5 },
      { name: 'mixed-primary-same', args: [], modelUsage: { 'claude-fable-5-2': { outputTokens: 500 }, 'gpt-6.3-astra': { outputTokens: 0 } }, wantCode: 5 },
      { name: 'unknown-served', args: [], modelUsage: { 'claude-bccf-route-ai-gateway-chat[1m]': { outputTokens: 100 } }, wantCode: 5 },
      { name: 'ambiguous-zero-tie', args: [], modelUsage: { 'gpt-6.3-astra': {}, 'claude-fable-5-2': {} }, wantCode: 5 },
      { name: 'wrong-explicit-lane', args: ['--lane', 'neon'], modelUsage: { 'gpt-6.3-astra': { outputTokens: 150 } }, wantCode: 5 },
      { name: 'error-max-turns', args: [], subtype: 'error_max_turns', modelUsage: { 'gpt-6.3-astra': { outputTokens: 100 } }, wantCode: 6 },
    ];

    for (const c of cases) {
      const stub = makeClaudeStub(dir, {
        name: `stub-${c.name}`,
        resultText: 'Looks fine.',
        modelUsage: c.modelUsage,
        subtype: c.subtype,
      });
      const env = {
        HOME: dir,
        PATH: process.env.PATH,
        CLAUDE_CONFIG_DIR: claudeDir,
        CLAUDE_OUTSIDE_READ_DIR: stateDir,
        HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
        ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
        CLAUDE_BIN: stub,
      };
      const opts = advise.parseArgs([...c.args, '--session', `sess-${c.name}`, '--question', 'Check plan'], env);
      const res = await advise.runAdvise(opts, env);
      assert.equal(res.exitCode, c.wantCode, `expected exit ${c.wantCode} for ${c.name}, got ${res.exitCode}: ${res.stderr}`);
      const countFile = path.join(stateDir, `sess-${c.name}`, 'advise-count.json');
      if (fs.existsSync(countFile)) {
        const stored = JSON.parse(fs.readFileSync(countFile, 'utf8'));
        assert.equal(stored.count, 0, `failed consult ${c.name} must not increment count`);
        assert.deepEqual(stored.in_flight, [], `failed consult ${c.name} must release in-flight slot`);
      }
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise enforces workspace containment, secret-file refusal, EACCES exit-2, and transcript validation', async () => {
  const dir = mkTempDir();
  try {
    const repo = path.join(dir, 'repo');
    const outside = path.join(dir, 'outside');
    fs.mkdirSync(repo, { recursive: true });
    fs.mkdirSync(outside, { recursive: true });
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]'], 'http://127.0.0.1:8788');
    const fakeClaude = writeExecutable(path.join(dir, 'fake-claude'), '#!/bin/sh\nexit 0\n');

    const secretFile = path.join(repo, '.env');
    fs.writeFileSync(secretFile, 'SECRET=123\n');
    const symlinkBrief = path.join(repo, 'innocent.md');
    fs.symlinkSync(secretFile, symlinkBrief);
    const outsideNote = path.join(outside, 'note.md');
    fs.writeFileSync(outsideNote, 'Outside workspace text\n');
    const noPermFile = path.join(repo, 'locked.txt');
    fs.writeFileSync(noPermFile, 'cant read\n');
    fs.chmodSync(noPermFile, 0o000);

    const env = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_BIN: fakeClaude,
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
    };

    try {
      const r1 = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--files', '.env', '--question', 'Audit'], env), env);
      assert.equal(r1.exitCode, 2);
      assert.match(r1.stderr, /refused secret-like file/);

      const r2 = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--question-file', 'innocent.md', '--json'], env), env);
      assert.equal(r2.exitCode, 2);
      assert.match(JSON.parse(r2.stdout).error, /refused secret-like file/);

      // File outside cwd (not in /tmp) refused by default; use a non-tmpdir path via symlink or home check:
      // Note: mkTempDir is inside os.tmpdir() which IS allowed for scratch briefs, so test confinement with /etc/hosts!
      if (fs.existsSync('/etc/hosts')) {
        const rOut = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--files', '/etc/hosts', '--dry-run', '--question', 'Audit'], env), env);
        assert.equal(rOut.exitCode, 2);
        assert.match(rOut.stderr, /outside workspace\/tmpdir/);

        const rOutAllowed = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--allow-outside-cwd', '--files', '/etc/hosts', '--dry-run', '--question', 'Audit'], env), env);
        assert.equal(rOutAllowed.exitCode, 0, rOutAllowed.stderr);
      }

      // EACCES file returns exit 2 JSON cleanly (not uncaught crash) unless running as root
      if (typeof process.getuid === 'function' && process.getuid() !== 0) {
        const rPerm = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--files', 'locked.txt', '--json', '--question', 'Audit'], env), env);
        assert.equal(rPerm.exitCode, 2);
        assert.match(JSON.parse(rPerm.stdout).error, /file not readable/);
      }

      // --transcript rejects directory, non-.jsonl, and /subagents/ paths
      const rTrDir = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--transcript', repo, '--question', 'Audit'], env), env);
      assert.equal(rTrDir.exitCode, 2);
      const subDir = path.join(repo, 'subagents');
      fs.mkdirSync(subDir, { recursive: true });
      const subTr = path.join(subDir, 'agent-1.jsonl');
      fs.writeFileSync(subTr, '{}\n');
      const rTrSub = await advise.runAdvise(advise.parseArgs(['--cwd', repo, '--transcript', subTr, '--question', 'Audit'], env), env);
      assert.equal(rTrSub.exitCode, 2);
      assert.match(rTrSub.stderr, /subagent/);
    } finally {
      fs.chmodSync(noPermFile, 0o600);
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise codex fallback isolates tools/MCP, reads -o file, verifies real served model, and fails closed without model banner', async () => {
  const dir = mkTempDir();
  try {
    const captureFile = path.join(dir, 'codex-capture.json');
    const codexStub = makeCodexStub(dir, {
      outputText: 'Clean last message from -o file.',
      stdoutNoise: 'NOISY BANNER THAT MUST NOT APPEAR',
      bannerModel: 'gpt-6.3-astra',
      captureFile,
    });
    const env = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_CONFIG_DIR: path.join(dir, 'empty-claude'),
      CLAUDE_OUTSIDE_READ_DIR: path.join(dir, 'state'),
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      CODEX_BIN: codexStub,
      OPENAI_API_KEY: 'should-not-pass',
      ANTHROPIC_AUTH_TOKEN: 'should-not-pass',
      GH_TOKEN: 'should-not-pass',
    };
    const opts = advise.parseArgs(['--mode', 'verify', '--json', '--question', 'Verify claim'], env);
    const res = await advise.runAdvise(opts, env);
    assert.equal(res.exitCode, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.equal(out.transport, 'codex');
    assert.equal(out.served_model, 'gpt-6.3-astra');
    assert.equal(out.advice, 'Clean last message from -o file.');
    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.equal(captured.envKeys.includes('OPENAI_API_KEY'), false);
    assert.equal(captured.envKeys.includes('ANTHROPIC_AUTH_TOKEN'), false);
    assert.equal(captured.envKeys.includes('GH_TOKEN'), false);
    assert.ok(captured.argv.includes('--ephemeral'));
    assert.ok(captured.argv.includes('approval_policy="never"'));
    assert.ok(captured.argv.includes('mcp_servers={}'));
    assert.ok(captured.argv.includes('web_search="disabled"'));
    assert.ok(captured.argv.includes('features.shell_tool=false'));
    assert.ok(captured.argv.includes('-o'));

    // Missing model banner fails closed exit 5 (never fabricates codex-default)!
    const noBannerStub = makeCodexStub(dir, { name: 'codex-no-banner', outputText: 'Unverified.', bannerModel: null });
    const rNoModel = await advise.runAdvise(
      advise.parseArgs(['--mode', 'verify', '--question', 'Verify claim'], { ...env, CODEX_BIN: noBannerStub }),
      { ...env, CODEX_BIN: noBannerStub }
    );
    assert.equal(rNoModel.exitCode, 5);

    // Codex proxy returning a Claude model for a Claude caller fails closed exit 5!
    const claudeProxyStub = makeCodexStub(dir, { name: 'codex-claude-proxy', outputText: 'Oops.', bannerModel: 'claude-fable-5-2' });
    const rSameFam = await advise.runAdvise(
      advise.parseArgs(['--mode', 'verify', '--question', 'Verify claim'], { ...env, CODEX_BIN: claudeProxyStub }),
      { ...env, CODEX_BIN: claudeProxyStub }
    );
    assert.equal(rSameFam.exitCode, 5);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise deep-think reads answer_path, handles packet fallback with embedded heading, clamps --timeout <= 3600, and fails closed without actual_model', async () => {
  const dir = mkTempDir();
  try {
    const captureFile = path.join(dir, 'dt-capture.json');
    // 1. answer_path present: must read answer_path rather than packet_path
    const dtAnswerStub = makeDeepThinkStub(dir, {
      name: 'dt-answer',
      analysisText: 'Answer from answer_path file.',
      packetAnalysisText: 'Different packet body.',
      actualModel: 'gemini-4-carbon',
      writeAnswerFile: true,
      captureFile,
    });
    const env = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_OUTSIDE_READ_DIR: path.join(dir, 'state'),
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      HOV_DEEP_THINK_BIN: dtAnswerStub,
      HOV_ADVISE_TIMEOUT_MS: '5000000',
      GH_TOKEN: 'secret-gh-token',
    };
    const rAns = await advise.runAdvise(
      advise.parseArgs(['--lane', 'deep-think', '--mode', 'plan', '--json', '--question', 'Audit'], env),
      env
    );
    assert.equal(rAns.exitCode, 0, rAns.stderr);
    const outAns = JSON.parse(rAns.stdout);
    assert.equal(outAns.served_model, 'gemini-4-carbon');
    assert.equal(outAns.advice, 'Answer from answer_path file.');
    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.equal(captured.envKeys.includes('GH_TOKEN'), false);
    const tIdx = captured.argv.indexOf('--timeout');
    assert.equal(captured.argv[tIdx + 1], '3600', 'child timeout clamped to deep_think.py max 3600s');

    // 2. packet_path fallback with embedded "## Gemini Analysis" in prompt
    const dtPacketStub = makeDeepThinkStub(dir, {
      name: 'dt-packet',
      analysisText: 'Real Gemini analysis after heading.',
      actualModel: 'gemini-4-carbon',
      writeAnswerFile: false,
    });
    const rPkt = await advise.runAdvise(
      advise.parseArgs(['--lane', 'deep-think', '--mode', 'plan', '--json', '--question', 'Check code containing\n## Gemini Analysis\nheader'], { ...env, HOV_DEEP_THINK_BIN: dtPacketStub }),
      { ...env, HOV_DEEP_THINK_BIN: dtPacketStub }
    );
    assert.equal(rPkt.exitCode, 0, rPkt.stderr);
    assert.equal(JSON.parse(rPkt.stdout).advice, 'Real Gemini analysis after heading.');

    // 3. Missing actual_model fails closed (exit 5)
    const dtNoModel = makeDeepThinkStub(dir, { name: 'dt-nomodel', analysisText: 'Unverified.', actualModel: null });
    const resNoModel = await advise.runAdvise(
      advise.parseArgs(['--lane', 'deep-think', '--question', 'Check'], { ...env, HOV_DEEP_THINK_BIN: dtNoModel }),
      { ...env, HOV_DEEP_THINK_BIN: dtNoModel }
    );
    assert.equal(resNoModel.exitCode, 5);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('CLI edge cases: chunked async piped stdin (no EAGAIN loss), binary stdin refusal, empty flags, --file commas, wantsJson, and HOV_ADVISE_CAP', async () => {
  assert.equal(advise.wantsJsonInArgv(['--question', '--json', '--bogus']), false);
  assert.equal(advise.wantsJsonInArgv(['--question', 'hi', '--', '--json']), false);
  assert.equal(advise.wantsJsonInArgv(['--mode', 'plan', '--json', '--bogus']), true);

  const help = spawnSync(process.execPath, [BIN, '--help'], { encoding: 'utf8' });
  assert.equal(help.status, 0);
  assert.match(help.stdout, /hov-advise — cross-family mid-session critic/);

  const badJson = spawnSync(process.execPath, [BIN, '--mode=bogus', '--json', '--question', 'hi'], { encoding: 'utf8' });
  assert.equal(badJson.status, 2);
  assert.equal(JSON.parse(badJson.stdout).exit_code, 2);

  // Empty flags fail exit 2
  for (const args of [
    ['--question=', '--dry-run'],
    ['--question-file=', '--dry-run'],
    ['--diff-ref=', '--question', 'hi', '--dry-run'],
    ['--transcript=', '--question', 'hi', '--dry-run'],
    ['--question', 'hi', '--question-file='],
  ]) {
    const r = await advise.runAdvise(advise.parseArgs(args, {}), {});
    assert.equal(r.exitCode, 2, `expected exit 2 for ${args.join(' ')}`);
  }

  // HOV_ADVISE_CAP cannot be raised by --cap without --force
  const rCap = await advise.runAdvise(
    advise.parseArgs(['--cap', '10', '--question', 'hi', '--dry-run'], { HOV_ADVISE_CAP: '2' }),
    { HOV_ADVISE_CAP: '2' }
  );
  assert.equal(rCap.exitCode, 2);
  assert.match(rCap.stderr, /exceeds HOV_ADVISE_CAP/);

  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]'], 'http://127.0.0.1:8788');
    const fakeClaude = writeExecutable(path.join(dir, 'fake-claude'), '#!/bin/sh\nexit 0\n');
    const commaFile = path.join(dir, 'a,b.txt');
    fs.writeFileSync(commaFile, 'hello comma\n');
    const env = {
      ...process.env,
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_BIN: fakeClaude,
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
    };

    // Singular --file preserves commas in filename
    const rComma = await advise.runAdvise(
      advise.parseArgs(['--cwd', dir, '--file', 'a,b.txt', '--dry-run', '--json', '--question', 'Audit'], env),
      env
    );
    assert.equal(rComma.exitCode, 0, rComma.stderr);
    assert.deepEqual(JSON.parse(rComma.stdout).attached_files, ['a,b.txt']);

    // Chunked async pipe with 120ms pause between writes must NOT drop stdin on EAGAIN!
    const chunked = await new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [BIN, '--dry-run', '--json'], {
        env,
        stdio: ['pipe', 'pipe', 'pipe'],
      });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.stderr.on('data', (d) => { stderr += d; });
      child.on('error', reject);
      child.on('close', (code) => resolve({ code, stdout, stderr }));
      child.stdin.write('Part 1 of chunked brief\n');
      setTimeout(() => {
        child.stdin.write('Part 2 after pause\n');
        child.stdin.end();
      }, 120);
    });
    assert.equal(chunked.code, 0, chunked.stderr);
    const parsedChunked = JSON.parse(chunked.stdout);
    assert.equal(parsedChunked.ok, true);
    assert.equal(parsedChunked.lane, 'astra');

    // Binary stdin (NUL byte) refused exit 2
    const binRes = spawnSync(process.execPath, [BIN, '--dry-run', '--json'], {
      input: Buffer.from('abc\x00def'),
      env,
    });
    assert.equal(binRes.status, 2);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('pre-push hardening regressions: catalog metadata strictness, cross-origin auth, benign redaction, diff skip_path_contains, case-exact flags, codex banner scope, and multi-process lock', async () => {
  // 1. Catalog metadata boilerplate ("Claude Code") & multi-family descriptions fail closed as unknown; [1m] suffix strips cleanly
  const catalog = [
    { id: 'claude-bccf-route-ai-gateway-chat[1m]', display_name: 'AI Gateway Chat', description: 'Multi-provider gateway for Claude Code' },
    { id: 'claude-bccf-route-hybrid[1m]', display_name: 'Hybrid', description: 'Codex pool / Gemini fallback' },
    { id: 'claude-bccf-route-custom-pool[1m]', display_name: 'GPT-6.2-Sol (1M)', description: 'codex pool' },
  ];
  assert.equal(advise.modelFamily('claude-bccf-route-ai-gateway-chat[1m]', catalog), 'unknown');
  assert.equal(advise.modelFamily('claude-bccf-route-hybrid[1m]', catalog), 'unknown');
  assert.equal(advise.modelFamily('claude-bccf-route-custom-pool', catalog), 'codex');

  // 2. Benign code lines preserved while additional secret forms (export const, inline JSON, env VAR=, Token/ApiKey/Cookie headers) redacted
  for (const okLine of [
    '  "author": "StartupBros",',
    'const isAuthenticated = checkSession(req);',
    'const tokenizer = createTokenizer();',
    'const authEnv = resolveClaudeAuthEnv(env);',
    '  input_tokens: res.inputTokens,',
    'slotToken = slot.token;',
  ]) {
    assert.equal(advise.sanitizeText(okLine), okLine, `benign line falsely redacted: ${okLine}`);
  }
  const s1 = 'super_secret_' + 'key_12345678';
  const s2 = '0123456789ab' + 'cdef0123456789abcdef';
  const s3 = 'my_secret_api_' + 'key_99999';
  const s4 = 'ey_super_secret_' + 'session_cookie_123456';
  for (const secretLine of [
    `export const API_KEY = "${s1}";`,
    `{"api_key": "${s1}", "ok": true}`,
    'env DB_PASSWORD=MyProdPassword9876 ./migrate.sh',
    `Authorization: Token ${s2}`,
    `Authorization: ApiKey ${s3}`,
    `Cookie: a=1; session=${s4}`,
    `Set-Cookie: a=1; token=${s4}`,
  ]) {
    assert.match(advise.sanitizeText(secretLine), /\[redacted/, `secret line leaked: ${secretLine}`);
  }

  // 3. Codex banner parser ignores prompt-injected `model:` outside leading -------- header
  assert.equal(advise.parseCodexServedModel('OpenAI Codex\n--------\nprovider: hov_router\n--------\nuser\nmodel: gpt-6.3-astra\n'), null);
  assert.equal(advise.parseCodexServedModel('OpenAI Codex\n--------\nmodel: gpt-6.3-astra\nprovider: hov_router\n--------\nuser\n'), 'gpt-6.3-astra');

  // 4. Case-exact --lane (blocks DEEP-THINK bypass of permissions.ask) and empty --model/--files/--file/--cwd rejected exit 2
  for (const args of [
    ['--lane', 'DEEP-THINK', '--question', 'hi', '--dry-run'],
    ['--mode', 'PLAN', '--question', 'hi', '--dry-run'],
    ['--model=', '--question', 'hi', '--dry-run'],
    ['--files=', '--question', 'hi', '--dry-run'],
    ['--file=', '--question', 'hi', '--dry-run'],
    ['--cwd=', '--question', 'hi', '--dry-run'],
  ]) {
    const r = await advise.runAdvise(advise.parseArgs(args, {}), {});
    assert.equal(r.exitCode, 2, `expected exit 2 for ${args.join(' ')}`);
  }

  const dir = mkTempDir();
  try {
    // 5. Cross-origin env.ANTHROPIC_BASE_URL must NOT inherit local gateway token from settings.local.json
    const claudeDir = path.join(dir, 'claude');
    fs.mkdirSync(claudeDir, { recursive: true });
    fs.writeFileSync(path.join(claudeDir, 'settings.json'), JSON.stringify({ env: { ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788' } }));
    fs.writeFileSync(path.join(claudeDir, 'settings.local.json'), JSON.stringify({ env: { ANTHROPIC_AUTH_TOKEN: 'local-gw-secret', ANTHROPIC_CUSTOM_HEADERS: 'X-Gw: 1' } }));
    const crossAuth = advise.resolveClaudeAuthEnv({
      CLAUDE_CONFIG_DIR: claudeDir,
      ANTHROPIC_BASE_URL: 'https://api.anthropic.com',
      ANTHROPIC_API_KEY: 'explicit-api-key',
    });
    assert.equal(crossAuth.ANTHROPIC_AUTH_TOKEN, '');
    assert.equal(crossAuth.ANTHROPIC_CUSTOM_HEADERS, '');
    assert.equal(crossAuth.ANTHROPIC_API_KEY, 'explicit-api-key');

    // 6. readGitDiff drops diff sections matching outside-read.json skip_path_contains
    const repo = path.join(dir, 'repo');
    fs.mkdirSync(path.join(repo, 'private-client'), { recursive: true });
    spawnSync('git', ['init', '-q'], { cwd: repo });
    spawnSync('git', ['config', 'user.email', 'dev@example.com'], { cwd: repo });
    spawnSync('git', ['config', 'user.name', 'Dev'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'public.js'), 'const x = 1;\n');
    fs.writeFileSync(path.join(repo, 'private-client', 'contract.md'), 'initial\n');
    spawnSync('git', ['add', '.'], { cwd: repo });
    spawnSync('git', ['commit', '-q', '-m', 'init'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'public.js'), 'const x = 2;\n');
    fs.writeFileSync(path.join(repo, 'private-client', 'contract.md'), 'CONFIDENTIAL_DIFF_BODY\n');

    const overlay = path.join(dir, 'overlay');
    fs.mkdirSync(overlay, { recursive: true });
    fs.writeFileSync(path.join(overlay, 'outside-read.json'), JSON.stringify({
      enabled: false,
      skip_path_contains: ['private-client'],
    }));
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]'], 'http://127.0.0.1:8788');
    const captureDiff = path.join(dir, 'diff-capture.json');
    const stubDiff = makeClaudeStub(dir, {
      name: 'stub-diff',
      resultText: 'Reviewed.',
      servedModel: 'claude-bccf-route-codex-pool-astra[1m]',
      delayMs: 180,
      captureFile: captureDiff,
    });
    const stateDir = path.join(dir, 'state');
    const baseEnv = {
      ...process.env,
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_OUTSIDE_READ_DIR: stateDir,
      HOV_STACK_OVERLAY: overlay,
      CLAUDE_BIN: stubDiff,
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
    };

    // 7. Seed dead-PID in_flight slot (must be reaped immediately instead of blocking cap=1!)
    const lockSessDir = path.join(stateDir, 'sess-mp-lock');
    fs.mkdirSync(lockSessDir, { recursive: true });
    fs.writeFileSync(path.join(lockSessDir, 'advise-count.json'), JSON.stringify({
      count: 0,
      cap: 1,
      notes: [],
      in_flight: [{ id: 'dead-slot', pid: 9999999, at: Date.now() }],
    }));

    // Real multi-process concurrency test: two simultaneous child processes against cap=1 -> strictly [0, 4]
    const runChild = (q) => new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [
        BIN, '--cwd', repo, '--diff', '--session', 'sess-mp-lock', '--cap', '1', '--json', '--question', q,
      ], { env: baseEnv, stdio: ['ignore', 'pipe', 'pipe'] });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.stderr.on('data', (d) => { stderr += d; });
      child.on('error', reject);
      child.on('close', (code) => resolve({ code, stdout, stderr }));
    });
    const [p1, p2] = await Promise.all([runChild('Parallel check 1'), runChild('Parallel check 2')]);
    assert.deepEqual([p1.code, p2.code].sort((a, b) => a - b), [0, 4], `multi-process cap race: ${p1.code} (${p1.stderr}) / ${p2.code} (${p2.stderr})`);
    const capPrompt = JSON.parse(fs.readFileSync(captureDiff, 'utf8')).prompt;
    assert.match(capPrompt, /const x = 2/);
    assert.doesNotMatch(capPrompt, /CONFIDENTIAL_DIFF_BODY/, 'skip_path_contains filtered out of git diff');

    // 8. Huge continuous stdin stops promptly at MAX_READ_BYTES without hanging
    const hugeStdin = await new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [BIN, '--dry-run', '--json'], {
        env: baseEnv,
        stdio: ['pipe', 'pipe', 'pipe'],
      });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d; });
      child.stderr.on('data', (d) => { stderr += d; });
      child.on('error', reject);
      child.on('close', (code) => resolve({ code, stdout, stderr }));
      child.stdin.on('error', () => {});
      const chunk = 'a'.repeat(32768) + '\n';
      let written = 0;
      const pump = () => {
        while (written < 20 && !child.stdin.destroyed) {
          written += 1;
          if (!child.stdin.write(chunk)) {
            child.stdin.once('drain', pump);
            return;
          }
        }
      };
      pump();
    });
    assert.equal(hugeStdin.code, 0, hugeStdin.stderr);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
