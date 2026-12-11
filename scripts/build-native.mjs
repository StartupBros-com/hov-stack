#!/usr/bin/env node
/**
 * Idempotent, concurrency-safe, multi-target ScriptC native builder & verifier
 * (`--node-islands=off`, pinned `vercel-labs/scriptc`, issue #1251).
 *
 * Usage:
 *   node scripts/build-native.mjs [options]
 *
 * Options:
 *   --target <id>            Target to build/check (repeatable or comma-separated; default: all)
 *   --list                   List registered targets and exit 0
 *   --check                  Verify installed binary generation(s) match sources (exit 0/1)
 *   --if-stale               Idempotent build: skip targets whose installed generation is already fresh
 *   --best-effort            Skip cleanly (exit 0) if scriptc or C linker is unavailable
 *   --json                   Emit machine-readable JSON output
 *   --install-scriptc        Download & SHA-256 verify pinned scriptc if not already installed
 *   --scriptc <path>         Explicit path to the scriptc binary
 *   --tools-dir <dir>        Cache directory for downloaded scriptc archive
 *   --bin-dir <dir>          Output directory for binaries (default: $CLAUDE_CONFIG_DIR/.hov-stack/bin)
 *   --out <path>             Explicit output binary path (single target only)
 *   --root <dir>             Override source root directory (single target only)
 *   --repo-only              Target in-repo sources instead of live plugin cache roots
 *   --optimization <mode>    release (default) | dev | speed
 *   --no-strip               Keep symbol table in output binary
 *   --help                   Show this usage
 */

import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '..');

const require = createRequire(import.meta.url);
const {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  TARGETS,
  getTarget,
  listTargetIds,
  resolveTargetRoot,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
} = require(path.join(REPO_ROOT, 'lib', 'native-targets.js'));

const LOCK_WAIT_MS = 60_000;
const LOCK_STALE_MS = 120_000;
const LOCK_POLL_MS = 150;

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
    targets: [],
    list: false,
    check: false,
    ifStale: false,
    bestEffort: false,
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
    }
    else if (arg === '--out' && i + 1 < argv.length) opts.out = argv[++i];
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
  if (opts.targets.length === 0) {
    opts.targets = listTargetIds();
  } else {
    opts.targets = [...new Set(opts.targets)];
    for (const id of opts.targets) getTarget(id);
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

function which(cmd) {
  const res = spawnSync('/bin/sh', ['-c', 'command -v "$1"', 'sh', cmd], { encoding: 'utf8' });
  return res.status === 0 ? res.stdout.trim() : '';
}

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

function sleepSync(ms) {
  const buf = new Int32Array(new SharedArrayBuffer(4));
  Atomics.wait(buf, 0, 0, ms);
}

function isPidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err && err.code === 'EPERM';
  }
}

function acquireBuildLock(lockDir) {
  fs.mkdirSync(path.dirname(lockDir), { recursive: true });
  const token = crypto.randomUUID();
  const ownerFile = path.join(lockDir, 'owner.json');
  const deadline = Date.now() + LOCK_WAIT_MS;

  while (true) {
    const tmp = `${lockDir}.${process.pid}.${token}`;
    try {
      fs.mkdirSync(tmp, { mode: 0o755 });
      fs.writeFileSync(
        path.join(tmp, 'owner.json'),
        JSON.stringify({ token, pid: process.pid, host: os.hostname(), at: Date.now() }),
        { mode: 0o644 }
      );
      fs.renameSync(tmp, lockDir);
      return { lockDir, token };
    } catch {
      try { fs.rmSync(tmp, { recursive: true, force: true }); } catch { /* ignore */ }
    }

    // Check if existing lock is stale (expired or owning PID on same host is dead).
    let stale = false;
    try {
      const st = fs.statSync(lockDir);
      const age = Date.now() - st.mtimeMs;
      if (age > LOCK_STALE_MS) {
        stale = true;
      } else if (fs.existsSync(ownerFile)) {
        const info = JSON.parse(fs.readFileSync(ownerFile, 'utf8'));
        if (info && info.host === os.hostname() && !isPidAlive(info.pid) && age > 1000) {
          stale = true;
        }
      }
    } catch {
      // Lock vanished between rename failure and stat; retry immediately.
      continue;
    }

    if (stale) {
      try { fs.rmSync(lockDir, { recursive: true, force: true }); } catch { /* ignore */ }
      continue;
    }
    if (Date.now() >= deadline) {
      throw new Error(`timed out waiting for build lock: ${lockDir}`);
    }
    sleepSync(LOCK_POLL_MS);
  }
}

function releaseBuildLock(lock) {
  if (!lock) return;
  try {
    const ownerFile = path.join(lock.lockDir, 'owner.json');
    const info = JSON.parse(fs.readFileSync(ownerFile, 'utf8'));
    if (info && info.token === lock.token) {
      fs.rmSync(lock.lockDir, { recursive: true, force: true });
    }
  } catch {
    // Already released or recovered.
  }
}

function resolveOutPath(target, opts) {
  if (opts.out) return path.resolve(opts.out);
  if (!opts.binDirExplicit && target.binEnvOverride && process.env[target.binEnvOverride]) {
    return path.resolve(process.env[target.binEnvOverride]);
  }
  return path.resolve(path.join(opts.binDir, target.id));
}

function snapshotTargetSources(rootDir, target) {
  const preCompileMs = Date.now();
  const sourceFiles = traceTargetSources(rootDir, target.entryRel);
  const sourceHash = computeTargetSourceHash(rootDir, sourceFiles);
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

function findCachedScriptc(opts) {
  if (opts.scriptc) {
    if (!fs.existsSync(opts.scriptc)) {
      throw new Error(`--scriptc binary not found: ${opts.scriptc}`);
    }
    return opts.scriptc;
  }
  const cachedBin = path.join(opts.toolsDir, `scriptc-${SCRIPTC_VERSION}`, 'bin', 'scriptc');
  if (fs.existsSync(cachedBin)) return cachedBin;

  const onPath = which('scriptc');
  if (onPath) {
    const v = spawnSync(onPath, ['--version'], { encoding: 'utf8' });
    if (v.status === 0 && v.stdout.trim() === SCRIPTC_VERSION) return onPath;
  }
  return '';
}

function ensureScriptc(opts) {
  const existing = findCachedScriptc(opts);
  if (existing) return existing;

  if (!opts.installScriptc) {
    throw new Error(
      `pinned scriptc ${SCRIPTC_VERSION} not found (pass --install-scriptc or --scriptc <path>)`
    );
  }

  const key = hostArchiveKey();
  if (!key || !SCRIPTC_ARCHIVES[key]) {
    throw new Error(`unsupported host platform for pinned scriptc: ${process.platform}-${process.arch}`);
  }
  const { asset, sha256 } = SCRIPTC_ARCHIVES[key];
  const url = `https://github.com/vercel-labs/scriptc/releases/download/v${SCRIPTC_VERSION}/${asset}`;
  const installDir = path.join(opts.toolsDir, `scriptc-${SCRIPTC_VERSION}`);
  const cachedBin = path.join(installDir, 'bin', 'scriptc');
  const lock = acquireBuildLock(path.join(opts.toolsDir, `.scriptc-${SCRIPTC_VERSION}.install.lock`));
  try {
    if (fs.existsSync(cachedBin)) return cachedBin;
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hov-scriptc-dl-'));
    try {
      const archivePath = path.join(tmpDir, asset);
      if (!opts.json) console.error(`downloading ${url}`);
      const dl = spawnSync('curl', ['--fail', '--location', '--silent', '--show-error', url, '--output', archivePath], {
        stdio: opts.json ? 'pipe' : 'inherit',
      });
      if (dl.status !== 0) throw new Error(`curl download failed (exit ${dl.status})`);
      const actual = sha256File(archivePath);
      if (actual !== sha256) {
        throw new Error(`SHA-256 mismatch for ${asset}: expected ${sha256}, got ${actual}`);
      }
      const extractTmp = path.join(tmpDir, 'extracted');
      fs.mkdirSync(extractTmp, { recursive: true });
      const tar = spawnSync('tar', ['-xzf', archivePath, '-C', extractTmp], {
        stdio: opts.json ? 'pipe' : 'inherit',
      });
      if (tar.status !== 0) throw new Error(`tar extract failed (exit ${tar.status})`);
      fs.mkdirSync(opts.toolsDir, { recursive: true });
      const staged = `${installDir}.${process.pid}.${Date.now()}.tmp`;
      fs.renameSync(extractTmp, staged);
      try {
        fs.rmSync(installDir, { recursive: true, force: true });
        fs.renameSync(staged, installDir);
      } catch (err) {
        fs.rmSync(staged, { recursive: true, force: true });
        throw err;
      }
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  } finally {
    releaseBuildLock(lock);
  }
  if (!fs.existsSync(cachedBin)) {
    throw new Error(`extracted archive missing bin/scriptc at ${cachedBin}`);
  }
  return cachedBin;
}

export function checkTarget(target, opts) {
  const rootDir = resolveTargetRoot(REPO_ROOT, target, {
    rootOverride: opts.root,
    repoOnly: opts.repoOnly,
  });
  const outPath = resolveOutPath(target, opts);
  const outBase = path.basename(outPath);
  const sourceFiles = traceTargetSources(rootDir, target.entryRel);
  const sourceHash = computeTargetSourceHash(rootDir, sourceFiles);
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
    if (meta.compilerVersion !== SCRIPTC_VERSION) {
      reasons.push(`compiler version mismatch: binary=${meta.compilerVersion}, pinned=${SCRIPTC_VERSION}`);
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
    const probe = spawnSync(binPath, target.versionArgs, {
      encoding: 'utf8',
      env: { ...process.env, CLAUDE_SEAM_HEARTBEAT: '0' },
      timeout: 5000,
    });
    if (probe.status !== 0 || !probe.stdout.includes(target.versionMatch)) {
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
    compilerVersion: SCRIPTC_VERSION,
    reasons,
  };
}

function chooseLinker() {
  const clang = which('clang');
  if (clang) return { driver: clang, isClang: true };
  const gcc = which('gcc');
  if (gcc) return { driver: gcc, isClang: false };
  const cc = which('cc');
  if (cc) return { driver: cc, isClang: false };
  throw new Error('no C linker found on PATH (need clang, gcc, or cc)');
}

function filterDriverFlags(rawFlags, isClang) {
  if (isClang) return [...rawFlags];
  const out = [];
  for (let i = 0; i < rawFlags.length; i += 1) {
    if (rawFlags[i] === '-target') {
      i += 1;
      continue;
    }
    out.push(rawFlags[i]);
  }
  return out;
}

function buildTarget(target, opts, scriptcBin, linker) {
  const rootDir = resolveTargetRoot(REPO_ROOT, target, {
    rootOverride: opts.root,
    repoOnly: opts.repoOnly,
  });
  const outPath = resolveOutPath(target, opts);
  const outDir = path.dirname(outPath);
  const outBase = path.basename(outPath);

  if (opts.ifStale) {
    const pre = checkTarget(target, opts);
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

  const lock = acquireBuildLock(`${outPath}.build.lock`);
  try {
    // Re-check inside lock so concurrent activations never double-compile.
    if (opts.ifStale) {
      const lockedCheck = checkTarget(target, opts);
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

    const entry = path.join(rootDir, target.entryRel);
    const snapshot = snapshotTargetSources(rootDir, target);
    const { sourceFiles, sourceHash, freshnessMs } = snapshot;

    // 1. Coverage gate: zero blockers, zero Node islands.
    const cov = spawnSync(
      scriptcBin,
      ['coverage', entry, '--node-islands=off', '--fail-on=blockers', '--fail-on=node-islands'],
      { encoding: 'utf8' }
    );
    if (cov.status !== 0) {
      if (!opts.json) {
        console.error(cov.stdout);
        console.error(cov.stderr);
      }
      throw new Error(`[${target.id}] scriptc coverage gate failed (exit ${cov.status})`);
    }

    // 2. Emit relocatable object + machine-readable link recipe.
    const workDir = fs.mkdtempSync(path.join(os.tmpdir(), `hov-native-${target.id}-`));
    try {
      const objPath = path.join(workDir, `${target.id}.o`);
      const t0 = Date.now();
      const compile = spawnSync(
        scriptcBin,
        [
          'build',
          entry,
          '--node-islands=off',
          `--optimization=${opts.optimization}`,
          '--print=native-link-info',
          '-o',
          objPath,
        ],
        { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }
      );
      const compileMs = Date.now() - t0;
      if (compile.status !== 0) {
        if (!opts.json) {
          console.error(compile.stdout);
          console.error(compile.stderr);
        }
        throw new Error(`[${target.id}] scriptc build failed (exit ${compile.status})`);
      }
      const info = JSON.parse(compile.stdout);
      if (info.schema !== 'scriptc.native-link-info.v1') {
        throw new Error(`[${target.id}] unsupported native-link-info schema: ${info.schema}`);
      }

      // Verify every runtime-pack object and archive hash before linking.
      const runtimeRoot = info.runtime_pack.root;
      const inputs = [info.program.object, ...(info.ffi?.libraries || [])];
      for (const group of [info.runtime_pack.objects || [], info.runtime_pack.archives || []]) {
        for (const art of group) {
          if (art.path.startsWith('/') || art.path.split(/[\\/]/).includes('..')) {
            throw new Error(`[${target.id}] unsafe runtime artifact path: ${art.path}`);
          }
          const abs = path.join(runtimeRoot, art.path);
          const bytes = fs.readFileSync(abs);
          const digest = crypto.createHash('sha256').update(bytes).digest('hex');
          if (bytes.length !== art.size || digest !== art.sha256) {
            throw new Error(`[${target.id}] runtime pack integrity mismatch: ${art.path}`);
          }
          inputs.push(abs);
        }
      }

      // 3. Link executable with clang or gcc/cc.
      const driverFlags = filterDriverFlags(info.link.driver_flags || [], linker.isClang);
      const libs = (info.link.system_libraries || [])
        .filter((name) => !(process.platform === 'darwin' && name === 'System'))
        .map((name) => `-l${name}`);
      const frameworks = (info.link.frameworks || []).flatMap((name) => ['-framework', name]);

      const linkedPath = path.join(workDir, target.id);
      const t1 = Date.now();
      const link = spawnSync(
        linker.driver,
        [...driverFlags, ...inputs, ...libs, ...frameworks, '-o', linkedPath],
        { encoding: 'utf8' }
      );
      const linkMs = Date.now() - t1;
      if (link.status !== 0) {
        if (!opts.json) console.error(link.stderr);
        throw new Error(`[${target.id}] linker (${linker.driver}) failed (exit ${link.status})`);
      }

      if (opts.strip && opts.optimization !== 'dev') {
        const stripBin = which('strip');
        if (stripBin) {
          const st = spawnSync(stripBin, [linkedPath], { encoding: 'utf8' });
          if (st.status !== 0) {
            throw new Error(`[${target.id}] strip failed: ${st.stderr}`);
          }
        }
      }

      // Smoke-check newly linked binary before staging.
      const probe = spawnSync(linkedPath, target.versionArgs, {
        encoding: 'utf8',
        env: { ...process.env, CLAUDE_SEAM_HEARTBEAT: '0' },
        timeout: 5000,
      });
      if (probe.status !== 0 || !probe.stdout.includes(target.versionMatch)) {
        throw new Error(`[${target.id}] built binary failed ${target.versionArgs.join(' ')} check: ${probe.stderr}`);
      }

      // 4. Stage immutable generation directory, stamp pre-compile mtime,
      //    revalidate sources, and publish via one atomic `.current` swap.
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
            schema: 'hov-native.meta.v1',
            targetId: target.id,
            generation: genName,
            compiler: 'scriptc',
            compilerVersion: SCRIPTC_VERSION,
            target: info.target.name,
            optimization: opts.optimization,
            linker: path.basename(linker.driver),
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

        // Pre-publish revalidation: abort if any source or dependency graph changed mid-compile.
        const postFiles = traceTargetSources(rootDir, target.entryRel);
        const postHash = computeTargetSourceHash(rootDir, postFiles);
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
        pruneOldGenerations(outDir, outBase, genName, 1);

        return {
          target: target.id,
          status: 'built',
          outPath,
          rootDir,
          sourceHash,
          sourceFileCount: sourceFiles.length,
          binaryBytes,
          compileMs,
          linkMs,
          linker: path.basename(linker.driver),
        };
      } finally {
        if (!published) {
          fs.rmSync(genDir, { recursive: true, force: true });
        }
      }
    } finally {
      fs.rmSync(workDir, { recursive: true, force: true });
    }
  } finally {
    releaseBuildLock(lock);
  }
}

export function runCli(argv) {
  const opts = parseArgs(argv);
  if (opts.help) {
    console.log(fs.readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n').slice(1, 25).join('\n'));
    return 0;
  }

  if (opts.list) {
    const rows = opts.targets.map((id) => {
      const t = TARGETS[id];
      const rootDir = resolveTargetRoot(REPO_ROOT, t, { rootOverride: opts.root, repoOnly: opts.repoOnly });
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
      console.log(JSON.stringify({ compilerVersion: SCRIPTC_VERSION, targets: rows }, null, 2));
    } else {
      for (const r of rows) {
        console.log(`${r.id.padEnd(16)} ${String(r.sourceFiles).padStart(2)} files  ${r.entry}  (${r.description})`);
      }
    }
    return 0;
  }

  if (opts.check) {
    const results = opts.targets.map((id) => checkTarget(getTarget(id), opts));
    const allOk = results.every((r) => r.ok);
    if (opts.json) {
      console.log(JSON.stringify({ ok: allOk, compilerVersion: SCRIPTC_VERSION, results }, null, 2));
    } else {
      for (const r of results) {
        if (r.ok) {
          console.log(`${r.target}: OK (${r.outPath}, source=${r.sourceHash.slice(0, 12)}, files=${r.sourceFileCount}, scriptc=${SCRIPTC_VERSION})`);
        } else {
          console.error(`${r.target}: ${r.status.toUpperCase()} (${r.reasons.join('; ')})`);
        }
      }
    }
    return allOk ? 0 : 1;
  }

  // Build path: when `--if-stale`, check first before even requiring compiler/linker.
  const targetObjs = opts.targets.map((id) => getTarget(id));
  if (opts.ifStale) {
    const preChecks = targetObjs.map((t) => ({ t, check: checkTarget(t, opts) }));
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
        console.log(JSON.stringify({ ok: true, compilerVersion: SCRIPTC_VERSION, results }, null, 2));
      } else {
        for (const r of results) {
          console.log(`${r.target}: up-to-date (${r.outPath}, source=${r.sourceHash.slice(0, 12)})`);
        }
      }
      return 0;
    }
  }

  let scriptcBin;
  let linker;
  try {
    scriptcBin = ensureScriptc(opts);
    const ver = spawnSync(scriptcBin, ['--version'], { encoding: 'utf8' });
    if (ver.status !== 0) {
      throw new Error(`scriptc --version failed: ${ver.stderr}`);
    }
    const actualVersion = ver.stdout.trim();
    if (actualVersion !== SCRIPTC_VERSION) {
      throw new Error(`scriptc version mismatch: expected ${SCRIPTC_VERSION}, got ${actualVersion}`);
    }
    linker = chooseLinker();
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
    const res = buildTarget(target, opts, scriptcBin, linker);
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
    console.log(JSON.stringify({ ok: true, compilerVersion: SCRIPTC_VERSION, results }, null, 2));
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
