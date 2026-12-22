'use strict';
/**
 * Unit, architectural-invariant, and drift-prevention tests for the modular
 * `lib/native/` engine (issue #1256).
 *
 * Covers:
 *   1. Declarative manifest (`lib/native/targets.json`) route bijection against
 *      all 3 runtime dispatchers (`--list`) and `hooks/bin/node-hook`'s POSIX
 *      dispatch table (eliminates silent route drift such as missing direct
 *      `PreToolUse/git-guard.js` routing).
 *   2. Standalone launcher parity guard (`plugins/papercut/hooks/run-hook.sh`
 *      vs `hooks/lib/native-dispatch.sh`).
 *   3. External `--manifest` loading, schema validation, and TypeScript
 *      `.js` -> `.ts` transitive dependency tracing.
 *   4. Concurrency lock (`lib/native/lock.js`): acquire/release, dead-PID
 *      recovery, and owner-token protection.
 *   5. Dependency-inversion proof (`lib/native/compilers/`, `store.js`,
 *      `builder.js`): end-to-end build, `--if-stale`, mid-build TOCTOU
 *      source-change abort, generation pruning, and `--eval` via a pluggable
 *      custom `CompilerBackend` (and live ScriptC `--eval` when cached).
 *   6. `hov_native_exec` zero-fork POSIX helper (native hit + Node fallback).
 */

const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const { buildEnv, mkTmp, rmTmp } = require('./lib/harness');
const manifestMod = require('../../lib/native/manifest');
const lockMod = require('../../lib/native/lock');
const storeMod = require('../../lib/native/store');
const compilersMod = require('../../lib/native/compilers');
const scriptcMod = require('../../lib/native/compilers/scriptc');
const builderMod = require('../../lib/native/builder');

const HOOKS_DIR = path.resolve(__dirname, '..');
const REPO_ROOT = path.resolve(HOOKS_DIR, '..');
const BUILD_CLI = path.join(REPO_ROOT, 'scripts', 'build-native.mjs');
const NODE_HOOK = path.join(HOOKS_DIR, 'bin', 'node-hook');
const DISPATCH_SH = path.join(HOOKS_DIR, 'lib', 'native-dispatch.sh');
const PAPERCUT_RUN_HOOK = path.join(REPO_ROOT, 'plugins', 'papercut', 'hooks', 'run-hook.sh');
const REAL_NODE = process.execPath;

const SHELLS = [['/bin/sh']];
if (fs.existsSync('/bin/bash')) SHELLS.push(['/bin/bash', '--posix']);

// ---------------------------------------------------------------------------
// 1. Route bijection, manifest-driven lookup & launcher anti-drift guards
// ---------------------------------------------------------------------------

test('bijection: targets.json --version and --list match all registered targets', () => {
  const manifest = manifestMod.loadManifest();
  assert.ok(manifest.listTargetIds().length >= 4, 'expected >=4 native targets');
  for (const id of manifest.listTargetIds()) {
    const target = manifest.getTarget(id);
    const rootDir = manifestMod.resolveTargetRoot(manifest.baseDir, target, { repoOnly: true });
    const entryAbs = path.join(rootDir, target.entryRel);

    const ver = spawnSync(REAL_NODE, [entryAbs, ...target.versionArgs], {
      env: buildEnv(),
      encoding: 'utf8',
    });
    assert.strictEqual(ver.status, 0, `${id} ${target.versionArgs.join(' ')} failed: ${ver.stderr}`);
    assert.ok(
      ver.stdout.includes(target.versionMatch),
      `${id} version output '${ver.stdout.trim()}' did not match '${target.versionMatch}'`
    );

    if (target.routes.length > 0) {
      const r = spawnSync(REAL_NODE, [entryAbs, '--list'], {
        env: buildEnv(),
        encoding: 'utf8',
      });
      assert.strictEqual(r.status, 0, `${id} --list failed: ${r.stderr}`);
      const runtimeSubs = r.stdout.trim().split('\n').filter(Boolean);
      const manifestSubs = target.routes.map((route) => route.subcommand);
      assert.deepStrictEqual(
        runtimeSubs,
        manifestSubs,
        `targets.json routes drifted from ${id} --list`
      );
    }
  }
});

test('manifest-driven routing: serializeTargetRoutes + hov_native_route_lookup resolve every node-hook route in sh & bash', () => {
  const manifest = manifestMod.loadManifest();
  const hovHooks = manifest.getTarget('hov-hooks');
  const serialized = manifestMod.serializeTargetRoutes(hovHooks);

  // Verify node-hook uses manifest-driven lookup (OCP: no hardcoded per-hook table).
  const launcherSrc = fs.readFileSync(NODE_HOOK, 'utf8');
  const tryIdx = launcherSrc.indexOf('_hn_try_native() {');
  assert.ok(tryIdx > 0, 'node-hook must define _hn_try_native()');
  const tryBlock = launcherSrc.slice(tryIdx);
  assert.ok(tryBlock.includes('hov_native_route_lookup'), 'node-hook must resolve routes via hov_native_route_lookup');
  assert.ok(!tryBlock.includes('gateway-models-refresh.js'), 'node-hook must not hardcode per-hook route arms');
  assert.ok(!tryBlock.includes('compact-preserve.js'), 'node-hook must not hardcode per-hook route arms');

  const tmp = mkTmp('native-route-lookup-');
  try {
    fs.writeFileSync(path.join(tmp, 'routes'), serialized);
    const nodeHookRoutes = hovHooks.routes.filter((r) => r.launcher === 'node-hook');
    assert.ok(nodeHookRoutes.length >= 22, `expected >=22 node-hook routes, got ${nodeHookRoutes.length}`);

    const probeSh = path.join(tmp, 'probe.sh');
    fs.writeFileSync(
      probeSh,
      `#!/bin/sh\n. ${JSON.stringify(DISPATCH_SH)}\nif hov_native_route_lookup "$1" "$2" "$3"; then\n  printf 'OK:%s:%s\\n' "$_HOV_NATIVE_SUBCMD" "$_HOV_NATIVE_FLAGS"\nelse\n  printf 'MISS\\n'\n  exit 1\nfi\n`,
      { mode: 0o755 }
    );

    for (const sh of SHELLS) {
      for (const route of nodeHookRoutes) {
        let kind;
        let key;
        if (route.flagWrap) {
          kind = 'flagWrap';
          key = `${route.flagWrap.hookId}|${route.flagWrap.script}|${route.flagWrap.profiles}`;
        } else if (Array.isArray(route.entryArgs) && route.entryArgs.length > 0) {
          kind = 'entryArgs';
          key = `${hovHooks.entryRel}|${route.entryArgs.join('|')}`;
        } else {
          kind = 'script';
          key = route.script;
        }
        const wantFlags = route.needsNodeBin ? 'node_bin' : '';
        const res = spawnSync(sh[0], [...sh.slice(1), probeSh, tmp, kind, key], {
          env: buildEnv(),
          encoding: 'utf8',
        });
        assert.strictEqual(res.status, 0, `${sh.join(' ')} ${route.subcommand}: ${res.stderr}`);
        assert.strictEqual(
          res.stdout.trim(),
          `OK:${route.subcommand}:${wantFlags}`,
          `${sh.join(' ')} route lookup mismatch for ${route.subcommand}`
        );
      }

      // Unknown route must miss cleanly.
      const miss = spawnSync(sh[0], [...sh.slice(1), probeSh, tmp, 'script', 'PreToolUse/does-not-exist.js'], {
        env: buildEnv(),
        encoding: 'utf8',
      });
      assert.strictEqual(miss.status, 1);
      assert.strictEqual(miss.stdout.trim(), 'MISS');
    }
  } finally {
    rmTmp(tmp);
  }
});

test('bijection: every papercut-hooks route in targets.json is wired in plugins/papercut/hooks/run-hook.sh', () => {
  const manifest = manifestMod.loadManifest();
  const papercut = manifest.getTarget('papercut-hooks');
  const launcherSrc = fs.readFileSync(PAPERCUT_RUN_HOOK, 'utf8');
  for (const route of papercut.routes) {
    assert.ok(
      launcherSrc.includes(`*/${route.script})`),
      `papercut run-hook.sh missing case arm for ${route.script}`
    );
    assert.ok(
      launcherSrc.includes(`_pc_sub=${route.subcommand}`),
      `papercut run-hook.sh missing subcommand assignment for ${route.subcommand}`
    );
  }
});

test('standalone launcher parity: papercut run-hook.sh stays aligned with hooks/lib/native-dispatch.sh', () => {
  const shared = fs.readFileSync(DISPATCH_SH, 'utf8');
  const standalone = fs.readFileSync(PAPERCUT_RUN_HOOK, 'utf8');

  const requiredSharedTokens = [
    '0 | false | FALSE | off | OFF | no | NO',
    '*/mise/shims | */mise/shims/ | */.asdf/shims | */.asdf/shims/ | */asdf/shims | */asdf/shims/',
    '/mnt/*',
    '-ef',
    '-nt',
    '.current',
  ];
  for (const token of requiredSharedTokens) {
    assert.ok(shared.includes(token), `native-dispatch.sh missing invariant token: ${token}`);
    assert.ok(standalone.includes(token), `papercut run-hook.sh drifted from native-dispatch.sh (missing: ${token})`);
  }
});

// ---------------------------------------------------------------------------
// 2. External --manifest & TypeScript dependency tracing
// ---------------------------------------------------------------------------

test('manifest: supports external hov-native.manifest.v1 and TypeScript .js -> .ts tracing', () => {
  const tmp = mkTmp('native-ext-manifest-');
  try {
    fs.mkdirSync(path.join(tmp, 'src'), { recursive: true });
    fs.writeFileSync(
      path.join(tmp, 'src', 'math.ts'),
      'export function add(a: number, b: number): number { return a + b; }\n'
    );
    fs.writeFileSync(
      path.join(tmp, 'src', 'entry.ts'),
      "import { add } from './math.js';\n// import { fake } from './commented.js';\nconsole.log(add(1, 2));\n"
    );
    const manifestFile = path.join(tmp, 'native.manifest.json');
    fs.writeFileSync(
      manifestFile,
      JSON.stringify({
        schema: manifestMod.MANIFEST_SCHEMA,
        compiler: { name: 'scriptc', version: '0.5.2', archives: {} },
        targets: [
          {
            id: 'mini-ts',
            description: 'External TS test target',
            rootRel: 'src',
            entryRel: 'entry.ts',
          },
        ],
      }, null, 2)
    );

    const m = manifestMod.loadManifest(manifestFile);
    assert.strictEqual(m.baseDir, fs.realpathSync(tmp));
    assert.deepStrictEqual(m.listTargetIds(), ['mini-ts']);
    const rootDir = manifestMod.resolveTargetRoot(m.baseDir, m.getTarget('mini-ts'));
    const traced = manifestMod.traceTargetSources(rootDir, 'entry.ts');
    assert.deepStrictEqual(traced, ['entry.ts', 'math.ts']);

    const listRes = spawnSync(REAL_NODE, [BUILD_CLI, '--manifest', manifestFile, '--list', '--json'], {
      env: buildEnv(),
      encoding: 'utf8',
    });
    assert.strictEqual(listRes.status, 0, listRes.stderr);
    const listed = JSON.parse(listRes.stdout);
    assert.strictEqual(listed.targets.length, 1);
    assert.strictEqual(listed.targets[0].id, 'mini-ts');
    assert.strictEqual(listed.targets[0].sourceFiles, 2);
  } finally {
    rmTmp(tmp);
  }
});

test('manifest: rejects invalid schema, missing fields, and duplicate target ids', () => {
  assert.throws(
    () => manifestMod.parseManifestObject({ schema: 'wrong.v0' }, 'test'),
    /unsupported native manifest schema/
  );
  assert.throws(
    () => manifestMod.parseManifestObject({
      schema: manifestMod.MANIFEST_SCHEMA,
      compiler: { name: 'scriptc', version: '0.5.2' },
      targets: [
        { id: 'dup', rootRel: 'a', entryRel: 'a.js' },
        { id: 'dup', rootRel: 'b', entryRel: 'b.js' },
      ],
    }, 'test'),
    /duplicate target id/
  );
});

// ---------------------------------------------------------------------------
// 3. Concurrency lock (dead-PID recovery + owner-token safety)
// ---------------------------------------------------------------------------

test('lock: acquires, recovers dead-PID stale locks, and prevents stale token release', () => {
  const tmp = mkTmp('native-lock-');
  try {
    const lockDir = path.join(tmp, 'target.build.lock');
    // Plant a dead-PID stale lock older than deadPidGraceMs.
    fs.mkdirSync(lockDir, { recursive: true });
    fs.writeFileSync(
      path.join(lockDir, 'owner.json'),
      JSON.stringify({ token: 'dead-token', pid: 99999999, host: require('node:os').hostname(), at: Date.now() - 5000 })
    );
    const oldTime = new Date(Date.now() - 5000);
    fs.utimesSync(lockDir, oldTime, oldTime);

    const acquired = lockMod.acquireBuildLock(lockDir, { waitMs: 2000, deadPidGraceMs: 100 });
    assert.ok(acquired.token && acquired.token !== 'dead-token');
    assert.ok(fs.existsSync(lockDir));

    // A local compiler can outlive the TTL. A second build must not take its lock.
    const beforeTTL = new Date(Date.now() - lockMod.DEFAULT_LOCK_STALE_MS - 1000);
    fs.utimesSync(lockDir, beforeTTL, beforeTTL);
    assert.throws(() => lockMod.acquireBuildLock(lockDir, { waitMs: 0 }), /timed out waiting/);

    // Releasing with a wrong token must NOT remove the live lock.
    lockMod.releaseBuildLock({ lockDir, token: 'wrong-token' });
    assert.ok(fs.existsSync(lockDir), 'mismatched token must not release live lock');

    // Releasing with the real token removes it cleanly.
    lockMod.releaseBuildLock(acquired);
    assert.strictEqual(fs.existsSync(lockDir), false);
  } finally {
    rmTmp(tmp);
  }
});

// ---------------------------------------------------------------------------
// 4. DIP proof: pluggable custom CompilerBackend + atomic store + TOCTOU + --eval
// ---------------------------------------------------------------------------

test('DIP: pluggable CompilerBackend builds, caches --if-stale, aborts on mid-build edit, prunes, and runs evalCandidate', () => {
  const tmp = mkTmp('native-dip-');
  try {
    const srcDir = path.join(tmp, 'src');
    const binDir = path.join(tmp, 'bin');
    fs.mkdirSync(srcDir, { recursive: true });
    const entryFile = path.join(srcDir, 'hello.js');
    fs.writeFileSync(
      entryFile,
      "if (process.argv[2] === '--version') console.log('demo-target 1'); else console.log('hi:' + (process.argv[2] || ''));\n"
    );

    let compileCount = 0;
    let mutateDuringCompile = false;
    const mockCompiler = Object.freeze({
      name: 'mock-aot',
      version: '1.0.0',
      fingerprint: () => 'mock-aot:1.0.0',
      ensure: () => ({ compilerBin: 'mock' }),
      preflight: () => ({ ok: true, status: 0, stdout: '', stderr: '', staticPct: 100, deferredSites: 0 }),
      compile: ({ entryPath, outBinPath }) => {
        compileCount += 1;
        if (mutateDuringCompile) {
          fs.appendFileSync(entryPath, '// mid-build edit\n');
        }
        // Emit a tiny executable shell wrapper invoking real node so behavior matches oracle.
        fs.writeFileSync(
          outBinPath,
          `#!/bin/sh\nexec ${JSON.stringify(REAL_NODE)} ${JSON.stringify(entryPath)} "$@"\n`,
          { mode: 0o755 }
        );
        return {
          compileMs: 1,
          linkMs: 1,
          linker: 'mock-ld',
          targetTriple: 'test-host',
          binaryBytes: fs.statSync(outBinPath).size,
        };
      },
    });

    compilersMod.registerCompiler('mock-aot', () => mockCompiler);
    const created = compilersMod.createCompiler({ name: 'mock-aot', version: '1.0.0' });
    assert.strictEqual(created.name, 'mock-aot');

    const manifestFile = path.join(tmp, 'manifest.json');
    fs.writeFileSync(
      manifestFile,
      JSON.stringify({
        schema: manifestMod.MANIFEST_SCHEMA,
        compiler: { name: 'mock-aot', version: '1.0.0' },
        targets: [{ id: 'demo-target', rootRel: 'src', entryRel: 'hello.js', versionMatch: 'demo-target' }],
      })
    );
    const manifest = manifestMod.loadManifest(manifestFile);
    const target = manifest.getTarget('demo-target');
    const opts = { binDir, binDirExplicit: true, ifStale: true, optimization: 'release', strip: false, json: true };
    const ctx = { manifest, compiler: mockCompiler, opts, toolState: mockCompiler.ensure(opts) };

    // Initial build succeeds, publishes routes + native-dispatch.sh, and passes verifyGeneration.
    const r1 = builderMod.buildTarget(target, ctx);
    assert.strictEqual(r1.status, 'built');
    assert.strictEqual(compileCount, 1);
    const chk1 = builderMod.checkTarget(target, ctx);
    assert.strictEqual(chk1.ok, true, chk1.reasons.join('; '));
    const genDir1 = fs.readFileSync(`${r1.outPath}.current`, 'utf8').trim();
    assert.ok(fs.existsSync(path.join(genDir1, 'routes')), 'generation must include routes artifact');
    assert.ok(fs.existsSync(path.join(binDir, 'native-dispatch.sh')), 'binDir must publish shared native-dispatch.sh');

    // A build with statements that would throw when they run stops before it compiles.
    const uncompiled = { ...mockCompiler, preflight: () => ({ ok: true, status: 0, stdout: '', stderr: '', deferredSites: 2 }) };
    assert.throws(
      () => builderMod.buildTarget(target, { ...ctx, compiler: uncompiled, opts: { ...opts, ifStale: false } }),
      /left 2 statement\(s\) uncompiled/
    );
    assert.strictEqual(compileCount, 1);

    // Drifting routes sidecar or removing shared native-dispatch.sh marks target stale and --if-stale repairs it.
    fs.writeFileSync(path.join(genDir1, 'routes'), 'script\tstale.js\tstale\t-\n');
    const chkStaleRoutes = builderMod.checkTarget(target, ctx);
    assert.strictEqual(chkStaleRoutes.ok, false);
    assert.ok(chkStaleRoutes.reasons.some((msg) => /route table stale/.test(msg)));
    fs.writeFileSync(path.join(genDir1, 'routes'), manifestMod.serializeTargetRoutes(target));

    fs.unlinkSync(path.join(binDir, 'native-dispatch.sh'));
    const chkMissingDisp = builderMod.checkTarget(target, ctx);
    assert.strictEqual(chkMissingDisp.ok, false);
    assert.ok(chkMissingDisp.reasons.some((msg) => /shared dispatch runtime missing/.test(msg)));
    storeMod.syncDispatchRuntime(binDir);
    assert.strictEqual(builderMod.checkTarget(target, ctx).ok, true);

    // Idempotent --if-stale skips rebuild completely.
    const r2 = builderMod.buildTarget(target, ctx);
    assert.strictEqual(r2.status, 'up-to-date');
    assert.strictEqual(compileCount, 1);

    // Mid-build source mutation must abort publication and leave previous generation intact.
    const prevPtr = fs.readFileSync(`${r1.outPath}.current`, 'utf8').trim();
    mutateDuringCompile = true;
    assert.throws(
      () => builderMod.buildTarget(target, { ...ctx, opts: { ...opts, ifStale: false } }),
      /source changed during build/
    );
    mutateDuringCompile = false;
    assert.strictEqual(fs.readFileSync(`${r1.outPath}.current`, 'utf8').trim(), prevPtr);

    // Subsequent clean rebuild publishes new generation and prunes older ones (keeps <= 2 gens).
    const r3 = builderMod.buildTarget(target, ctx);
    assert.strictEqual(r3.status, 'built');
    const r4 = builderMod.buildTarget(target, { ...ctx, opts: { ...opts, ifStale: false } });
    assert.strictEqual(r4.status, 'built');
    const gens = fs.readdirSync(binDir).filter((n) => n.startsWith('.demo-target.gen-'));
    assert.ok(gens.length <= 2, `expected <=2 kept generations, found ${gens.length}`);

    // evalCandidate runs differential parity + wall-time summary cleanly.
    const ev = builderMod.evalCandidate({
      entryPath: entryFile,
      compiler: mockCompiler,
      toolState: ctx.toolState,
      opts: { evalRuns: 3, evalArgs: ['world'], optimization: 'release', strip: false, json: true },
    });
    assert.strictEqual(ev.ok, true);
    assert.strictEqual(ev.parity.ok, true);
    assert.strictEqual(ev.benchmark.baseline.runs, 3);
    assert.strictEqual(ev.benchmark.native.runs, 3);
  } finally {
    rmTmp(tmp);
  }
});

test('scriptc adapter: filterDriverFlags strips clang-only -target for gcc and parses coverage output', () => {
  assert.deepStrictEqual(
    scriptcMod.filterDriverFlags(['-target', 'x86_64-linux-gnu', '-O2', '-lm'], false),
    ['-O2', '-lm']
  );
  assert.deepStrictEqual(
    scriptcMod.filterDriverFlags(['-target', 'x86_64-linux-gnu', '-O2'], true),
    ['-target', 'x86_64-linux-gnu', '-O2']
  );
  const parsed = scriptcMod.parseCoverageOutput(
    'statements analyzed   862\ncompile statically    862  (100%)\ndeferred to runtime   2 sites\nruns at startup       3 sites\n'
  );
  assert.strictEqual(parsed.statementsAnalyzed, 862);
  assert.strictEqual(parsed.staticStatements, 862);
  assert.strictEqual(parsed.staticPct, 100);
  assert.strictEqual(parsed.deferredSites, 5);
  assert.strictEqual(parsed.hasBlockers, false);
});

// ---------------------------------------------------------------------------
// 5. hov_native_exec POSIX helper (zero-fork native hit + Node fallback)
// ---------------------------------------------------------------------------

test('native-dispatch.sh: hov_native_exec dispatches fresh native binary and falls back on HOV_NATIVE_HOOKS=0', () => {
  const tmp = mkTmp('native-exec-sh-');
  try {
    const rootDir = path.join(tmp, 'root');
    const binDir = path.join(tmp, 'bin');
    const genDir = path.join(binDir, '.sample.gen-1');
    fs.mkdirSync(rootDir, { recursive: true });
    fs.mkdirSync(genDir, { recursive: true });

    const scriptFile = path.join(rootDir, 'entry.js');
    fs.writeFileSync(scriptFile, "console.log('node:' + process.argv.slice(2).join(','));\n");
    const natBin = path.join(genDir, 'sample');
    fs.writeFileSync(natBin, '#!/bin/sh\necho "native:$*"\n', { mode: 0o755 });
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(natBin, future, future);
    fs.writeFileSync(path.join(genDir, 'root'), `${fs.realpathSync(rootDir)}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), 'entry.js\n');
    fs.writeFileSync(path.join(binDir, 'sample.current'), `${genDir}\n`);

    const caller = path.join(tmp, 'launch.sh');
    fs.writeFileSync(
      caller,
      `#!/bin/sh\n. ${JSON.stringify(DISPATCH_SH)}\nhov_native_exec sample ${JSON.stringify(rootDir)} "" ${JSON.stringify(scriptFile)} "$@"\n`,
      { mode: 0o755 }
    );

    const env = buildEnv({ HOV_NATIVE_BIN_DIR: binDir, PATH: `${path.dirname(REAL_NODE)}:/usr/bin:/bin` });
    const rNat = spawnSync('/bin/sh', [caller, 'sub1', 'arg2'], { env, encoding: 'utf8' });
    assert.strictEqual(rNat.status, 0, rNat.stderr);
    assert.strictEqual(rNat.stdout, 'native:sub1 arg2\n');

    const rNode = spawnSync('/bin/sh', [caller, 'sub1', 'arg2'], {
      env: { ...env, HOV_NATIVE_HOOKS: '0' },
      encoding: 'utf8',
    });
    assert.strictEqual(rNode.status, 0, rNode.stderr);
    assert.strictEqual(rNode.stdout, 'node:sub1,arg2\n');
  } finally {
    rmTmp(tmp);
  }
});

// ---------------------------------------------------------------------------
// 6. Ordered rootStrategies chain, env/tilde expansion & pluggable registry
// ---------------------------------------------------------------------------

test('manifest: rootStrategies ordered fallback (dir -> plugin-cache -> repo), --repo-only, and custom strategy', () => {
  const tmp = mkTmp('native-root-strategies-');
  try {
    const repoDir = path.join(tmp, 'repo');
    const repoRoot = path.join(repoDir, 'plugins', 'demo');
    const installedDir = path.join(tmp, 'home', '.local', 'share', 'demo');
    const customEnvDir = path.join(tmp, 'custom-install');
    const cacheDir = path.join(tmp, 'claude', 'plugins', 'cache', 'hov', 'demo', '1.0.0');
    for (const d of [repoRoot, installedDir, customEnvDir, cacheDir]) {
      fs.mkdirSync(d, { recursive: true });
    }
    fs.writeFileSync(path.join(repoRoot, 'cli.mjs'), '// repo\n');
    fs.writeFileSync(path.join(cacheDir, 'cli.mjs'), '// cache\n');
    fs.mkdirSync(path.join(tmp, 'claude', 'plugins'), { recursive: true });
    fs.writeFileSync(
      path.join(tmp, 'claude', 'plugins', 'installed_plugins.json'),
      JSON.stringify({ plugins: { 'demo@hov': [{ installPath: cacheDir }] } })
    );

    const parsed = manifestMod.parseManifestObject({
      schema: manifestMod.MANIFEST_SCHEMA,
      compiler: { name: 'scriptc', version: '0.5.2' },
      targets: [
        {
          id: 'demo-cli',
          rootRel: 'plugins/demo',
          entryRel: 'cli.mjs',
          rootStrategies: ['dir:${DEMO_DIR:-~/.local/share/demo}', 'plugin-cache:demo@hov', 'repo'],
        },
      ],
    }, 'test');
    const target = parsed.targets['demo-cli'];
    const baseOpts = {
      env: { HOME: path.join(tmp, 'home') },
      configDir: path.join(tmp, 'claude'),
    };

    // 1. dir lacks entryRel -> falls through to plugin-cache
    assert.strictEqual(manifestMod.resolveTargetRoot(repoDir, target, baseOpts), fs.realpathSync(cacheDir));

    // 2. dir gains entryRel -> dir wins over plugin-cache
    fs.writeFileSync(path.join(installedDir, 'cli.mjs'), '// installed\n');
    assert.strictEqual(manifestMod.resolveTargetRoot(repoDir, target, baseOpts), fs.realpathSync(installedDir));

    // 3. Env override DEMO_DIR takes precedence over default ~/.local/share/demo
    fs.writeFileSync(path.join(customEnvDir, 'cli.mjs'), '// custom\n');
    assert.strictEqual(
      manifestMod.resolveTargetRoot(repoDir, target, {
        ...baseOpts,
        env: { HOME: path.join(tmp, 'home'), DEMO_DIR: customEnvDir },
      }),
      fs.realpathSync(customEnvDir)
    );

    // 4. --repo-only always forces repo root
    assert.strictEqual(
      manifestMod.resolveTargetRoot(repoDir, target, { ...baseOpts, repoOnly: true }),
      fs.realpathSync(repoRoot)
    );

    // 5. Custom root strategy plugs cleanly into registry (OCP)
    manifestMod.registerRootStrategy('fixed-test', ({ arg }) => (fs.existsSync(arg) ? fs.realpathSync(arg) : null));
    const customTarget = manifestMod.parseManifestObject({
      schema: manifestMod.MANIFEST_SCHEMA,
      compiler: { name: 'scriptc', version: '0.5.2' },
      targets: [{ id: 'x', rootRel: 'plugins/demo', entryRel: 'cli.mjs', rootStrategies: [`fixed-test:${customEnvDir}`] }],
    }, 'test').targets.x;
    assert.strictEqual(manifestMod.resolveTargetRoot(repoDir, customTarget, baseOpts), fs.realpathSync(customEnvDir));
  } finally {
    rmTmp(tmp);
  }
});

// ---------------------------------------------------------------------------
// 7. Buffered generation sidecar (`dispatch.sh`) parity & staleness (#1320)
// ---------------------------------------------------------------------------

test('dispatch.sh sidecar: resolves root/files/routes identically in /bin/sh & bash --posix and detects drift', () => {
  const tmp = mkTmp('native-dispatch-sidecar-');
  try {
    const manifest = manifestMod.loadManifest();
    const hovHooks = manifest.getTarget('hov-hooks');
    const rootDir = path.join(tmp, "root with 'quote'");
    const binDir = path.join(tmp, 'bin');
    const genDir = path.join(binDir, '.hov-hooks.gen-test');
    fs.mkdirSync(path.join(rootDir, 'bin'), { recursive: true });
    fs.mkdirSync(genDir, { recursive: true });

    const srcFile = path.join(rootDir, 'bin', 'hov-hooks.js');
    fs.writeFileSync(srcFile, '// entry\n');
    const exeFile = path.join(genDir, 'hov-hooks');
    fs.writeFileSync(exeFile, '#!/bin/sh\necho ok\n', { mode: 0o755 });
    const future = new Date(Date.now() + 5000);
    fs.utimesSync(exeFile, future, future);

    const files = ['bin/hov-hooks.js'];
    fs.writeFileSync(path.join(genDir, 'root'), `${rootDir}\n`);
    fs.writeFileSync(path.join(genDir, 'files'), `${files.join('\n')}\n`);
    fs.writeFileSync(path.join(genDir, 'routes'), manifestMod.serializeTargetRoutes(hovHooks));
    fs.writeFileSync(path.join(genDir, 'dispatch.sh'), manifestMod.serializeTargetDispatch(hovHooks, rootDir, files));
    fs.writeFileSync(path.join(binDir, 'hov-hooks.current'), `${genDir}\n`);

    const probe = path.join(tmp, 'probe.sh');
    fs.writeFileSync(
      probe,
      [
        '#!/bin/sh',
        `. ${JSON.stringify(DISPATCH_SH)}`,
        'if hov_native_resolve hov-hooks "$1" "$2" && hov_native_route_lookup "$_HOV_NATIVE_GEN" "$3" "$4"; then',
        '  printf "OK:%s:%s:%s\\n" "$_HOV_NATIVE_SUBCMD" "$_HOV_NATIVE_FLAGS" "$_HOV_NATIVE_DISPATCH_GEN"',
        'else',
        '  printf "MISS\\n"',
        '  exit 1',
        'fi',
        '',
      ].join('\n'),
      { mode: 0o755 }
    );

    const shells = ['/bin/sh'];
    if (spawnSync('bash', ['--posix', '-c', 'true']).status === 0) shells.push('bash');

    for (const sh of shells) {
      const shArgs = sh === 'bash' ? ['--posix', probe] : [probe];
      const hit = spawnSync(
        sh,
        [...shArgs, rootDir, path.join(binDir, 'hov-hooks'), 'entryArgs', 'bin/hov-hooks.js|bash-all'],
        { encoding: 'utf8', env: buildEnv() }
      );
      assert.strictEqual(hit.status, 0, `${sh} hit failed: ${hit.stderr}`);
      assert.strictEqual(hit.stdout, `OK:bash-all:node_bin:${genDir}\n`);

      const miss = spawnSync(
        sh,
        [...shArgs, rootDir, path.join(binDir, 'hov-hooks'), 'script', 'PreToolUse/unknown.js'],
        { encoding: 'utf8', env: buildEnv() }
      );
      assert.strictEqual(miss.status, 1, `${sh} unknown route must miss`);
    }

    // Touching source newer than binary must fail freshness even via dispatch.sh.
    const newer = new Date(Date.now() + 15000);
    fs.utimesSync(srcFile, newer, newer);
    const stale = spawnSync(
      '/bin/sh',
      [probe, rootDir, path.join(binDir, 'hov-hooks'), 'entryArgs', 'bin/hov-hooks.js|bash-all'],
      { encoding: 'utf8', env: buildEnv() }
    );
    assert.strictEqual(stale.status, 1, 'newer source must invalidate dispatch.sh resolve');

    // Restoring source mtime and removing routes must still fail route lookup.
    const older = new Date(Date.now() - 5000);
    fs.utimesSync(srcFile, older, older);
    fs.unlinkSync(path.join(genDir, 'routes'));
    const noRoutes = spawnSync(
      '/bin/sh',
      [probe, rootDir, path.join(binDir, 'hov-hooks'), 'entryArgs', 'bin/hov-hooks.js|bash-all'],
      { encoding: 'utf8', env: buildEnv() }
    );
    assert.strictEqual(noRoutes.status, 1, 'missing routes sidecar must still force fallback');
  } finally {
    rmTmp(tmp);
  }
});
