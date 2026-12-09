#!/usr/bin/env node
/**
 * Build (or verify) the unified native `hov-hooks` executable with pinned
 * `vercel-labs/scriptc` (`--node-islands=off`).
 *
 * Usage:
 *   node scripts/build-native-hooks.mjs [options]
 *
 * Options:
 *   --check                  Verify installed binary matches current checkout sources (exit 0/1)
 *   --install-scriptc        Download & SHA-256 verify pinned scriptc if not already installed
 *   --scriptc <path>         Explicit path to the scriptc binary
 *   --tools-dir <dir>        Cache directory for downloaded scriptc archive
 *   --out <path>             Output binary path (default: $CLAUDE_CONFIG_DIR/.hov-stack/bin/hov-hooks)
 *   --optimization <mode>    release (default) | dev | speed
 *   --no-strip               Keep symbol table in output binary
 *   --help                   Show this usage
 *
 * Links via `clang` when present on PATH, else `gcc`/`cc` (using scriptc's
 * `--print=native-link-info` recipe with full runtime-pack SHA-256 verification).
 * Writes the binary and its `.root`, `.files`, `.sha256`, and `.meta.json`
 * sidecars atomically so concurrent hook invocations never observe partial writes.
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
const HOOKS_DIR = fs.realpathSync(path.join(REPO_ROOT, 'hooks'));

const require = createRequire(import.meta.url);
const {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  NATIVE_HOOK_SOURCES,
  computeSourceHash,
  hostArchiveKey,
} = require(path.join(HOOKS_DIR, 'lib', 'native-hooks-manifest.js'));

function defaultConfigDir() {
  return process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
}

function defaultOutPath() {
  const binDir = process.env.HOV_NATIVE_BIN_DIR
    || path.join(defaultConfigDir(), '.hov-stack', 'bin');
  return path.join(binDir, 'hov-hooks');
}

function defaultToolsDir() {
  return path.join(defaultConfigDir(), '.hov-stack', 'tools');
}

function parseArgs(argv) {
  const opts = {
    check: false,
    installScriptc: false,
    scriptc: process.env.SCRIPTC_BIN || '',
    toolsDir: defaultToolsDir(),
    out: process.env.HOV_NATIVE_BIN || defaultOutPath(),
    optimization: 'release',
    strip: true,
    help: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--check') opts.check = true;
    else if (arg === '--install-scriptc') opts.installScriptc = true;
    else if (arg === '--no-strip') opts.strip = false;
    else if (arg === '-h' || arg === '--help') opts.help = true;
    else if (arg === '--scriptc' && i + 1 < argv.length) opts.scriptc = argv[++i];
    else if (arg === '--tools-dir' && i + 1 < argv.length) opts.toolsDir = argv[++i];
    else if (arg === '--out' && i + 1 < argv.length) opts.out = argv[++i];
    else if (arg === '--optimization' && i + 1 < argv.length) opts.optimization = argv[++i];
    else {
      console.error(`build-native-hooks: unknown argument '${arg}'`);
      process.exit(2);
    }
  }
  if (!['release', 'dev', 'speed'].includes(opts.optimization)) {
    console.error(`build-native-hooks: invalid --optimization '${opts.optimization}'`);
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
  const tmp = `${dest}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, content, { mode });
  fs.chmodSync(tmp, mode);
  fs.renameSync(tmp, dest);
}

function atomicInstallFile(src, dest, mode = 0o755) {
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  const tmp = `${dest}.${process.pid}.tmp`;
  fs.copyFileSync(src, tmp);
  fs.chmodSync(tmp, mode);
  fs.renameSync(tmp, dest);
}

function ensureScriptc(opts) {
  const key = hostArchiveKey();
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

  if (!opts.installScriptc) {
    throw new Error(
      `pinned scriptc ${SCRIPTC_VERSION} not found (pass --install-scriptc or --scriptc <path>)`
    );
  }

  if (!key || !SCRIPTC_ARCHIVES[key]) {
    throw new Error(`unsupported host platform for pinned scriptc: ${process.platform}-${process.arch}`);
  }
  const { asset, sha256 } = SCRIPTC_ARCHIVES[key];
  const url = `https://github.com/vercel-labs/scriptc/releases/download/v${SCRIPTC_VERSION}/${asset}`;
  const installDir = path.join(opts.toolsDir, `scriptc-${SCRIPTC_VERSION}`);
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hov-scriptc-dl-'));
  try {
    const archivePath = path.join(tmpDir, asset);
    console.error(`downloading ${url}`);
    const dl = spawnSync('curl', ['--fail', '--location', '--silent', '--show-error', url, '--output', archivePath], {
      stdio: 'inherit',
    });
    if (dl.status !== 0) throw new Error(`curl download failed (exit ${dl.status})`);
    const actual = sha256File(archivePath);
    if (actual !== sha256) {
      throw new Error(`SHA-256 mismatch for ${asset}: expected ${sha256}, got ${actual}`);
    }
    const extractTmp = path.join(tmpDir, 'extracted');
    fs.mkdirSync(extractTmp, { recursive: true });
    const tar = spawnSync('tar', ['-xzf', archivePath, '-C', extractTmp], { stdio: 'inherit' });
    if (tar.status !== 0) throw new Error(`tar extract failed (exit ${tar.status})`);
    fs.mkdirSync(opts.toolsDir, { recursive: true });
    fs.rmSync(installDir, { recursive: true, force: true });
    fs.renameSync(extractTmp, installDir);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
  if (!fs.existsSync(cachedBin)) {
    throw new Error(`extracted archive missing bin/scriptc at ${cachedBin}`);
  }
  return cachedBin;
}

function checkInstalled(outPath) {
  const sourceHash = computeSourceHash(HOOKS_DIR);
  const reasons = [];
  if (!fs.existsSync(outPath)) reasons.push(`binary missing: ${outPath}`);
  for (const suffix of ['.root', '.files', '.sha256', '.meta.json']) {
    if (!fs.existsSync(`${outPath}${suffix}`)) reasons.push(`sidecar missing: ${outPath}${suffix}`);
  }
  if (reasons.length === 0) {
    const builtRoot = fs.readFileSync(`${outPath}.root`, 'utf8').trim();
    const builtHash = fs.readFileSync(`${outPath}.sha256`, 'utf8').trim();
    const meta = JSON.parse(fs.readFileSync(`${outPath}.meta.json`, 'utf8'));
    if (builtRoot !== HOOKS_DIR) {
      reasons.push(`root mismatch: binary built from ${builtRoot}, checkout is ${HOOKS_DIR}`);
    }
    if (builtHash !== sourceHash) {
      reasons.push(`source hash stale: binary=${builtHash.slice(0, 12)}, checkout=${sourceHash.slice(0, 12)}`);
    }
    if (meta.compilerVersion !== SCRIPTC_VERSION) {
      reasons.push(`compiler version mismatch: binary=${meta.compilerVersion}, pinned=${SCRIPTC_VERSION}`);
    }
    const binSha = sha256File(outPath);
    if (meta.binarySha256 !== binSha) {
      reasons.push('binary SHA-256 does not match .meta.json');
    }
    const probe = spawnSync(outPath, ['--version'], {
      encoding: 'utf8',
      env: { ...process.env, CLAUDE_SEAM_HEARTBEAT: '0' },
      timeout: 5000,
    });
    if (probe.status !== 0 || !probe.stdout.includes('hov-hooks')) {
      reasons.push(`--version probe failed (exit ${probe.status}): ${probe.stderr}`);
    }
  }
  if (reasons.length > 0) {
    console.error(`native-hooks: STALE (${reasons.join('; ')})`);
    process.exit(1);
  }
  console.log(`native-hooks: OK (${outPath}, source=${sourceHash.slice(0, 12)}, scriptc=${SCRIPTC_VERSION})`);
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

function build(opts) {
  const scriptcBin = ensureScriptc(opts);
  const ver = spawnSync(scriptcBin, ['--version'], { encoding: 'utf8' });
  if (ver.status !== 0) {
    throw new Error(`scriptc --version failed: ${ver.stderr}`);
  }
  const actualVersion = ver.stdout.trim();
  if (actualVersion !== SCRIPTC_VERSION) {
    throw new Error(`scriptc version mismatch: expected ${SCRIPTC_VERSION}, got ${actualVersion}`);
  }

  const entry = path.join(HOOKS_DIR, 'bin', 'hov-hooks.js');
  const sourceHash = computeSourceHash(HOOKS_DIR);

  // 1. Coverage gate: no blockers, no Node islands.
  const cov = spawnSync(
    scriptcBin,
    ['coverage', entry, '--node-islands=off', '--fail-on=blockers', '--fail-on=node-islands'],
    { encoding: 'utf8' }
  );
  if (cov.status !== 0) {
    console.error(cov.stdout);
    console.error(cov.stderr);
    throw new Error(`scriptc coverage gate failed (exit ${cov.status})`);
  }

  // 2. Emit relocatable object + machine-readable link recipe.
  const workDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hov-hooks-build-'));
  try {
    const objPath = path.join(workDir, 'hov-hooks.o');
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
      console.error(compile.stdout);
      console.error(compile.stderr);
      throw new Error(`scriptc build failed (exit ${compile.status})`);
    }
    const info = JSON.parse(compile.stdout);
    if (info.schema !== 'scriptc.native-link-info.v1') {
      throw new Error(`unsupported native-link-info schema: ${info.schema}`);
    }

    // Verify every runtime-pack object and archive hash before linking.
    const runtimeRoot = info.runtime_pack.root;
    const inputs = [info.program.object, ...(info.ffi?.libraries || [])];
    for (const group of [info.runtime_pack.objects || [], info.runtime_pack.archives || []]) {
      for (const art of group) {
        if (art.path.startsWith('/') || art.path.split(/[\\/]/).includes('..')) {
          throw new Error(`unsafe runtime artifact path: ${art.path}`);
        }
        const abs = path.join(runtimeRoot, art.path);
        const bytes = fs.readFileSync(abs);
        const digest = crypto.createHash('sha256').update(bytes).digest('hex');
        if (bytes.length !== art.size || digest !== art.sha256) {
          throw new Error(`runtime pack integrity mismatch: ${art.path}`);
        }
        inputs.push(abs);
      }
    }

    // 3. Link executable with clang or gcc/cc.
    const { driver, isClang } = chooseLinker();
    const driverFlags = filterDriverFlags(info.link.driver_flags || [], isClang);
    const libs = (info.link.system_libraries || [])
      .filter((name) => !(process.platform === 'darwin' && name === 'System'))
      .map((name) => `-l${name}`);
    const frameworks = (info.link.frameworks || []).flatMap((name) => ['-framework', name]);

    const linkedPath = path.join(workDir, 'hov-hooks');
    const t1 = Date.now();
    const link = spawnSync(driver, [...driverFlags, ...inputs, ...libs, ...frameworks, '-o', linkedPath], {
      encoding: 'utf8',
    });
    const linkMs = Date.now() - t1;
    if (link.status !== 0) {
      console.error(link.stderr);
      throw new Error(`linker (${driver}) failed (exit ${link.status})`);
    }

    if (opts.strip && opts.optimization !== 'dev') {
      const stripBin = which('strip');
      if (stripBin) {
        const st = spawnSync(stripBin, [linkedPath], { encoding: 'utf8' });
        if (st.status !== 0) {
          throw new Error(`strip failed: ${st.stderr}`);
        }
      }
    }

    // Smoke-check the newly linked binary before installing it.
    const probe = spawnSync(linkedPath, ['--version'], {
      encoding: 'utf8',
      env: { ...process.env, CLAUDE_SEAM_HEARTBEAT: '0' },
      timeout: 5000,
    });
    if (probe.status !== 0 || !probe.stdout.includes('hov-hooks')) {
      throw new Error(`built binary failed --version check: ${probe.stderr}`);
    }

    // 4. Atomically install binary and sidecars.
    // Sidecars are written first, binary last so the binary's mtime is >= every source file.
    const outPath = path.resolve(opts.out);
    const binarySha256 = sha256File(linkedPath);
    const binaryBytes = fs.statSync(linkedPath).size;
    atomicWrite(`${outPath}.root`, `${HOOKS_DIR}\n`, 0o644);
    atomicWrite(`${outPath}.files`, `${NATIVE_HOOK_SOURCES.join('\n')}\n`, 0o644);
    atomicWrite(`${outPath}.sha256`, `${sourceHash}\n`, 0o644);
    atomicWrite(
      `${outPath}.meta.json`,
      `${JSON.stringify({
        schema: 'hov-hooks.native-meta.v1',
        compiler: 'scriptc',
        compilerVersion: SCRIPTC_VERSION,
        target: info.target.name,
        optimization: opts.optimization,
        linker: path.basename(driver),
        sourceHash,
        binarySha256,
        binaryBytes,
        hooksRoot: HOOKS_DIR,
        sourceFiles: NATIVE_HOOK_SOURCES,
        builtAt: new Date().toISOString(),
      }, null, 2)}\n`,
      0o644
    );
    atomicInstallFile(linkedPath, outPath, 0o755);

    console.log(
      `built ${outPath} (${(binaryBytes / (1024 * 1024)).toFixed(2)} MiB, `
      + `compile=${(compileMs / 1000).toFixed(2)}s, link=${(linkMs / 1000).toFixed(2)}s, `
      + `linker=${path.basename(driver)}, source=${sourceHash.slice(0, 12)})`
    );
  } finally {
    fs.rmSync(workDir, { recursive: true, force: true });
  }
}

const opts = parseArgs(process.argv.slice(2));
if (opts.help) {
  console.log(fs.readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n').slice(1, 24).join('\n'));
  process.exit(0);
}
if (opts.check) {
  checkInstalled(path.resolve(opts.out));
} else {
  build(opts);
}
