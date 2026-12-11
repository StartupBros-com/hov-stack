#!/usr/bin/env node
/**
 * Idempotent, concurrency-safe, multi-target native builder, verifier & evaluator
 * (`--node-islands=off`, declarative `hov-native.manifest.v1`, issues #1251/#1256).
 *
 * Usage:
 *   node scripts/build-native.mjs [options]
 *
 * Options:
 *   --manifest <path>        Declarative hov-native.manifest.v1 JSON (default: lib/native/targets.json)
 *   --target <id>            Target to build/check (repeatable or comma-separated; default: all)
 *   --list                   List registered targets and exit 0
 *   --check                  Verify installed binary generation(s) match sources (exit 0/1)
 *   --if-stale               Idempotent build: skip targets whose installed generation is already fresh
 *   --best-effort            Skip cleanly (exit 0) if compiler or C linker is unavailable
 *   --eval <entry>           Run preflight coverage + dual-run parity + wall-time benchmark on a JS/TS file
 *   --runs <N>               Benchmark iterations for --eval (default: 10)
 *   --stdin-file <path>      Optional stdin payload file for --eval
 *   --arg <value>            Repeatable argv passed to entry during --eval
 *   --runtime <cmd>          Baseline runtime for --eval (default: current node binary)
 *   --json                   Emit machine-readable JSON output
 *   --install-scriptc        Download & SHA-256 verify pinned scriptc if not already installed
 *   --scriptc <path>         Explicit path to the scriptc binary
 *   --tools-dir <dir>        Cache directory for downloaded toolchain archives
 *   --bin-dir <dir>          Output directory for binaries (default: $CLAUDE_CONFIG_DIR/.hov-stack/bin)
 *   --out <path>             Explicit output binary path (single target only)
 *   --root <dir>             Override source root directory (single target only)
 *   --repo-only              Target in-repo sources instead of live plugin cache roots
 *   --optimization <mode>    release (default) | dev | speed
 *   --no-strip               Keep symbol table in output binary
 *   --help                   Show this usage
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');

const require = createRequire(import.meta.url);
const {
  DEFAULT_MANIFEST_PATH,
  loadManifest,
  resolveTargetRoot,
  traceTargetSources,
} = require(path.join(REPO_ROOT, 'lib', 'native', 'manifest.js'));
const { createCompiler } = require(path.join(REPO_ROOT, 'lib', 'native', 'compilers', 'index.js'));
const {
  resolveOutPath,
  checkTarget: checkTargetImpl,
  buildTarget,
  evalCandidate,
} = require(path.join(REPO_ROOT, 'lib', 'native', 'builder.js'));

function defaultConfigDir() {
  return process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
}

function defaultBinDir() {
  return process.env.HOV_NATIVE_BIN_DIR
    || path.join(defaultConfigDir(), '.hov-stack', 'bin');
}

function defaultToolsDir() {
  return path.join(defaultConfigDir(), '.hov-stack', 'tools');
}

export function parseArgs(argv) {
  const opts = {
    manifestPath: DEFAULT_MANIFEST_PATH,
    targets: [],
    list: false,
    check: false,
    ifStale: false,
    bestEffort: false,
    evalEntry: '',
    evalRuns: 10,
    evalStdinFile: '',
    evalArgs: [],
    evalRuntime: '',
    json: false,
    installScriptc: false,
    scriptc: process.env.SCRIPTC_BIN || '',
    toolsDir: defaultToolsDir(),
    binDir: defaultBinDir(),
    binDirExplicit: false,
    out: '',
    root: '',
    repoOnly: false,
    optimization: 'release',
    strip: true,
    help: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--list') opts.list = true;
    else if (arg === '--check') opts.check = true;
    else if (arg === '--if-stale') opts.ifStale = true;
    else if (arg === '--best-effort') opts.bestEffort = true;
    else if (arg === '--json') opts.json = true;
    else if (arg === '--install-scriptc') opts.installScriptc = true;
    else if (arg === '--repo-only') opts.repoOnly = true;
    else if (arg === '--no-strip') opts.strip = false;
    else if (arg === '-h' || arg === '--help') opts.help = true;
    else if (arg === '--manifest' && i + 1 < argv.length) opts.manifestPath = argv[++i];
    else if (arg === '--eval' && i + 1 < argv.length) opts.evalEntry = argv[++i];
    else if (arg === '--runs' && i + 1 < argv.length) opts.evalRuns = Number(argv[++i]);
    else if (arg === '--stdin-file' && i + 1 < argv.length) opts.evalStdinFile = argv[++i];
    else if (arg === '--arg' && i + 1 < argv.length) opts.evalArgs.push(argv[++i]);
    else if (arg === '--runtime' && i + 1 < argv.length) opts.evalRuntime = argv[++i];
    else if (arg === '--target' && i + 1 < argv.length) {
      for (const piece of argv[++i].split(',')) {
        const trimmed = piece.trim();
        if (trimmed) opts.targets.push(trimmed);
      }
    } else if (arg === '--scriptc' && i + 1 < argv.length) opts.scriptc = argv[++i];
    else if (arg === '--tools-dir' && i + 1 < argv.length) opts.toolsDir = argv[++i];
    else if (arg === '--bin-dir' && i + 1 < argv.length) {
      opts.binDir = argv[++i];
      opts.binDirExplicit = true;
    } else if (arg === '--out' && i + 1 < argv.length) opts.out = argv[++i];
    else if (arg === '--root' && i + 1 < argv.length) opts.root = argv[++i];
    else if (arg === '--optimization' && i + 1 < argv.length) opts.optimization = argv[++i];
    else {
      console.error(`build-native: unknown argument '${arg}'`);
      process.exit(2);
    }
  }
  if (!['release', 'dev', 'speed'].includes(opts.optimization)) {
    console.error(`build-native: invalid --optimization '${opts.optimization}'`);
    process.exit(2);
  }
  if (opts.evalEntry) {
    if (!Number.isInteger(opts.evalRuns) || opts.evalRuns < 1) {
      console.error(`build-native: invalid --runs '${opts.evalRuns}'`);
      process.exit(2);
    }
    return opts;
  }
  const manifest = loadManifest(opts.manifestPath);
  if (opts.targets.length === 0) {
    opts.targets = manifest.listTargetIds();
  } else {
    opts.targets = [...new Set(opts.targets)];
    for (const id of opts.targets) manifest.getTarget(id);
  }
  if (opts.out && opts.targets.length !== 1) {
    console.error('build-native: --out requires a single --target');
    process.exit(2);
  }
  if (opts.root && opts.targets.length !== 1) {
    console.error('build-native: --root requires a single --target');
    process.exit(2);
  }
  return opts;
}

export function checkTarget(target, opts) {
  const manifest = loadManifest((opts && opts.manifestPath) || DEFAULT_MANIFEST_PATH);
  const compiler = createCompiler(manifest.compiler);
  return checkTargetImpl(target, { manifest, compiler, opts });
}

export function runCli(argv) {
  const opts = parseArgs(argv);
  if (opts.help) {
    console.log(fs.readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n').slice(1, 31).join('\n'));
    return 0;
  }

  const manifest = loadManifest(opts.manifestPath);
  const compiler = createCompiler(manifest.compiler);

  if (opts.evalEntry) {
    const toolState = compiler.ensure(opts);
    const report = evalCandidate({ entryPath: opts.evalEntry, compiler, toolState, opts });
    if (opts.json) {
      console.log(JSON.stringify(report, null, 2));
    } else if (report.stage === 'preflight') {
      console.log(`eval ${report.entry}: PREFLIGHT FAILED (${report.coverage.staticPct ?? '?'}% static, ${report.recommendation})`);
      for (const line of report.diagnosticsHead) console.log(`  ${line}`);
    } else {
      const b = report.benchmark;
      console.log(
        `eval ${report.entry}: parity=${report.parity.ok ? 'PASS' : 'FAIL'} `
        + `static=${report.coverage.staticPct ?? '?'}% deferred=${report.coverage.deferredSites} `
        + `baseline=${b.baseline.medianMs}ms(p95=${b.baseline.p95Ms}ms) `
        + `native=${b.native.medianMs}ms(p95=${b.native.p95Ms}ms) `
        + `speedup=${b.medianSpeedup}x size=${(report.build.binaryBytes / (1024 * 1024)).toFixed(2)}MiB `
        + `-> ${report.recommendation}`
      );
    }
    return report.ok ? 0 : 1;
  }

  if (opts.list) {
    const rows = opts.targets.map((id) => {
      const t = manifest.getTarget(id);
      const rootDir = resolveTargetRoot(manifest.baseDir, t, { rootOverride: opts.root, repoOnly: opts.repoOnly });
      const sources = traceTargetSources(rootDir, t.entryRel);
      return {
        id: t.id,
        description: t.description,
        rootDir,
        entry: t.entryRel,
        sourceFiles: sources.length,
        outPath: resolveOutPath(t, opts),
      };
    });
    if (opts.json) {
      console.log(JSON.stringify({ compilerVersion: compiler.version, targets: rows }, null, 2));
    } else {
      for (const r of rows) {
        console.log(`${r.id.padEnd(16)} ${String(r.sourceFiles).padStart(2)} files  ${r.entry}  (${r.description})`);
      }
    }
    return 0;
  }

  if (opts.check) {
    const results = opts.targets.map((id) => checkTargetImpl(manifest.getTarget(id), { manifest, compiler, opts }));
    const allOk = results.every((r) => r.ok);
    if (opts.json) {
      console.log(JSON.stringify({ ok: allOk, compilerVersion: compiler.version, results }, null, 2));
    } else {
      for (const r of results) {
        if (r.ok) {
          console.log(`${r.target}: OK (${r.outPath}, source=${r.sourceHash.slice(0, 12)}, files=${r.sourceFileCount}, ${compiler.name}=${compiler.version})`);
        } else {
          console.error(`${r.target}: ${r.status.toUpperCase()} (${r.reasons.join('; ')})`);
        }
      }
    }
    return allOk ? 0 : 1;
  }

  const targetObjs = opts.targets.map((id) => manifest.getTarget(id));
  if (opts.ifStale) {
    const preChecks = targetObjs.map((t) => ({ t, check: checkTargetImpl(t, { manifest, compiler, opts }) }));
    if (preChecks.every((x) => x.check.ok)) {
      const results = preChecks.map(({ t, check }) => ({
        target: t.id,
        status: 'up-to-date',
        outPath: check.outPath,
        rootDir: check.rootDir,
        sourceHash: check.sourceHash,
        sourceFileCount: check.sourceFileCount,
      }));
      if (opts.json) {
        console.log(JSON.stringify({ ok: true, compilerVersion: compiler.version, results }, null, 2));
      } else {
        for (const r of results) {
          console.log(`${r.target}: up-to-date (${r.outPath}, source=${r.sourceHash.slice(0, 12)})`);
        }
      }
      return 0;
    }
  }

  let toolState;
  try {
    toolState = compiler.ensure(opts);
  } catch (err) {
    if (opts.bestEffort) {
      const msg = err && err.message ? err.message : String(err);
      if (opts.json) {
        console.log(JSON.stringify({ ok: true, skipped: true, reason: msg, results: [] }, null, 2));
      } else {
        console.log(`native: skipped (${msg})`);
      }
      return 0;
    }
    throw err;
  }

  const results = [];
  for (const target of targetObjs) {
    const res = buildTarget(target, { manifest, compiler, opts, toolState });
    results.push(res);
    if (!opts.json) {
      if (res.status === 'up-to-date') {
        console.log(`${res.target}: up-to-date (${res.outPath}, source=${res.sourceHash.slice(0, 12)})`);
      } else {
        console.log(
          `built ${res.outPath} (${(res.binaryBytes / (1024 * 1024)).toFixed(2)} MiB, `
          + `compile=${(res.compileMs / 1000).toFixed(2)}s, link=${(res.linkMs / 1000).toFixed(2)}s, `
          + `linker=${res.linker}, files=${res.sourceFileCount}, source=${res.sourceHash.slice(0, 12)})`
        );
      }
    }
  }
  if (opts.json) {
    console.log(JSON.stringify({ ok: true, compilerVersion: compiler.version, results }, null, 2));
  }
  return 0;
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url))) {
  try {
    process.exit(runCli(process.argv.slice(2)));
  } catch (err) {
    console.error(err && err.message ? err.message : String(err));
    process.exit(1);
  }
}
