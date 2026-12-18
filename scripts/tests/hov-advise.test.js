'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const BIN = path.resolve(__dirname, '../../bin/hov-advise');
const advise = require(BIN);

function mkTempDir(prefix = 'hov-advise-test-') {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

function writeExecutable(filePath, content) {
  fs.writeFileSync(filePath, content, { mode: 0o755 });
  return filePath;
}

function writeGatewayCatalog(dir, ids) {
  const cacheDir = path.join(dir, 'cache');
  fs.mkdirSync(cacheDir, { recursive: true });
  const file = path.join(cacheDir, 'gateway-models.json');
  fs.writeFileSync(file, JSON.stringify({ models: ids.map((id) => ({ id })) }));
  return file;
}

function makeClaudeStub(dir, { resultText, servedModel, modelUsage, isError = false, exitCode = 0, captureFile }) {
  const usageObj = modelUsage !== undefined
    ? modelUsage
    : (servedModel ? { [servedModel]: { inputTokens: 1500, outputTokens: 180 } } : {});
  const script = `#!/usr/bin/env node
'use strict';
const fs = require('node:fs');
const prompt = fs.readFileSync(0, 'utf8');
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: process.argv.slice(2), env: process.env, prompt }, null, 2));` : ''}
const envelope = {
  type: 'result',
  subtype: ${isError ? "'error'" : "'success'"},
  is_error: ${Boolean(isError)},
  result: ${JSON.stringify(resultText)},
  usage: { input_tokens: 1200, cache_read_input_tokens: 300, output_tokens: 180 },
  modelUsage: ${JSON.stringify(usageObj)},
};
process.stdout.write(JSON.stringify(envelope));
process.exit(${exitCode});
`;
  return writeExecutable(path.join(dir, 'stub-claude'), script);
}

function makeCodexStub(dir, { outputText, captureFile, exitCode = 0 }) {
  const script = `#!/usr/bin/env node
'use strict';
const fs = require('node:fs');
const prompt = fs.readFileSync(0, 'utf8');
${captureFile ? `fs.writeFileSync(${JSON.stringify(captureFile)}, JSON.stringify({ argv: process.argv.slice(2), envKeys: Object.keys(process.env), prompt }, null, 2));` : ''}
process.stdout.write(${JSON.stringify(outputText)});
process.exit(${exitCode});
`;
  return writeExecutable(path.join(dir, 'stub-codex'), script);
}

function makeDeepThinkStub(dir, { analysisText, actualModel = 'gemini-4-carbon', writeAnswerFile = true, state = 'succeeded', exitCode = 0, captureFile }) {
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
fs.writeFileSync(packetPath, '# Packet\\n\\n## Prompt\\n\\n' + promptText + '\\n\\n## Gemini Analysis\\n\\n' + ${JSON.stringify(analysisText)} + '\\n');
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
  return writeExecutable(path.join(dir, 'stub-deep-think'), script);
}

test('modelFamily classifies gateway aliases and bare slugs without boundary false positives', () => {
  assert.equal(advise.modelFamily('claude-bccf-route-codex-pool-astra[1m]'), 'codex');
  assert.equal(advise.modelFamily('claude-bccf-route-gemini-neon'), 'gemini');
  assert.equal(advise.modelFamily('claude-bccf-route-grok-primary'), 'grok');
  assert.equal(advise.modelFamily('claude-bccf-route-cvp-opus'), 'claude');
  assert.equal(advise.modelFamily('claude-fable-5-2'), 'claude');
  assert.equal(advise.modelFamily('claude-pro3'), 'claude');
  assert.equal(advise.modelFamily('claude-sol-v1'), 'claude');
  assert.equal(advise.modelFamily('gemini-4-carbon'), 'gemini');
  assert.equal(advise.modelFamily('gpt-6.3-astra'), 'codex');
  assert.equal(advise.modelFamily('o3-pro'), 'codex');
  assert.equal(advise.modelFamily('unknown-alias'), 'unknown');
  assert.equal(advise.modelFamily(''), 'unknown');
});

test('inferSessionId honors CLAUDE_CODE_SESSION_ID and CODEX_THREAD_ID and ignores invalid ambient ids', () => {
  assert.equal(advise.inferSessionId({ CLAUDE_CODE_SESSION_ID: 'sess-real-1' }), 'sess-real-1');
  assert.equal(advise.inferSessionId({ CODEX_THREAD_ID: 'codex-thread-9' }), 'codex-thread-9');
  assert.equal(advise.inferSessionId({ CLAUDE_CODE_SESSION_ID: '../escape' }), '');
  assert.equal(advise.parseArgs(['--question', 'q'], { CLAUDE_CODE_SESSION_ID: 'sess-real-1' }).session, 'sess-real-1');
});

test('isSecretPath blocks credential paths and allows safe templates and code', () => {
  assert.equal(advise.isSecretPath('/repo/.env'), true);
  assert.equal(advise.isSecretPath('/repo/.env.local'), true);
  assert.equal(advise.isSecretPath('/home/u/.config/slack-admin.env'), true);
  assert.equal(advise.isSecretPath('/home/u/.claude/.credentials.json'), true);
  assert.equal(advise.isSecretPath('/home/u/.config/gcloud/application_default_credentials.json'), true);
  assert.equal(advise.isSecretPath('/repo/.mcp.json'), true);
  assert.equal(advise.isSecretPath('/repo/certs/prod.pem'), true);
  assert.equal(advise.isSecretPath('/repo/keys/signing.key'), true);
  assert.equal(advise.isSecretPath('/home/u/.ssh/id_ed25519'), true);
  assert.equal(advise.isSecretPath('/home/u/.ssh/.env.example'), true);
  assert.equal(advise.isSecretPath('/home/u/.gemini/antigravity-cli/antigravity-oauth-token'), true);
  assert.equal(advise.isSecretPath('/repo/credentials.json'), true);

  assert.equal(advise.isSecretPath('/repo/.env.example'), false);
  assert.equal(advise.isSecretPath('/repo/src/token-counter.js'), false);
  assert.equal(advise.isSecretPath('/repo/hooks/lib/outside-read.js'), false);
});

test('sanitizeText redacts multi-line PEM blocks and common secret formats', () => {
  const pemBegin = '-----BEGIN ' + 'RSA PRIVATE KEY-----';
  const pemEnd = '-----END ' + 'RSA PRIVATE KEY-----';
  const stripeKey = 'sk_' + 'live_' + 'A1B2C3D4E5F6G7H8I9J0';
  const ghPat = 'github_' + 'pat_' + '11ABCDEFG22HIJKLMNOP33';
  const bearer = 'Authorization: Bearer ' + 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9';
  const dbUrl = 'postgres://' + 'admin:superpass123@db.example.com:5432/prod';
  const input = [
    'normal line',
    pemBegin,
    'MIIEpAIBAAKCAQEAtotallyfakekeybodyline1',
    'MIIEpAIBAAKCAQEAtotallyfakekeybodyline2',
    pemEnd,
    `stripe=${stripeKey}`,
    `gh=${ghPat}`,
    bearer,
    dbUrl,
    'contact user@example.com',
  ].join('\n');

  const clean = advise.sanitizeText(input);
  assert.match(clean, /normal line/);
  assert.match(clean, /\[redacted private key block\]/);
  assert.doesNotMatch(clean, /totallyfakekeybodyline1/);
  assert.doesNotMatch(clean, /totallyfakekeybodyline2/);
  assert.doesNotMatch(clean, /A1B2C3D4E5F6G7H8I9J0/);
  assert.doesNotMatch(clean, /11ABCDEFG22HIJKLMNOP33/);
  assert.doesNotMatch(clean, /eyJhbGciOiJIUzI1Ni/);
  assert.doesNotMatch(clean, /superpass123/);
  assert.doesNotMatch(clean, /user@example\.com/);
  assert.match(clean, /\[address\]/);
});

test('resolveRoute validates binaries, rejects directories/unknown/same-family, and handles missing claude', () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, [
      'claude-bccf-route-cvp-opus',
      'claude-bccf-route-codex-pool-astra[1m]',
      'claude-bccf-route-gemini-neon',
    ]);
    const fakeBinDir = path.join(dir, 'bin');
    fs.mkdirSync(fakeBinDir);
    const fakeClaude = writeExecutable(path.join(fakeBinDir, 'claude'), '#!/bin/sh\nexit 0\n');
    const fakeCodex = writeExecutable(path.join(fakeBinDir, 'codex'), '#!/bin/sh\nexit 0\n');

    // Directory is never executable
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
    assert.equal(autoClaude.transport, 'claude');

    const neon = advise.resolveRoute({ lane: 'neon', callerFamily: 'claude' }, env);
    assert.equal(neon.ok, true);
    assert.equal(neon.lane, 'neon');
    assert.equal(neon.model, 'claude-bccf-route-gemini-neon');

    const sameFamily = advise.resolveRoute({ lane: 'fable', callerFamily: 'claude' }, env);
    assert.equal(sameFamily.ok, false);
    assert.equal(sameFamily.code, 5);

    const unknownModel = advise.resolveRoute({ lane: 'auto', model: 'opaque-alias', callerFamily: 'claude' }, env);
    assert.equal(unknownModel.ok, false);
    assert.equal(unknownModel.code, 5);

    const sameAllowed = advise.resolveRoute({ lane: 'fable', callerFamily: 'claude', allowSameFamily: true }, env);
    assert.equal(sameAllowed.ok, true);
    assert.equal(sameAllowed.family, 'claude');

    const autoCodex = advise.resolveRoute({ lane: 'auto', callerFamily: 'codex' }, env);
    assert.equal(autoCodex.ok, true);
    assert.equal(autoCodex.lane, 'fable');
    assert.equal(autoCodex.family, 'claude');

    // Without claude binary, codex caller exits 3 (does NOT return neon claude transport!)
    const noClaudeEnv = {
      HOME: dir,
      CLAUDE_CONFIG_DIR: claudeDir,
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      PATH: path.join(dir, 'empty-path'),
      CODEX_BIN: fakeCodex,
    };
    const codexNoClaude = advise.resolveRoute({ lane: 'auto', callerFamily: 'codex' }, noClaudeEnv);
    assert.equal(codexNoClaude.ok, false);
    assert.equal(codexNoClaude.code, 3);

    // Without claude binary, claude caller on astra/auto falls back to codex binary
    const claudeFallback = advise.resolveRoute({ lane: 'astra', callerFamily: 'claude' }, noClaudeEnv);
    assert.equal(claudeFallback.ok, true);
    assert.equal(claudeFallback.transport, 'codex');

    // Keep unused warning quiet
    assert.ok(fakeClaude);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('readPriorSessionNotes sorts outside-read and advise notes chronologically, never dropping newer outside-read notes', () => {
  const dir = mkTempDir();
  try {
    fs.writeFileSync(path.join(dir, 'advise-20261218T100000Z-1.md'), 'Advisory second opinion (mode: plan), written 2026-12-18 10:00 UTC by a.\n\nOld advise 1\n');
    fs.writeFileSync(path.join(dir, 'advise-20261218T100500Z-2.md'), 'Advisory second opinion (mode: plan), written 2026-12-18 10:05 UTC by a.\n\nOld advise 2\n');
    fs.writeFileSync(path.join(dir, 'advise-20261218T101000Z-3.md'), 'Advisory second opinion (mode: plan), written 2026-12-18 10:10 UTC by a.\n\nOld advise 3\n');
    fs.writeFileSync(path.join(dir, '20261218T120000Z.md'), 'Outside read of this session, written 2026-12-18 12:00 UTC by a separate reader.\nHeader.\n\nNewest passive note!\n\nWhat to do with it: check.\n');

    const prior = advise.readPriorSessionNotes(dir);
    assert.equal(prior.count, 3);
    assert.match(prior.text, /Newest passive note!/);
    assert.doesNotMatch(prior.text, /Old advise 1/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise end-to-end via stub claude: CLAUDE_CODE_SESSION_ID, nested .env diff exclusion, transcript redaction, cap & shared memory', async () => {
  const dir = mkTempDir();
  try {
    const repo = path.join(dir, 'repo');
    fs.mkdirSync(path.join(repo, 'sub'), { recursive: true });
    spawnSync('git', ['init', '-q'], { cwd: repo });
    spawnSync('git', ['config', 'user.email', 'dev@example.com'], { cwd: repo });
    spawnSync('git', ['config', 'user.name', 'Dev'], { cwd: repo });
    fs.writeFileSync(path.join(repo, 'app.js'), 'const port = 3000;\nmodule.exports = { port };\n');
    fs.writeFileSync(path.join(repo, 'sub', '.env'), 'NORMAL_KEY=old\n');
    spawnSync('git', ['add', 'app.js', 'sub/.env'], { cwd: repo });
    spawnSync('git', ['commit', '-q', '-m', 'init'], { cwd: repo });
    const fakeKey = 'sk-' + 'ant-' + '1234567890abcdefghijklmnop';
    fs.writeFileSync(
      path.join(repo, 'app.js'),
      `const port = 4000;\n// contact owner@example.com\nconst API_KEY = "${fakeKey}";\nmodule.exports = { port };\n`
    );
    fs.writeFileSync(path.join(repo, 'sub', '.env'), 'NESTED_ENV_VALUE=should_never_appear_in_diff\n');

    const claudeDir = path.join(dir, 'claude');
    const projDir = path.join(claudeDir, 'projects', 'proj-1');
    fs.mkdirSync(projDir, { recursive: true });
    const transcript = path.join(projDir, 'sess-42.jsonl');
    const transcriptSecret = 'ghp_' + 'ZzYyXxWwVvUuTtSsRrQq1234';
    fs.writeFileSync(transcript, [
      JSON.stringify({
        type: 'user',
        timestamp: '2026-12-18T12:00:00.000Z',
        origin: { kind: 'human' },
        promptSource: 'typed',
        message: { role: 'user', content: 'Fix issue #42 without changing port defaults' },
      }),
      JSON.stringify({
        type: 'user',
        timestamp: '2026-12-18T12:00:30.000Z',
        origin: { kind: 'human' },
        promptSource: 'typed',
        message: { role: 'user', content: 'my passphrase is dont-leak-passphrase' },
      }),
      JSON.stringify({
        type: 'assistant',
        timestamp: '2026-12-18T12:01:00.000Z',
        message: {
          role: 'assistant',
          content: [
            { type: 'text', text: `Trying a port tweak with token ${transcriptSecret}.` },
            { type: 'tool_use', id: 'tu1', name: 'Bash', input: { command: 'node --test app.test.js' } },
          ],
        },
      }),
      JSON.stringify({
        type: 'user',
        timestamp: '2026-12-18T12:01:05.000Z',
        message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'tu1', is_error: true, content: 'FAIL' }] },
      }),
    ].join('\n') + '\n');

    const stateDir = path.join(dir, 'state');
    const sessionDir = path.join(stateDir, 'sess-42');
    fs.mkdirSync(sessionDir, { recursive: true });
    fs.writeFileSync(
      path.join(sessionDir, '20261218T115900Z.md'),
      'Outside read of this session, written 2026-12-18 11:59 UTC by a separate reader.\nHeader.\n\nEarlier passive gap note.\n\nWhat to do with it: check.\n'
    );

    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]']);
    const captureFile = path.join(dir, 'captured.json');
    const claudeStub = makeClaudeStub(dir, {
      resultText: '1. **Biggest blind spot**: changing port breaks the operator constraint.\n4. **Verdict**: STOP-AND-RETHINK — keep port 3000.',
      servedModel: 'claude-bccf-route-codex-pool-astra[1m]',
      captureFile,
    });

    const env = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_CONFIG_DIR: claudeDir,
      CLAUDE_OUTSIDE_READ_DIR: stateDir,
      CLAUDE_CODE_SESSION_ID: 'sess-42',
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      CLAUDE_BIN: claudeStub,
      UNRELATED_SECRET_SHOULD_NOT_LEAK: 'super-secret-value',
    };

    // Dry-run auto-discovers session + transcript via CLAUDE_CODE_SESSION_ID and never invokes stub
    const dryOpts = advise.parseArgs([
      '--mode=plan', '--cwd', repo, '--files', 'app.js', '--diff', '--dry-run', '--json', '--question', 'Should we bump port to 4000?',
    ], env);
    const dry = await advise.runAdvise(dryOpts, env);
    assert.equal(dry.exitCode, 0, dry.stderr);
    const dryJson = JSON.parse(dry.stdout);
    assert.equal(dryJson.session, 'sess-42');
    assert.equal(dryJson.has_diff, true);
    assert.equal(dryJson.has_anchors, true);
    assert.equal(dryJson.has_transcript, true);
    assert.equal(dryJson.prior_notes, 1);
    assert.equal(fs.existsSync(captureFile), false);

    // Live (stubbed) consult #1 with cap=1
    const opts1 = advise.parseArgs([
      '--mode', 'plan', '--cwd', repo, '--files', 'app.js', '--diff', '--cap', '1', '--json', '--question', 'Should we bump port to 4000?',
    ], env);
    const res1 = await advise.runAdvise(opts1, env);
    assert.equal(res1.exitCode, 0, res1.stderr);
    const out1 = JSON.parse(res1.stdout);
    assert.equal(out1.ok, true);
    assert.equal(out1.served_model, 'claude-bccf-route-codex-pool-astra[1m]');
    assert.equal(out1.consult_number, 1);
    assert.ok(fs.existsSync(out1.note_path));

    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.ok(captured.argv.includes('--bare'));
    assert.equal(captured.env.CLAUDE_CODE_DISABLE_CLAUDE_MDS, '1');
    assert.equal(captured.env.CLAUDE_CODE_DISABLE_ADVISOR_TOOL, '1');
    assert.equal(captured.env.CLAUDE_OUTSIDE_READ_CHILD, '1');
    assert.equal('UNRELATED_SECRET_SHOULD_NOT_LEAK' in captured.env, false);
    assert.match(captured.prompt, /Earlier passive gap note/);
    assert.match(captured.prompt, /\[tool-error\] node --test app\.test\.js/);
    assert.doesNotMatch(captured.prompt, /owner@example\.com/);
    assert.doesNotMatch(captured.prompt, /1234567890abcdefghijklmnop/);
    assert.doesNotMatch(captured.prompt, /NESTED_ENV_VALUE/);
    assert.doesNotMatch(captured.prompt, /dont-leak-passphrase/);
    assert.doesNotMatch(captured.prompt, /ZzYyXxWwVvUuTtSsRrQq1234/);
    // Part 2 trajectory appears before Part 2b anchors
    assert.ok(captured.prompt.indexOf('# Part 2.') < captured.prompt.indexOf('# Part 2b.'));

    // Consult #2 hits cap (exit 4)
    const opts2 = advise.parseArgs(['--mode', 'stuck', '--cwd', repo, '--cap', '1', '--question', 'Another question'], env);
    const res2 = await advise.runAdvise(opts2, env);
    assert.equal(res2.exitCode, 4);

    // Consult #2 with --force succeeds and sees prior advise note
    const opts3 = advise.parseArgs(['--mode', 'stuck', '--cwd', repo, '--cap', '1', '--force', '--question', 'Still stuck'], env);
    const res3 = await advise.runAdvise(opts3, env);
    assert.equal(res3.exitCode, 0, res3.stderr);
    const captured2 = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.match(captured2.prompt, /STOP-AND-RETHINK/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise fails closed on provenance mismatches (same-family, empty modelUsage, mixed primary same-family)', async () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    const stateDir = path.join(dir, 'state');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]']);

    const cases = [
      { name: 'same-family', modelUsage: { 'claude-fable-5-2': { outputTokens: 200 } } },
      { name: 'empty-usage', modelUsage: {} },
      { name: 'mixed-primary-same', modelUsage: { 'claude-fable-5-2': { outputTokens: 500 }, 'gpt-6.3-astra': { outputTokens: 0 } } },
      { name: 'unknown-served', modelUsage: { 'mystery-router': { outputTokens: 100 } } },
    ];

    for (const c of cases) {
      const stub = makeClaudeStub(dir, { resultText: 'Looks fine.', modelUsage: c.modelUsage });
      const env = {
        HOME: dir,
        PATH: process.env.PATH,
        CLAUDE_CONFIG_DIR: claudeDir,
        CLAUDE_OUTSIDE_READ_DIR: stateDir,
        HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
        CLAUDE_BIN: stub,
      };
      const opts = advise.parseArgs(['--session', `sess-${c.name}`, '--question', 'Check plan'], env);
      const res = await advise.runAdvise(opts, env);
      assert.equal(res.exitCode, 5, `expected exit 5 for ${c.name}, got ${res.exitCode}`);
      assert.equal(fs.existsSync(path.join(stateDir, `sess-${c.name}`, 'advise-count.json')), false);
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise refuses secret files and symlinks to secret files via both --files and --question-file', async () => {
  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]']);
    const fakeClaude = writeExecutable(path.join(dir, 'fake-claude'), '#!/bin/sh\nexit 0\n');
    const secretFile = path.join(dir, '.env');
    fs.writeFileSync(secretFile, 'SECRET=123\n');
    const symlinkBrief = path.join(dir, 'innocent.md');
    fs.symlinkSync(secretFile, symlinkBrief);

    const env = { HOME: dir, CLAUDE_CONFIG_DIR: claudeDir, CLAUDE_BIN: fakeClaude, HOV_STACK_OVERLAY: path.join(dir, 'no-overlay') };

    const r1 = await advise.runAdvise(advise.parseArgs(['--cwd', dir, '--files', '.env', '--question', 'Audit'], env), env);
    assert.equal(r1.exitCode, 2);
    assert.match(r1.stderr, /refused secret-like file/);

    const r2 = await advise.runAdvise(advise.parseArgs(['--cwd', dir, '--question-file', 'innocent.md', '--json'], env), env);
    assert.equal(r2.exitCode, 2);
    const j2 = JSON.parse(r2.stdout);
    assert.equal(j2.ok, false);
    assert.match(j2.error, /refused secret-like file/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise codex fallback uses allowlisted env (strips OPENAI_API_KEY, ANTHROPIC_AUTH_TOKEN, GH_TOKEN)', async () => {
  const dir = mkTempDir();
  try {
    const captureFile = path.join(dir, 'codex-capture.json');
    const codexStub = makeCodexStub(dir, { outputText: 'Codex direct second opinion.', captureFile });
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
    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.equal(captured.envKeys.includes('OPENAI_API_KEY'), false);
    assert.equal(captured.envKeys.includes('ANTHROPIC_AUTH_TOKEN'), false);
    assert.equal(captured.envKeys.includes('GH_TOKEN'), false);
    assert.ok(captured.argv.includes('read-only'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('runAdvise deep-think reads answer_path, handles embedded heading in prompt, strips secrets from env, and fails closed without actual_model', async () => {
  const dir = mkTempDir();
  try {
    const captureFile = path.join(dir, 'dt-capture.json');
    const dtStub = makeDeepThinkStub(dir, {
      analysisText: 'Real Gemini analysis after heading.',
      actualModel: 'gemini-4-carbon',
      writeAnswerFile: false,
      captureFile,
    });
    const env = {
      HOME: dir,
      PATH: process.env.PATH,
      CLAUDE_OUTSIDE_READ_DIR: path.join(dir, 'state'),
      HOV_STACK_OVERLAY: path.join(dir, 'no-overlay'),
      HOV_DEEP_THINK_BIN: dtStub,
      GH_TOKEN: 'secret-gh-token',
    };
    // Prompt embeds literal "## Gemini Analysis" to prove lastIndexOf does not slice inside prompt!
    const opts = advise.parseArgs(['--lane', 'deep-think', '--mode', 'plan', '--json', '--question', 'Check code containing\n## Gemini Analysis\nheader'], env);
    const res = await advise.runAdvise(opts, env);
    assert.equal(res.exitCode, 0, res.stderr);
    const out = JSON.parse(res.stdout);
    assert.equal(out.served_model, 'gemini-4-carbon');
    assert.equal(out.advice, 'Real Gemini analysis after heading.');
    const captured = JSON.parse(fs.readFileSync(captureFile, 'utf8'));
    assert.equal(captured.envKeys.includes('GH_TOKEN'), false);
    assert.ok(captured.argv.includes('--timeout'));

    // Missing actual_model fails closed (exit 5)
    const dtNoModel = makeDeepThinkStub(dir, { analysisText: 'Unverified.', actualModel: null });
    const resNoModel = await advise.runAdvise(
      advise.parseArgs(['--lane', 'deep-think', '--question', 'Check'], { ...env, HOV_DEEP_THINK_BIN: dtNoModel }),
      { ...env, HOV_DEEP_THINK_BIN: dtNoModel }
    );
    assert.equal(resNoModel.exitCode, 5);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('CLI executable supports --help, stdin, --flag=value, and emits JSON on exit-2 errors', () => {
  const help = spawnSync(process.execPath, [BIN, '--help'], { encoding: 'utf8' });
  assert.equal(help.status, 0);
  assert.match(help.stdout, /hov-advise — cross-family mid-session critic/);

  const badJson = spawnSync(process.execPath, [BIN, '--mode=bogus', '--json', '--question', 'hi'], { encoding: 'utf8' });
  assert.equal(badJson.status, 2);
  const parsedErr = JSON.parse(badJson.stdout);
  assert.equal(parsedErr.ok, false);
  assert.equal(parsedErr.exit_code, 2);

  const dir = mkTempDir();
  try {
    const claudeDir = path.join(dir, 'claude');
    writeGatewayCatalog(claudeDir, ['claude-bccf-route-codex-pool-astra[1m]']);
    const fakeClaude = writeExecutable(path.join(dir, 'fake-claude'), '#!/bin/sh\nexit 0\n');
    const dry = spawnSync(process.execPath, [BIN, '--dry-run', '--json'], {
      input: 'Piped question via stdin\n',
      encoding: 'utf8',
      env: { ...process.env, HOME: dir, CLAUDE_CONFIG_DIR: claudeDir, CLAUDE_BIN: fakeClaude, HOV_STACK_OVERLAY: path.join(dir, 'no-overlay') },
    });
    assert.equal(dry.status, 0, dry.stderr);
    const parsed = JSON.parse(dry.stdout);
    assert.equal(parsed.ok, true);
    assert.equal(parsed.dry_run, true);
    assert.equal(parsed.lane, 'astra');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
