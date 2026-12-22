'use strict';
/**
 * ScriptC CompilerBackend adapter (issue #1256).
 *
 * Encapsulates every `vercel-labs/scriptc`-specific detail behind the
 * compiler-agnostic `CompilerBackend` interface:
 *   - Pinned release download with SHA-256 verification and lockfile safety.
 *   - Static coverage preflight (`--node-islands=off --fail-on=blockers --fail-on=node-islands`).
 *   - Object compilation (`--print=native-link-info`), runtime-pack SHA-256
 *     verification, clang/gcc/cc driver-flag adaptation, linking, and stripping.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const { hostArchiveKey } = require('../manifest');
const { withBuildLock } = require('../lock');
const { sha256File } = require('../store');

function which(cmd) {
  const res = spawnSync('/bin/sh', ['-c', 'command -v "$1"', 'sh', cmd], { encoding: 'utf8' });
  return res.status === 0 ? res.stdout.trim() : '';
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

function parseCoverageOutput(text) {
  const analyzedMatch = /statements analyzed\s+(\d+)/.exec(text);
  const staticMatch = /compile statically\s+(\d+)\s+\((\d+)%\)/.exec(text);
  // Statements that compile to a throw. The ones a module runs as it loads are listed apart.
  const deferredSites = ['deferred to runtime', 'runs at startup']
    .map((heading) => new RegExp(`^\\s*${heading}\\s+(\\d+)\\s+site`, 'm').exec(text))
    .reduce((sum, match) => sum + (match ? Number(match[1]) : 0), 0);
  const hasBlockers = /^\s*blockers:/m.test(text);
  const hasTypeErrors = /not analyzable:\s+\d+\s+TypeScript error/i.test(text);
  const hasPreflightStop = /analysis stopped at preflight:/i.test(text);
  return {
    statementsAnalyzed: analyzedMatch ? Number(analyzedMatch[1]) : null,
    staticStatements: staticMatch ? Number(staticMatch[1]) : null,
    staticPct: staticMatch ? Number(staticMatch[2]) : null,
    deferredSites,
    hasBlockers,
    hasTypeErrors,
    hasPreflightStop,
  };
}

function verifyRuntimePackArtifacts(targetId, info) {
  const runtimeRoot = info.runtime_pack.root;
  const inputs = [info.program.object, ...(info.ffi?.libraries || [])];
  for (const group of [info.runtime_pack.objects || [], info.runtime_pack.archives || []]) {
    for (const art of group) {
      if (art.path.startsWith('/') || art.path.split(/[\\/]/).includes('..')) {
        throw new Error(`[${targetId}] unsafe runtime artifact path: ${art.path}`);
      }
      const abs = path.join(runtimeRoot, art.path);
      const bytes = fs.readFileSync(abs);
      const digest = crypto.createHash('sha256').update(bytes).digest('hex');
      if (bytes.length !== art.size || digest !== art.sha256) {
        throw new Error(`[${targetId}] runtime pack integrity mismatch: ${art.path}`);
      }
      inputs.push(abs);
    }
  }
  return inputs;
}

function createScriptcCompiler(config) {
  const version = config.version;
  const archives = config.archives || {};

  function find(opts) {
    if (opts.scriptc) {
      if (!fs.existsSync(opts.scriptc)) {
        throw new Error(`--scriptc binary not found: ${opts.scriptc}`);
      }
      return opts.scriptc;
    }
    const cachedBin = path.join(opts.toolsDir, `scriptc-${version}`, 'bin', 'scriptc');
    if (fs.existsSync(cachedBin)) return cachedBin;

    const onPath = which('scriptc');
    if (onPath) {
      const v = spawnSync(onPath, ['--version'], { encoding: 'utf8' });
      if (v.status === 0 && v.stdout.trim() === version) return onPath;
    }
    return '';
  }

  function installIfMissing(opts) {
    const existing = find(opts);
    if (existing) return existing;

    if (!opts.installScriptc) {
      throw new Error(
        `pinned scriptc ${version} not found (pass --install-scriptc or --scriptc <path>)`
      );
    }

    const key = hostArchiveKey();
    if (!key || !archives[key]) {
      throw new Error(`unsupported host platform for pinned scriptc: ${process.platform}-${process.arch}`);
    }
    const { asset, sha256 } = archives[key];
    const url = `https://github.com/vercel-labs/scriptc/releases/download/v${version}/${asset}`;
    const installDir = path.join(opts.toolsDir, `scriptc-${version}`);
    const cachedBin = path.join(installDir, 'bin', 'scriptc');
    const lockPath = path.join(opts.toolsDir, `.scriptc-${version}.install.lock`);

    withBuildLock(lockPath, () => {
      if (fs.existsSync(cachedBin)) return;
      const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hov-scriptc-dl-'));
      try {
        const archivePath = path.join(tmpDir, asset);
        if (!opts.json) console.error(`downloading ${url}`);
        const dl = spawnSync(
          'curl',
          ['--fail', '--location', '--silent', '--show-error', url, '--output', archivePath],
          { stdio: opts.json ? 'pipe' : 'inherit' }
        );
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
    });

    if (!fs.existsSync(cachedBin)) {
      throw new Error(`extracted archive missing bin/scriptc at ${cachedBin}`);
    }
    return cachedBin;
  }

  function ensure(opts) {
    const compilerBin = installIfMissing(opts);
    const ver = spawnSync(compilerBin, ['--version'], { encoding: 'utf8' });
    if (ver.status !== 0) {
      throw new Error(`scriptc --version failed: ${ver.stderr}`);
    }
    const actualVersion = ver.stdout.trim();
    if (actualVersion !== version) {
      throw new Error(`scriptc version mismatch: expected ${version}, got ${actualVersion}`);
    }
    const linker = chooseLinker();
    return { compilerBin, linker };
  }

  function preflight(entryPath, toolState) {
    const cov = spawnSync(
      toolState.compilerBin,
      ['coverage', entryPath, '--node-islands=off', '--fail-on=blockers', '--fail-on=node-islands'],
      { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }
    );
    const combined = `${cov.stdout || ''}\n${cov.stderr || ''}`;
    return {
      ok: cov.status === 0,
      status: cov.status,
      stdout: cov.stdout || '',
      stderr: cov.stderr || '',
      ...parseCoverageOutput(combined),
    };
  }

  function compile({ entryPath, targetId, outBinPath, optimization, strip, workDir, toolState, opts }) {
    const objPath = path.join(workDir, `${targetId}.o`);
    const t0 = Date.now();
    const compileRes = spawnSync(
      toolState.compilerBin,
      [
        'build',
        entryPath,
        '--node-islands=off',
        `--optimization=${optimization}`,
        '--print=native-link-info',
        '-o',
        objPath,
      ],
      { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }
    );
    const compileMs = Date.now() - t0;
    if (compileRes.status !== 0) {
      if (!opts.json) {
        console.error(compileRes.stdout);
        console.error(compileRes.stderr);
      }
      throw new Error(`[${targetId}] scriptc build failed (exit ${compileRes.status})`);
    }
    const info = JSON.parse(compileRes.stdout);
    if (info.schema !== 'scriptc.native-link-info.v1') {
      throw new Error(`[${targetId}] unsupported native-link-info schema: ${info.schema}`);
    }

    const inputs = verifyRuntimePackArtifacts(targetId, info);
    const driverFlags = filterDriverFlags(info.link.driver_flags || [], toolState.linker.isClang);
    const libs = (info.link.system_libraries || [])
      .filter((name) => !(process.platform === 'darwin' && name === 'System'))
      .map((name) => `-l${name}`);
    const frameworks = (info.link.frameworks || []).flatMap((name) => ['-framework', name]);

    const t1 = Date.now();
    const link = spawnSync(
      toolState.linker.driver,
      [...driverFlags, ...inputs, ...libs, ...frameworks, '-o', outBinPath],
      { encoding: 'utf8' }
    );
    const linkMs = Date.now() - t1;
    if (link.status !== 0) {
      if (!opts.json) console.error(link.stderr);
      throw new Error(`[${targetId}] linker (${toolState.linker.driver}) failed (exit ${link.status})`);
    }

    if (strip && optimization !== 'dev') {
      const stripBin = which('strip');
      if (stripBin) {
        const st = spawnSync(stripBin, [outBinPath], { encoding: 'utf8' });
        if (st.status !== 0) {
          throw new Error(`[${targetId}] strip failed: ${st.stderr}`);
        }
      }
    }

    return {
      compileMs,
      linkMs,
      linker: path.basename(toolState.linker.driver),
      targetTriple: info.target && info.target.name ? info.target.name : `${process.platform}-${process.arch}`,
      binaryBytes: fs.statSync(outBinPath).size,
    };
  }

  return Object.freeze({
    name: 'scriptc',
    version,
    archives,
    fingerprint: () => `scriptc:${version}`,
    find,
    ensure,
    preflight,
    compile,
  });
}

module.exports = {
  createScriptcCompiler,
  chooseLinker,
  filterDriverFlags,
  parseCoverageOutput,
  verifyRuntimePackArtifacts,
};
