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
  const sbSecret = 'sb_' + 'secret_' + 'Zq7-_x'.repeat(5);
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
    `curl with ${sbSecret} now`,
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
    'my$ecret!Pass', 'superpass123', 'user@example.com', sbSecret,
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

    // Codex caller picks fable first (followed by mythos, opus) via settings.json/settings.local.json fallback
    fs.writeFileSync(path.join(claudeDir, 'settings.json'), JSON.stringify({ env: { ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788' } }));
    fs.writeFileSync(path.join(claudeDir, 'settings.local.json'), JSON.stringify({ env: { ANTHROPIC_AUTH_TOKEN: 'local-gw-tok' } }));
    const codexShellEnv = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      AGY_BIN: path.join(dir, 'no-agy'),
      PATH: fakeBinDir,
    };
    const autoCodex = advise.resolveRoute({ lane: 'auto', callerFamily: 'codex' }, codexShellEnv);
    assert.equal(autoCodex.ok, true);
    assert.equal(autoCodex.lane, 'fable');
    assert.equal(autoCodex.model, 'fable');
    assert.equal(autoCodex.effort, 'xhigh');
    assert.deepEqual(autoCodex.candidates.map((c) => c.lane), ['fable', 'mythos', 'opus', 'neon']);
    assert.equal(autoCodex.candidates.find((c) => c.lane === 'opus').model, 'opus', 'opus lane uses version-free pooled alias, never single-account cvp-opus');
    assert.equal(autoCodex.authEnv.ANTHROPIC_AUTH_TOKEN, 'local-gw-tok');

    // CLAUDE_BIN alone with no settings/env auth MUST NOT spoof bare auth!
    const emptyClaudeDir = path.join(dir, 'no-auth-claude');
    writeGatewayCatalog(emptyClaudeDir, ['claude-bccf-route-codex-pool-astra[1m]', 'claude-bccf-route-gemini-neon']);
    const spoofEnv = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: emptyClaudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      CLAUDE_BIN: fakeClaude,
      AGY_BIN: path.join(dir, 'no-agy'),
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
      `const port = 4000;\n// contact owner@example.com\n// codename-drop-me\nconst API_KEY = "${fakeKey}";\nlog("x\\n${fakeKey}");\nmodule.exports = { port };\n`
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

    // A changed cwd must not turn an excluded session into a notes-only consult.
    const project = path.join(claudeDir, 'projects', 'private-client');
    const priorDir = path.join(stateDir, 'prior-session');
    fs.mkdirSync(project, { recursive: true });
    fs.mkdirSync(priorDir, { recursive: true });
    const transcript = path.join(project, 'prior-session.jsonl');
    fs.writeFileSync(transcript, '');
    fs.writeFileSync(path.join(priorDir, 'advise-20261218T100000Z-1.md'),
      'Advisory second opinion (mode: plan), written 2026-12-18 10:00 UTC by a.\n\nPrivate note\n');
    const ordinary = path.join(repo, 'ordinary.jsonl');
    fs.writeFileSync(ordinary, '');
    for (const [session, extra, args] of [
      ['prior-session', {}, []],
      ['', {}, ['--session', 'prior-session']],
      ['', { CLAUDE_TRANSCRIPT_PATH: transcript }, []],
      ['prior-session', {}, ['--transcript', ordinary]],
    ]) {
      const scoped = { ...env, CLAUDE_CODE_SESSION_ID: session, ...extra };
      const opts = advise.parseArgs(['--cwd', repo, '--question', 'Audit', '--dry-run', ...args], scoped);
      const result = await advise.runAdvise(opts, scoped);
      assert.equal(result.exitCode, 2, result.stdout);
      assert.match(result.stderr, /skip_path_contains/);
    }
    fs.unlinkSync(transcript);
    const missing = { ...env, CLAUDE_CODE_SESSION_ID: 'prior-session' };
    const dry = ['--cwd', repo, '--question', 'Audit', '--dry-run', '--json'];
    const absent = await advise.runAdvise(advise.parseArgs(dry, missing), missing);
    assert.equal(absent.exitCode, 0, absent.stderr);
    assert.equal(JSON.parse(absent.stdout).prior_notes, 0);
    const staleHint = { ...missing, CLAUDE_TRANSCRIPT_PATH: transcript };
    const refused = await advise.runAdvise(advise.parseArgs(dry, staleHint), staleHint);
    assert.equal(refused.exitCode, 2);
    const allowed = path.join(claudeDir, 'projects', 'ordinary');
    fs.mkdirSync(allowed);
    fs.writeFileSync(path.join(allowed, 'prior-session.jsonl'), '');
    const present = await advise.runAdvise(advise.parseArgs(dry, missing), missing);
    assert.equal(present.exitCode, 0, present.stderr);
    assert.equal(JSON.parse(present.stdout).prior_notes, 1);
    assert.ok(!fs.existsSync(captureFile));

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
        AGY_BIN: path.join(dir, 'no-agy'),
        CODEX_BIN: path.join(dir, 'no-codex'),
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

test('readGitDiff keeps a skipped path out of the diff whatever the git settings or the file name', () => {
  const dir = mkTempDir();
  const saved = { ...process.env };
  try {
    const inner = path.join(dir, 'inner');
    const repo = path.join(dir, 'repo');
    const git = (cwd, ...args) => {
      const r = spawnSync('git', ['-C', cwd, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
        '-c', 'protocol.file.allow=always', ...args], { encoding: 'utf8' });
      assert.equal(r.status, 0, r.stderr);
    };
    const write = (name, text) => {
      fs.mkdirSync(path.dirname(path.join(repo, name)), { recursive: true });
      fs.writeFileSync(path.join(repo, name), text);
    };
    for (const d of [inner, repo]) {
      fs.mkdirSync(d);
      git(d, 'init', '-q');
      git(d, 'commit', '-q', '--allow-empty', '-m', 'init');
    }
    git(repo, 'submodule', '--quiet', 'add', inner, 'private-client-sub');
    const secret = ['private-client/plan.md', 'private-client/caf\u00e9.md', 'private-client/tab\tname.md'];
    const open = ['public.md', 'caf\u00e9.md'];
    for (const name of [...secret, ...open]) write(name, 'old\n');
    git(repo, 'add', '-A');
    git(repo, 'commit', '-q', '-m', 'base');
    for (const name of secret) write(name, 'CONFIDENTIAL\n');
    for (const name of open) write(name, `new ${name}\n`);
    git(path.join(repo, 'private-client-sub'), 'commit', '-q', '--allow-empty', '-m', 'CONFIDENTIAL subject');

    for (const [key, value] of [['user.name', 't'], ['diff.noprefix', 'true'], ['diff.mnemonicPrefix', 'true'],
      ['diff.submodule', 'log'], ['diff.relative', 'true'], ['core.quotePath', 'true']]) {
      Object.assign(process.env, { GIT_CONFIG_COUNT: '1', GIT_CONFIG_KEY_0: key, GIT_CONFIG_VALUE_0: value });
      const { text, error } = advise.readGitDiff({ mode: 'auto' }, repo, [], ['private-client']);
      assert.equal(error, null);
      assert.doesNotMatch(text, /CONFIDENTIAL/, `${key}=${value} let a skipped path through`);
      for (const name of open) assert.ok(text.includes(`new ${name}`), `${key}=${value} dropped ${name}`);
    }

    // A conflict and a merge print `diff --cc x`, and paths come from the root even when cwd is a subfolder.
    const nested = path.join(dir, 'nested');
    fs.mkdirSync(path.join(nested, 'sub', 'private-client'), { recursive: true });
    const commitAll = (tag) => {
      fs.writeFileSync(path.join(nested, 'sub', 'private-client', 'plan.md'), `CONFIDENTIAL ${tag}\n`);
      fs.writeFileSync(path.join(nested, 'sub', 'public.md'), `open ${tag}\n`);
      git(nested, 'add', '-A');
      git(nested, 'commit', '-q', '-m', tag);
    };
    git(nested, 'init', '-q', '-b', 'main');
    commitAll('base');
    git(nested, 'checkout', '-q', '-b', 'other');
    commitAll('theirs');
    git(nested, 'checkout', '-q', 'main');
    commitAll('ours');
    const sub = path.join(nested, 'sub');
    const check = (label, spec) => {
      for (const skip of ['private-client', path.join(fs.realpathSync(sub), 'private-client')]) {
        const { text } = advise.readGitDiff(spec, sub, [], [skip]);
        assert.doesNotMatch(text, /CONFIDENTIAL/, `${label}: ${skip} was sent`);
        assert.match(text, /open ours/, `${label}: the public file was dropped`);
      }
    };
    check('plain diff from a subfolder', { mode: 'ref', ref: 'HEAD~' });
    spawnSync('git', ['-C', nested, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'merge', '-q', 'other']);
    assert.match(spawnSync('git', ['-C', nested, 'ls-files', '-u'], { encoding: 'utf8' }).stdout, /public\.md/, 'the merge conflicts');
    check('conflict', { mode: 'auto' });
    commitAll('merged');
    check('merge commit', { mode: 'ref', ref: 'HEAD^!' });
  } finally {
    for (const key of ['GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0']) {
      if (saved[key] === undefined) delete process.env[key];
      else process.env[key] = saved[key];
    }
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

function makeAgyStub(dir, {
  name = 'stub-agy',
  initModel = 'gemini-4-neon-xhigh',
  resultModel = null,
  status = 'SUCCESS',
  responseText = '1. **Biggest blind spot** — none.\n4. **Verdict** — PROCEED.',
  errorValue = '',
  toolSteps = [],
  usage = { input_tokens: 900, output_tokens: 120, thinking_tokens: 400 },
  sleepMs = 0,
  exitCode = 0,
  captureFile,
}) {
  const script = `#!${process.execPath}
'use strict';
const fs = require('node:fs');
const stdin = fs.readFileSync(0, 'utf8');
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: process.argv.slice(2), env: { HOV_AGY_ADAPTER: process.env.HOV_AGY_ADAPTER, HOV_ADVISE_CHILD: process.env.HOV_ADVISE_CHILD, ANTHROPIC_API_KEY: process.env.ANTHROPIC_API_KEY, HOV_AGY_BYPASS: process.env.HOV_AGY_BYPASS, ANTIGRAVITY_AGENT: process.env.ANTIGRAVITY_AGENT, FAKE_SECRET_KEY: process.env.FAKE_SECRET_KEY }, stdin }, null, 2));` : ''}
const finish = () => {
  if (${JSON.stringify(initModel)} !== null) {
    process.stdout.write(JSON.stringify({ event: 'init', init: { model: ${JSON.stringify(initModel)}, cwd: process.cwd() } }) + '\\n');
  }
  for (const step of ${JSON.stringify(toolSteps)}) {
    process.stdout.write(JSON.stringify({ event: 'step_update', step_update: step }) + '\\n');
  }
  const resultObj = {
    status: ${JSON.stringify(status)},
    response: ${JSON.stringify(responseText)},
    error: ${JSON.stringify(errorValue)},
    usage: ${JSON.stringify(usage)},
  };
  if (${JSON.stringify(resultModel)} !== null) resultObj.model = ${JSON.stringify(resultModel)};
  process.stdout.write(JSON.stringify({ event: 'result', result: resultObj }) + '\\n');
  process.exit(${exitCode});
};
if (${Number(sleepMs)} > 0) setTimeout(finish, ${Number(sleepMs)});
else finish();
`;
  return writeExecutable(path.join(dir, name), script);
}

test('agy neon transport, adapter sideRequests refusal, grok low effort, and auto runtime failover', async () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    const stateDir = path.join(dir, 'state');
    writeGatewayCatalog(claudeDir, [
      { id: 'claude-bccf-route-codex-pool-astra[1m]', display_name: 'GPT-6.3-Astra (1M)', description: 'codex pool · no fallback' },
      { id: 'claude-bccf-route-gemini-neon', display_name: 'gemini-4-neon', description: 'inference on agy-neon · helpers use claude-haiku-5-5 · subagents use claude-sonnet-5-6' },
      { id: 'claude-bccf-route-grok-primary', display_name: 'grok-4.7', description: 'grok only · no fallback' },
      { id: 'claude-bccf-route-cvp-opus', display_name: 'claude-opus-5-6', description: 'max-primary-bros only · no fallback' },
      { id: 'claude-bccf-route-cvp-mythos', display_name: 'Claude Mythos 5.2', description: 'max-primary-bros only · no fallback' },
    ], 'http://127.0.0.1:8788');

    const failClaude = makeClaudeStub(dir, {
      name: 'stub-claude-503',
      resultText: '503 Force-routed account unavailable: account_capacity_exhausted',
      servedModel: 'claude-bccf-route-codex-pool-astra[1m]',
      isError: true,
      exitCode: 1,
    });
    const agyCapture = path.join(dir, 'agy-capture.json');
    const okAgy = makeAgyStub(dir, { captureFile: agyCapture });
    const badAgySameFamily = makeAgyStub(dir, { name: 'stub-agy-same', initModel: 'claude-opus-5-5-high' });
    const badAgyNoInit = makeAgyStub(dir, { name: 'stub-agy-no-init', initModel: null });
    const badAgyResultMismatch = makeAgyStub(dir, { name: 'stub-agy-res-mismatch', initModel: 'gemini-4-neon-xhigh', resultModel: 'claude-opus-5-6' });
    const badAgyExecTool = makeAgyStub(dir, {
      name: 'stub-agy-exec-tool',
      toolSteps: [{ step_type: 'tool', state: 'DONE', tool_name: 'read_file', tool_info: { name: 'read_file', output: 'SECRET=1' } }],
    });
    const badAgyDeniedTool = makeAgyStub(dir, {
      name: 'stub-agy-denied-tool',
      toolSteps: [{ step_type: 'tool', state: 'DONE', tool_name: 'read_file', tool_info: { name: 'read_file', error: { type: 'DENIED', message: 'blocked' } } }],
    });
    const badAgyObjErr = makeAgyStub(dir, {
      name: 'stub-agy-obj-err',
      status: 'ERROR',
      responseText: '',
      errorValue: { code: 'QUOTA', message: 'quota exceeded on neon' },
    });
    const strUsageAgy = makeAgyStub(dir, {
      name: 'stub-agy-str-usage',
      usage: { input_tokens: '100', output_tokens: '25', thinking_tokens: '75' },
    });

    const baseEnv = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_OUTSIDE_READ_DIR: stateDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      ANTHROPIC_BASE_URL: 'http://127.0.0.1:8788',
      CLAUDE_BIN: failClaude,
      CODEX_BIN: path.join(dir, 'no-codex'),
      AGY_BIN: path.join(dir, 'no-agy'),
    };

    // 1. Adapter sideRequests route (helpers use claude-haiku-5-5) is refused via --model (exit 5) and --lane neon without agy (exit 3)
    const directRedirect = advise.resolveRoute({ lane: 'auto', model: 'claude-bccf-route-gemini-neon', callerFamily: 'claude' }, baseEnv);
    assert.equal(directRedirect.ok, false);
    assert.equal(directRedirect.code, 5);
    assert.match(directRedirect.reason, /redirects tool-less helper/);

    // Missing/stale catalog also fails closed on claude-bccf-route-gemini-* via tool-less claude transport
    const emptyCatDir = path.join(dir, 'claude-empty-cat');
    fs.mkdirSync(emptyCatDir, { recursive: true });
    const unverifiedGem = advise.resolveRoute(
      { lane: 'auto', model: 'claude-bccf-route-gemini-neon', callerFamily: 'claude' },
      { ...baseEnv, CLAUDE_CONFIG_DIR: emptyCatDir }
    );
    assert.equal(unverifiedGem.ok, false);
    assert.equal(unverifiedGem.code, 5);
    assert.match(unverifiedGem.reason, /cannot verify gateway route/);

    const neonNoAgy = advise.resolveRoute({ lane: 'neon', callerFamily: 'claude' }, baseEnv);
    assert.equal(neonNoAgy.ok, false);
    assert.equal(neonNoAgy.code, 3);
    assert.match(neonNoAgy.reason, /sideRequests/);

    // 2. Explicit --lane neon uses unmodified agy stream-json with --no-server, --settings lockdown, --effort xhigh, and stripped env
    const envWithAgy = {
      ...baseEnv,
      AGY_BIN: okAgy,
      ANTHROPIC_API_KEY: 'sk-ant-should-not-leak',
      HOV_AGY_BYPASS: 'allow',
      FAKE_SECRET_KEY: 'top-secret',
    };
    const neonRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--mode', 'plan', '--json', '--session', 'sess-agy-ok', '--question', 'Audit my plan'], envWithAgy),
      envWithAgy
    );
    assert.equal(neonRes.exitCode, 0, neonRes.stderr || neonRes.stdout);
    const neonJson = JSON.parse(neonRes.stdout);
    assert.equal(neonJson.transport, 'agy');
    assert.equal(neonJson.served_model, 'gemini-4-neon-xhigh');
    assert.equal(neonJson.input_tokens, 900);
    assert.equal(neonJson.output_tokens, 520);
    const cap = JSON.parse(fs.readFileSync(agyCapture, 'utf8'));
    assert.ok(cap.argv.includes('--model') && cap.argv.includes('gemini-4-neon-xhigh'));
    assert.ok(cap.argv.includes('--input-format') && cap.argv.includes('stream-json'));
    assert.ok(cap.argv.includes('--no-server'));
    assert.ok(cap.argv.includes('--disable-slash-commands'));
    assert.ok(cap.argv.includes('--sandbox'));
    assert.ok(cap.argv.includes('--mode') && cap.argv.includes('plan'));
    assert.equal(cap.argv[cap.argv.indexOf('--effort') + 1], 'xhigh');
    const settingsIdx = cap.argv.indexOf('--settings');
    assert.ok(settingsIdx >= 0, '--settings lockdown passed');
    const lockSettings = JSON.parse(cap.argv[settingsIdx + 1]);
    assert.equal(lockSettings.toolPermission, 'strict');
    assert.equal(lockSettings.allowNonWorkspaceAccess, false);
    assert.ok(lockSettings.permissions.deny.includes('read_file(*)'));
    assert.ok(lockSettings.permissions.deny.includes('mcp(*)'));
    assert.ok(lockSettings.permissions.deny.includes('command(*)'));
    assert.equal(cap.env.HOV_AGY_ADAPTER, '1');
    assert.equal(cap.env.HOV_ADVISE_CHILD, '1');
    assert.equal(cap.env.ANTHROPIC_API_KEY, undefined);
    assert.equal(cap.env.HOV_AGY_BYPASS, undefined);
    assert.equal(cap.env.FAKE_SECRET_KEY, undefined);
    const stdinEvent = JSON.parse(cap.stdin.trim());
    assert.equal(stdinEvent.event, 'user');
    assert.match(stdinEvent.message.content, /Audit my plan/);

    // 3. agy provenance & isolation fail closed: same-family, missing init, init/result mismatch, executed/denied tool calls, object error, numeric-string usage
    const sameFamRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgySameFamily }),
      { ...baseEnv, AGY_BIN: badAgySameFamily }
    );
    assert.equal(sameFamRes.exitCode, 5);
    const noInitRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgyNoInit }),
      { ...baseEnv, AGY_BIN: badAgyNoInit }
    );
    assert.equal(noInitRes.exitCode, 5);
    const mismatchRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgyResultMismatch }),
      { ...baseEnv, AGY_BIN: badAgyResultMismatch }
    );
    assert.equal(mismatchRes.exitCode, 5);
    assert.match(mismatchRes.stderr, /different families/);
    const execToolRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgyExecTool }),
      { ...baseEnv, AGY_BIN: badAgyExecTool }
    );
    assert.equal(execToolRes.exitCode, 5);
    assert.match(execToolRes.stderr, /isolation violation/);
    const deniedToolRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgyDeniedTool }),
      { ...baseEnv, AGY_BIN: badAgyDeniedTool }
    );
    assert.equal(deniedToolRes.exitCode, 6);
    assert.match(deniedToolRes.stderr, /attempted tool call/);
    const objErrRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--question', 'Check'], { ...baseEnv, AGY_BIN: badAgyObjErr }),
      { ...baseEnv, AGY_BIN: badAgyObjErr }
    );
    assert.equal(objErrRes.exitCode, 6);
    assert.match(objErrRes.stderr, /quota exceeded on neon/);
    const strUsageRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'neon', '--json', '--question', 'Check'], { ...baseEnv, AGY_BIN: strUsageAgy }),
      { ...baseEnv, AGY_BIN: strUsageAgy }
    );
    assert.equal(strUsageRes.exitCode, 0);
    assert.equal(JSON.parse(strUsageRes.stdout).output_tokens, 100);

    // 4. --lane auto runtime failover: astra 503 fails over cleanly to agy neon and records attempts[]
    const autoFailoverRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'auto', '--mode', 'stuck', '--json', '--session', 'sess-auto-failover', '--question', 'Why deadlock?'], envWithAgy),
      envWithAgy
    );
    assert.equal(autoFailoverRes.exitCode, 0, autoFailoverRes.stderr || autoFailoverRes.stdout);
    const autoJson = JSON.parse(autoFailoverRes.stdout);
    assert.equal(autoJson.lane, 'neon');
    assert.equal(autoJson.transport, 'agy');
    assert.equal(autoJson.attempts.length, 2);
    assert.equal(autoJson.attempts[0].lane, 'astra');
    assert.equal(autoJson.attempts[0].ok, false);
    assert.equal(autoJson.attempts[1].lane, 'neon');
    assert.equal(autoJson.attempts[1].ok, true);

    // 5. --lane auto enforces expected candidate family (no silent cross-family misroute to another family)
    const misroutedToGrok = makeClaudeStub(dir, {
      name: 'stub-misrouted-grok',
      resultText: 'Grok pretending to be fable.',
      servedModel: 'claude-bccf-route-grok-primary',
    });
    const autoMisrouteRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'auto', '--caller-family', 'codex', '--question', 'Audit'], { ...baseEnv, CLAUDE_BIN: misroutedToGrok }),
      { ...baseEnv, CLAUDE_BIN: misroutedToGrok }
    );
    assert.equal(autoMisrouteRes.exitCode, 5);
    assert.match(autoMisrouteRes.stderr, /expected "claude" but reply was served by/);

    // 6. Recursion guard (HOV_ADVISE_CHILD=1) and active agy caller detection (ANTIGRAVITY_CONVERSATION_ID)
    const recRes = await advise.runAdvise(
      advise.parseArgs(['--question', 'Nested'], { ...envWithAgy, HOV_ADVISE_CHILD: '1' }),
      { ...envWithAgy, HOV_ADVISE_CHILD: '1' }
    );
    assert.equal(recRes.exitCode, 2);
    assert.match(recRes.stderr, /cannot run recursively/);

    const agyCallerEnv = { ...envWithAgy, ANTIGRAVITY_AGENT: '1', ANTIGRAVITY_CONVERSATION_ID: 'conv-agy-1234' };
    const agyParsed = advise.parseArgs(['--lane', 'auto', '--question', 'Check'], agyCallerEnv);
    assert.equal(agyParsed.callerFamily, 'gemini');
    assert.equal(agyParsed.session, 'conv-agy-1234');
    // Inside agy, --lane neon fails same-family (exit 5), and even --allow-same-family refuses nested agy (exit 3)
    const nestedNeon = advise.resolveRoute({ lane: 'neon', callerFamily: 'gemini' }, agyCallerEnv);
    assert.equal(nestedNeon.ok, false);
    assert.equal(nestedNeon.code, 5);
    const nestedSame = advise.resolveRoute({ lane: 'neon', callerFamily: 'gemini', allowSameFamily: true }, agyCallerEnv);
    assert.equal(nestedSame.ok, false);
    assert.equal(nestedSame.code, 3);
    assert.match(nestedSame.reason, /nested headless agy is disallowed/);

    // 7. Aggregate wall-clock budget across --lane auto failover prevents N x timeout multiplication
    const slowAgy = makeAgyStub(dir, { name: 'stub-agy-slow', sleepMs: 5000 });
    const slowClaude = writeExecutable(path.join(dir, 'stub-claude-slow'), `#!${process.execPath}\nsetTimeout(() => process.exit(0), 5000);\n`);
    const t0 = Date.now();
    const budgetRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'auto', '--question', 'Timeout budget check'], {
        ...baseEnv,
        CLAUDE_BIN: slowClaude,
        AGY_BIN: slowAgy,
        HOV_ADVISE_TIMEOUT_MS: '700',
      }),
      { ...baseEnv, CLAUDE_BIN: slowClaude, AGY_BIN: slowAgy, HOV_ADVISE_TIMEOUT_MS: '700' }
    );
    const elapsedMs = Date.now() - t0;
    assert.equal(budgetRes.exitCode, 6);
    assert.ok(elapsedMs < 3000, `aggregate auto budget should finish near 700ms, took ${elapsedMs}ms`);

    // 8. Explicit --lane grok passes --effort low, --output-format stream-json, --thinking-display summarized, and active slow stream outlives stall watchdog
    const grokCapture = path.join(dir, 'grok-capture.json');
    const okGrok = makeClaudeStub(dir, {
      name: 'stub-grok',
      resultText: 'Grok critique.',
      servedModel: 'claude-bccf-route-grok-primary',
      captureFile: grokCapture,
    });
    const grokRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'grok', '--json', '--question', 'Quick verify'], { ...baseEnv, CLAUDE_BIN: okGrok }),
      { ...baseEnv, CLAUDE_BIN: okGrok }
    );
    assert.equal(grokRes.exitCode, 0, grokRes.stderr || grokRes.stdout);
    const grokArgv = JSON.parse(fs.readFileSync(grokCapture, 'utf8')).argv;
    assert.equal(grokArgv[grokArgv.indexOf('--effort') + 1], 'low');
    assert.equal(grokArgv[grokArgv.indexOf('--output-format') + 1], 'stream-json');
    assert.equal(grokArgv[grokArgv.indexOf('--thinking-display') + 1], 'summarized');

    // Active streaming on rung 1 (fable, codex caller) outlives the 60% stall watchdog under --lane auto, preserves chunk-split UTF-8, and forces CLAUDE_CODE_MAX_RETRIES=1
    const retriesCapture = path.join(dir, 'retries-capture.txt');
    const activeStreamClaude = writeExecutable(path.join(dir, 'stub-claude-active-stream'), `#!${process.execPath}
'use strict';
const fs = require('node:fs');
fs.writeFileSync(${JSON.stringify(retriesCapture)}, String(process.env.CLAUDE_CODE_MAX_RETRIES || ''));
let n = 0;
const iv = setInterval(() => {
  n += 1;
  process.stdout.write(JSON.stringify({ type: 'stream_event', event: { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: 't' + n } } }) + '\\n');
  if (n >= 10) {
    clearInterval(iv);
    const resBuf = Buffer.from(JSON.stringify({
      type: 'result',
      subtype: 'success',
      is_error: false,
      result: 'Slow healthy fable critique — verdict PROCEED.',
      usage: { input_tokens: 100, output_tokens: 30 },
      modelUsage: { 'claude-fable-5-2': { inputTokens: 100, outputTokens: 30 } },
    }) + '\\n', 'utf8');
    const cut = resBuf.indexOf(Buffer.from('—', 'utf8')) + 1;
    process.stdout.write(resBuf.subarray(0, cut));
    setTimeout(() => {
      process.stdout.write(resBuf.subarray(cut));
      process.exit(0);
    }, 15);
  }
}, 170);
`);
    const activeAutoRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'auto', '--caller-family', 'codex', '--json', '--question', 'Slow healthy test'], {
        ...baseEnv,
        CLAUDE_BIN: activeStreamClaude,
        AGY_BIN: okAgy,
        CLAUDE_CODE_MAX_RETRIES: '20',
        HOV_ADVISE_TIMEOUT_MS: '2600', // stall threshold = 1560ms; active stream runs ~1700ms (> 1560ms) with resets and ~900ms hard-cap headroom
      }),
      { ...baseEnv, CLAUDE_BIN: activeStreamClaude, AGY_BIN: okAgy, CLAUDE_CODE_MAX_RETRIES: '20', HOV_ADVISE_TIMEOUT_MS: '2600' }
    );
    assert.equal(activeAutoRes.exitCode, 0, activeAutoRes.stderr || activeAutoRes.stdout);
    const activeAutoJson = JSON.parse(activeAutoRes.stdout);
    assert.equal(activeAutoJson.lane, 'fable');
    assert.equal(activeAutoJson.served_model, 'claude-fable-5-2');
    assert.match(activeAutoJson.advice, /Slow healthy fable critique — verdict PROCEED\./);
    assert.ok(!activeAutoJson.advice.includes('\uFFFD'), 'multi-byte UTF-8 survives chunk split');
    assert.equal(fs.readFileSync(retriesCapture, 'utf8'), '1', 'callClaude forces CLAUDE_CODE_MAX_RETRIES=1');

    // Ping-only stalled fable fails over cleanly to rung 2 under --lane auto (separate stub since readerEnv strips arbitrary env flags)
    const stallFirstClaude = writeExecutable(path.join(dir, 'stub-claude-stall-first'), `#!${process.execPath}
'use strict';
const args = process.argv.slice(2);
const model = args[args.indexOf('--model') + 1] || '';
if (model === 'fable') {
  setInterval(() => {
    process.stdout.write(JSON.stringify({ type: 'stream_event', event: { type: 'ping' } }) + '\\n');
  }, 80);
  return;
}
process.stdout.write(JSON.stringify({
  type: 'result',
  subtype: 'success',
  is_error: false,
  result: 'Recovered on ' + model + ' — verdict PROCEED.',
  usage: { input_tokens: 100, output_tokens: 20 },
  modelUsage: { 'claude-opus-5-6': { inputTokens: 100, outputTokens: 20 } },
}) + '\\n');
process.exit(0);
`);
    const stallAutoRes = await advise.runAdvise(
      advise.parseArgs(['--lane', 'auto', '--caller-family', 'codex', '--json', '--question', 'Stall failover test'], {
        ...baseEnv,
        CLAUDE_BIN: stallFirstClaude,
        AGY_BIN: okAgy,
        HOV_ADVISE_TIMEOUT_MS: '1400', // stall threshold = 840ms -> fable stalls, mythos recovers cleanly
      }),
      { ...baseEnv, CLAUDE_BIN: stallFirstClaude, AGY_BIN: okAgy, HOV_ADVISE_TIMEOUT_MS: '1400' }
    );
    assert.equal(stallAutoRes.exitCode, 0, stallAutoRes.stderr || stallAutoRes.stdout);
    const stallAutoJson = JSON.parse(stallAutoRes.stdout);
    assert.equal(stallAutoJson.attempts.length, 2);
    assert.match(stallAutoJson.attempts[0].reason, /stalled with no progress/);
    assert.equal(stallAutoJson.attempts[1].ok, true);

    // 9. isAgyProgressEvent: counts text_delta / thinking_delta / thought_delta / DONE, ignores empty RUNNING heartbeats and user_input
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { thinking_delta: 'reasoning...' } }), true);
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { thought_delta: 'checking...' } }), true);
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { text_delta: 'hello' } }), true);
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { step_type: 'planner_response', state: 'RUNNING', text_delta: '' } }), false);
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { step_type: 'user_input', state: 'DONE' } }), false);
    assert.equal(advise.isAgyProgressEvent({ event: 'step_update', step_update: { step_type: 'agent_response', state: 'DONE' } }), true);
    assert.equal(advise.isAgyProgressEvent({ event: 'result', result: { status: 'SUCCESS' } }), true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
