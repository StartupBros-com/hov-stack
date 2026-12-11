'use strict';
/**
 * Compiler-agnostic immutable generation store and freshness verifier (issue #1256).
 *
 * Owns the on-disk publication layout read by `hooks/lib/native-dispatch.sh`:
 *   <outPath>.current             -> absolute path to active generation directory
 *   <outPath>                     -> relative symlink into active generation binary
 *   .<base>.gen-<hash>-<pid>-<ts>/
 *     <base>                      -> executable stamped with pre-compile mtime
 *     root                        -> canonical source root path
 *     files                       -> newline-separated traced source paths
 *     sha256                      -> deterministic source + compiler hash
 *     meta.json                   -> hov-native.meta.v1 provenance record
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const { traceTargetSources, computeTargetSourceHash } = require('./manifest');

const META_SCHEMA = 'hov-native.meta.v1';

function sha256File(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
}

function atomicWrite(dest, content, mode = 0o644) {
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  const tmp = `${dest}.${process.pid}.${Date.now()}.tmp`;
  try {
    fs.writeFileSync(tmp, content, { mode });
    fs.chmodSync(tmp, mode);
    fs.renameSync(tmp, dest);
  } catch (err) {
    try { fs.unlinkSync(tmp); } catch { /* best-effort cleanup */ }
    throw err;
  }
}

function atomicSymlink(target, linkPath) {
  fs.mkdirSync(path.dirname(linkPath), { recursive: true });
  const tmp = `${linkPath}.${process.pid}.${Date.now()}.tmp`;
  try {
    fs.symlinkSync(target, tmp);
    fs.renameSync(tmp, linkPath);
  } catch (err) {
    try { fs.unlinkSync(tmp); } catch { /* best-effort cleanup */ }
    throw err;
  }
}

function snapshotTargetSources(rootDir, target, compilerFingerprint) {
  const preCompileMs = Date.now();
  const sourceFiles = traceTargetSources(rootDir, target.entryRel);
  const sourceHash = computeTargetSourceHash(rootDir, sourceFiles, compilerFingerprint);
  let maxMtimeNs = 0n;
  for (const rel of sourceFiles) {
    const st = fs.statSync(path.join(rootDir, rel), { bigint: true });
    if (st.mtimeNs > maxMtimeNs) maxMtimeNs = st.mtimeNs;
  }
  const maxMtimeMsCeil = Number(maxMtimeNs / 1000000n) + (maxMtimeNs % 1000000n > 0n ? 1 : 0);
  const freshnessMs = Math.max(maxMtimeMsCeil, preCompileMs);
  return { sourceFiles, sourceHash, freshnessMs, maxMtimeNs };
}

function pruneOldGenerations(outDir, outBase, activeGenName, keepPrevious = 1) {
  const prefix = `.${outBase}.gen-`;
  let entries;
  try {
    entries = fs.readdirSync(outDir);
  } catch {
    return;
  }
  const candidates = [];
  for (const name of entries) {
    if (!name.startsWith(prefix) || name === activeGenName) continue;
    const full = path.join(outDir, name);
    try {
      const st = fs.lstatSync(full);
      if (st.isDirectory()) candidates.push({ full, mtimeMs: st.mtimeMs });
    } catch { /* ignore concurrent removal */ }
  }
  candidates.sort((a, b) => b.mtimeMs - a.mtimeMs);
  for (const stale of candidates.slice(keepPrevious)) {
    try {
      fs.rmSync(stale.full, { recursive: true, force: true });
    } catch { /* best-effort prune */ }
  }
}

function runVersionProbe(binPath, target) {
  const probe = spawnSync(binPath, target.versionArgs, {
    encoding: 'utf8',
    env: { ...process.env, CLAUDE_SEAM_HEARTBEAT: '0' },
    timeout: 5000,
  });
  return {
    ok: probe.status === 0 && typeof probe.stdout === 'string' && probe.stdout.includes(target.versionMatch),
    status: probe.status,
    stdout: probe.stdout || '',
    stderr: probe.stderr || '',
  };
}

function verifyGeneration({ target, rootDir, outPath, compiler }) {
  const outBase = path.basename(outPath);
  const sourceFiles = traceTargetSources(rootDir, target.entryRel);
  const sourceHash = computeTargetSourceHash(rootDir, sourceFiles, compiler.fingerprint());
  const currentPtr = `${outPath}.current`;
  const reasons = [];

  let genDir = '';
  if (!fs.existsSync(currentPtr)) {
    reasons.push(`generation pointer missing: ${currentPtr}`);
  } else {
    genDir = fs.readFileSync(currentPtr, 'utf8').trim();
    if (!genDir || !fs.existsSync(genDir) || !fs.statSync(genDir).isDirectory()) {
      reasons.push(`generation directory missing: ${genDir || '(empty)'}`);
    }
  }

  const binPath = genDir ? path.join(genDir, outBase) : '';
  if (reasons.length === 0) {
    if (!fs.existsSync(binPath)) reasons.push(`binary missing: ${binPath}`);
    for (const name of ['root', 'files', 'sha256', 'meta.json']) {
      const p = path.join(genDir, name);
      if (!fs.existsSync(p)) reasons.push(`sidecar missing: ${p}`);
    }
  }

  if (reasons.length === 0) {
    const builtRoot = fs.readFileSync(path.join(genDir, 'root'), 'utf8').trim();
    const builtHash = fs.readFileSync(path.join(genDir, 'sha256'), 'utf8').trim();
    const meta = JSON.parse(fs.readFileSync(path.join(genDir, 'meta.json'), 'utf8'));
    if (builtRoot !== rootDir) {
      reasons.push(`root mismatch: binary built from ${builtRoot}, checkout is ${rootDir}`);
    }
    if (builtHash !== sourceHash) {
      reasons.push(`source hash stale: binary=${builtHash.slice(0, 12)}, checkout=${sourceHash.slice(0, 12)}`);
    }
    if (meta.compiler && meta.compiler !== compiler.name) {
      reasons.push(`compiler mismatch: binary=${meta.compiler}, pinned=${compiler.name}`);
    }
    if (meta.compilerVersion !== compiler.version) {
      reasons.push(`compiler version mismatch: binary=${meta.compilerVersion}, pinned=${compiler.version}`);
    }
    const binSha = sha256File(binPath);
    if (meta.binarySha256 !== binSha) {
      reasons.push('binary SHA-256 does not match meta.json');
    }
    const binMtimeNs = fs.statSync(binPath, { bigint: true }).mtimeNs;
    for (const rel of sourceFiles) {
      const srcMtimeNs = fs.statSync(path.join(rootDir, rel), { bigint: true }).mtimeNs;
      if (srcMtimeNs > binMtimeNs) {
        reasons.push(`source newer than binary: ${rel}`);
        break;
      }
    }
    if (!fs.existsSync(outPath) || fs.realpathSync(outPath) !== fs.realpathSync(binPath)) {
      reasons.push(`entry symlink ${outPath} does not point to active generation ${binPath}`);
    }
    const probe = runVersionProbe(binPath, target);
    if (!probe.ok) {
      reasons.push(`${target.versionArgs.join(' ')} probe failed (exit ${probe.status}): ${probe.stderr}`);
    }
  }

  return {
    target: target.id,
    ok: reasons.length === 0,
    status: reasons.length === 0 ? 'ok' : (fs.existsSync(currentPtr) ? 'stale' : 'missing'),
    outPath,
    rootDir,
    sourceHash,
    sourceFileCount: sourceFiles.length,
    compilerVersion: compiler.version,
    reasons,
  };
}

function publishGeneration({
  target,
  rootDir,
  outPath,
  linkedPath,
  snapshot,
  buildInfo,
  compiler,
  optimization,
  keepPrevious = 1,
}) {
  const outDir = path.dirname(outPath);
  const outBase = path.basename(outPath);
  const { sourceFiles, sourceHash, freshnessMs } = snapshot;

  fs.mkdirSync(outDir, { recursive: true });
  const genName = `.${outBase}.gen-${sourceHash.slice(0, 12)}-${process.pid}-${Date.now()}`;
  const genDir = path.join(outDir, genName);
  fs.mkdirSync(genDir, { mode: 0o755 });

  let published = false;
  try {
    const binarySha256 = sha256File(linkedPath);
    const binaryBytes = fs.statSync(linkedPath).size;
    const stagedBin = path.join(genDir, outBase);
    fs.copyFileSync(linkedPath, stagedBin);
    fs.chmodSync(stagedBin, 0o755);
    const freshnessSec = freshnessMs / 1000;
    fs.utimesSync(stagedBin, freshnessSec, freshnessSec);
    const stagedMtimeNs = fs.statSync(stagedBin, { bigint: true }).mtimeNs;

    fs.writeFileSync(path.join(genDir, 'root'), `${rootDir}\n`, { mode: 0o644 });
    fs.writeFileSync(path.join(genDir, 'files'), `${sourceFiles.join('\n')}\n`, { mode: 0o644 });
    fs.writeFileSync(path.join(genDir, 'sha256'), `${sourceHash}\n`, { mode: 0o644 });
    fs.writeFileSync(
      path.join(genDir, 'meta.json'),
      `${JSON.stringify({
        schema: META_SCHEMA,
        targetId: target.id,
        generation: genName,
        compiler: compiler.name,
        compilerVersion: compiler.version,
        target: buildInfo.targetTriple,
        optimization,
        linker: buildInfo.linker,
        sourceHash,
        binarySha256,
        binaryBytes,
        freshnessMs,
        rootDir,
        sourceFiles,
        builtAt: new Date().toISOString(),
      }, null, 2)}\n`,
      { mode: 0o644 }
    );

    // Pre-publish TOCTOU revalidation: abort if any source or import graph changed mid-compile.
    const postFiles = traceTargetSources(rootDir, target.entryRel);
    const postHash = computeTargetSourceHash(rootDir, postFiles, compiler.fingerprint());
    if (postHash !== sourceHash) {
      throw new Error(
        `[${target.id}] source changed during build (${sourceHash.slice(0, 12)} -> ${postHash.slice(0, 12)}); aborting publication`
      );
    }
    for (const rel of postFiles) {
      const curMtimeNs = fs.statSync(path.join(rootDir, rel), { bigint: true }).mtimeNs;
      if (curMtimeNs > stagedMtimeNs) {
        throw new Error(`[${target.id}] source file ${rel} was modified during build; aborting publication`);
      }
    }

    atomicWrite(`${outPath}.current`, `${genDir}\n`, 0o644);
    atomicSymlink(path.join(genName, outBase), outPath);
    published = true;
    pruneOldGenerations(outDir, outBase, genName, keepPrevious);

    return { genName, genDir, binarySha256, binaryBytes };
  } finally {
    if (!published) {
      fs.rmSync(genDir, { recursive: true, force: true });
    }
  }
}

module.exports = {
  META_SCHEMA,
  sha256File,
  atomicWrite,
  atomicSymlink,
  snapshotTargetSources,
  pruneOldGenerations,
  runVersionProbe,
  verifyGeneration,
  publishGeneration,
};
