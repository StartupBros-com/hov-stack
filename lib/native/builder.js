'use strict';
/**
 * Idempotent multi-target native builder and repeatable candidate evaluator
 * (issue #1256).
 *
 * Orchestrates manifest resolution, concurrency locking, compiler preflight &
 * build, smoke probing, and atomic generation publication. Also provides
 * `evalCandidate` for zero-ceremony empirical coverage + differential parity +
 * wall-time benchmarking on any JS/TS entrypoint.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const { resolveTargetRoot } = require('./manifest');
const { withBuildLock } = require('./lock');
const {
  snapshotTargetSources,
  runVersionProbe,
  verifyGeneration,
  publishGeneration,
} = require('./store');

function resolveOutPath(target, opts) {
  if (opts.out) return path.resolve(opts.out);
  if (!opts.binDirExplicit && target.binEnvOverride && process.env[target.binEnvOverride]) {
    return path.resolve(process.env[target.binEnvOverride]);
  }
  return path.resolve(path.join(opts.binDir, target.id));
}

function checkTarget(target, { manifest, compiler, opts }) {
  const rootDir = resolveTargetRoot(manifest.baseDir, target, {
    rootOverride: opts.root,
    repoOnly: opts.repoOnly,
  });
  const outPath = resolveOutPath(target, opts);
  return verifyGeneration({ target, rootDir, outPath, compiler });
}

function buildTarget(target, { manifest, compiler, opts, toolState }) {
  const rootDir = resolveTargetRoot(manifest.baseDir, target, {
    rootOverride: opts.root,
    repoOnly: opts.repoOnly,
  });
  const outPath = resolveOutPath(target, opts);

  if (opts.ifStale) {
    const pre = verifyGeneration({ target, rootDir, outPath, compiler });
    if (pre.ok) {
      return {
        target: target.id,
        status: 'up-to-date',
        outPath,
        rootDir,
        sourceHash: pre.sourceHash,
        sourceFileCount: pre.sourceFileCount,
      };
    }
  }

  // Allow a competing refresh to finish a full compile before rechecking freshness.
  const waitMs = 300_000;
  return withBuildLock(`${outPath}.build.lock`, () => {
    // Double-check inside lock so concurrent activations never double-compile.
    if (opts.ifStale) {
      const lockedCheck = verifyGeneration({ target, rootDir, outPath, compiler });
      if (lockedCheck.ok) {
        return {
          target: target.id,
          status: 'up-to-date',
          outPath,
          rootDir,
          sourceHash: lockedCheck.sourceHash,
          sourceFileCount: lockedCheck.sourceFileCount,
        };
      }
    }

    const entryPath = path.join(rootDir, target.entryRel);
    const snapshot = snapshotTargetSources(rootDir, target, compiler.fingerprint());
    const optimization = opts.optimization || target.defaultOptimization || 'release';
    const strip = opts.strip && target.strip !== false;

    const cov = compiler.preflight(entryPath, toolState, opts);
    if (!cov.ok) {
      if (!opts.json) {
        if (cov.stdout) console.error(cov.stdout);
        if (cov.stderr) console.error(cov.stderr);
      }
      throw new Error(`[${target.id}] ${compiler.name} coverage gate failed (exit ${cov.status})`);
    }
    // Each one throws where it runs, and a guard hook that throws lets the call through.
    if (cov.deferredSites > 0) {
      if (!opts.json && cov.stdout) console.error(cov.stdout);
      throw new Error(`[${target.id}] ${compiler.name} left ${cov.deferredSites} statement(s) uncompiled; each would throw when it runs`);
    }

    const workDir = fs.mkdtempSync(path.join(os.tmpdir(), `hov-native-${target.id}-`));
    try {
      const linkedPath = path.join(workDir, target.id);
      const buildInfo = compiler.compile({
        entryPath,
        targetId: target.id,
        outBinPath: linkedPath,
        optimization,
        strip,
        workDir,
        toolState,
        opts,
      });

      const probe = runVersionProbe(linkedPath, target);
      if (!probe.ok) {
        throw new Error(
          `[${target.id}] built binary failed ${target.versionArgs.join(' ')} check: ${probe.stderr}`
        );
      }

      const published = publishGeneration({
        target,
        rootDir,
        outPath,
        linkedPath,
        snapshot,
        buildInfo,
        compiler,
        optimization,
        keepPrevious: 1,
      });

      return {
        target: target.id,
        status: 'built',
        outPath,
        rootDir,
        sourceHash: snapshot.sourceHash,
        sourceFileCount: snapshot.sourceFiles.length,
        binaryBytes: published.binaryBytes,
        compileMs: buildInfo.compileMs,
        linkMs: buildInfo.linkMs,
        linker: buildInfo.linker,
      };
    } finally {
      fs.rmSync(workDir, { recursive: true, force: true });
    }
  }, { waitMs });
}

function summarizeTimings(samplesMs) {
  const sorted = [...samplesMs].sort((a, b) => a - b);
  const n = sorted.length;
  const sum = sorted.reduce((acc, v) => acc + v, 0);
  const p95Idx = Math.min(n - 1, Math.max(0, Math.ceil(n * 0.95) - 1));
  return {
    runs: n,
    minMs: Number(sorted[0].toFixed(2)),
    medianMs: Number(sorted[Math.floor(n / 2)].toFixed(2)),
    meanMs: Number((sum / n).toFixed(2)),
    p95Ms: Number(sorted[p95Idx].toFixed(2)),
  };
}

function sha256Buffer(buf) {
  return crypto.createHash('sha256').update(buf).digest('hex');
}

/**
 * Repeatable candidate evaluation:
 *   1. Run compiler preflight (coverage %, blockers, deferred sites).
 *   2. If preflight passes, compile to a disposable binary.
 *   3. Run dual-run differential parity (baseline runtime vs native: exit code,
 *      stdout byte-for-byte, stderr byte-for-byte).
 *   4. Benchmark wall-clock latency across `runs` executions and emit an
 *      evidence-backed recommendation.
 */
function evalCandidate({ entryPath, compiler, toolState, opts }) {
  const absEntry = path.resolve(entryPath);
  if (!fs.existsSync(absEntry)) {
    throw new Error(`eval entry not found: ${absEntry}`);
  }
  const runs = Number.isInteger(opts.evalRuns) && opts.evalRuns > 0 ? opts.evalRuns : 10;
  const evalArgs = Array.isArray(opts.evalArgs) ? opts.evalArgs : [];
  const stdinBuf = opts.evalStdinFile ? fs.readFileSync(opts.evalStdinFile) : Buffer.alloc(0);
  const baselineRuntime = opts.evalRuntime || process.execPath;
  const optimization = opts.optimization || 'release';

  const cov = compiler.preflight(absEntry, toolState, opts);
  const coverageSummary = {
    ok: cov.ok,
    statementsAnalyzed: cov.statementsAnalyzed,
    staticStatements: cov.staticStatements,
    staticPct: cov.staticPct,
    deferredSites: cov.deferredSites,
    hasBlockers: cov.hasBlockers,
    hasTypeErrors: cov.hasTypeErrors,
    hasPreflightStop: cov.hasPreflightStop,
  };
  if (!cov.ok) {
    return {
      ok: false,
      stage: 'preflight',
      entry: absEntry,
      compiler: `${compiler.name}@${compiler.version}`,
      coverage: coverageSummary,
      recommendation: 'reject (preflight blockers or node-islands present)',
      diagnosticsHead: `${cov.stdout}\n${cov.stderr}`
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .slice(0, 12),
    };
  }

  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hov-native-eval-'));
  try {
    const exePath = path.join(workDir, 'candidate');
    const buildInfo = compiler.compile({
      entryPath: absEntry,
      targetId: path.basename(absEntry, path.extname(absEntry)),
      outBinPath: exePath,
      optimization,
      strip: opts.strip,
      workDir,
      toolState,
      opts,
    });

    const runOnce = (cmd, args) => {
      const t0 = performance.now();
      const r = spawnSync(cmd, args, {
        input: stdinBuf,
        maxBuffer: 16 * 1024 * 1024,
        timeout: 60000,
      });
      const wallMs = performance.now() - t0;
      return {
        wallMs,
        status: r.status,
        signal: r.signal,
        stdout: r.stdout || Buffer.alloc(0),
        stderr: r.stderr || Buffer.alloc(0),
      };
    };

    // Differential parity pass (1st paired run)
    const baseFirst = runOnce(baselineRuntime, [absEntry, ...evalArgs]);
    const natFirst = runOnce(exePath, evalArgs);
    const statusMatch = baseFirst.status === natFirst.status && baseFirst.signal === natFirst.signal;
    const stdoutMatch = Buffer.compare(baseFirst.stdout, natFirst.stdout) === 0;
    const stderrMatch = Buffer.compare(baseFirst.stderr, natFirst.stderr) === 0;
    const parityOk = statusMatch && stdoutMatch && stderrMatch;

    const baseTimes = [baseFirst.wallMs];
    const natTimes = [natFirst.wallMs];
    for (let i = 1; i < runs; i += 1) {
      baseTimes.push(runOnce(baselineRuntime, [absEntry, ...evalArgs]).wallMs);
      natTimes.push(runOnce(exePath, evalArgs).wallMs);
    }

    const baseline = summarizeTimings(baseTimes);
    const native = summarizeTimings(natTimes);
    const speedup = native.medianMs > 0 ? Number((baseline.medianMs / native.medianMs).toFixed(2)) : null;

    let recommendation = 'hold (modest speedup; verify frequency justifies maintenance)';
    if (!parityOk) {
      recommendation = 'reject (differential parity mismatch vs baseline runtime)';
    } else if (speedup !== null && speedup >= 2.0) {
      recommendation = `adopt-candidate (${speedup}x median speedup with exact parity)`;
    } else if (speedup !== null && speedup >= 1.25) {
      recommendation = `conditional (${speedup}x median speedup; adopt only on high-frequency hot path)`;
    }

    return {
      ok: parityOk,
      stage: 'complete',
      entry: absEntry,
      compiler: `${compiler.name}@${compiler.version}`,
      optimization,
      coverage: coverageSummary,
      build: {
        binaryBytes: buildInfo.binaryBytes,
        compileMs: buildInfo.compileMs,
        linkMs: buildInfo.linkMs,
        linker: buildInfo.linker,
      },
      parity: {
        ok: parityOk,
        statusMatch,
        stdoutMatch,
        stderrMatch,
        baselineStatus: baseFirst.status,
        nativeStatus: natFirst.status,
        baselineStdoutSha256: sha256Buffer(baseFirst.stdout).slice(0, 12),
        nativeStdoutSha256: sha256Buffer(natFirst.stdout).slice(0, 12),
      },
      benchmark: {
        baselineRuntime,
        baseline,
        native,
        medianSpeedup: speedup,
      },
      recommendation,
    };
  } finally {
    fs.rmSync(workDir, { recursive: true, force: true });
  }
}

module.exports = {
  resolveOutPath,
  checkTarget,
  buildTarget,
  evalCandidate,
  summarizeTimings,
};
