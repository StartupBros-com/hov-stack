'use strict';
/**
 * Single source of truth for all ScriptC-compiled native targets in hov-stack
 * (issue #1251).
 *
 * Provides:
 *   - Pinned `vercel-labs/scriptc` release version and 4-platform SHA-256 digests.
 *   - Declarative `TARGETS` registry (add a new native binary in one object).
 *   - Automatic static CJS (`require`) + ESM (`import`/`export ... from`)
 *     transitive dependency-graph discovery (`traceTargetSources`), eliminating
 *     manual source-file lists that drift whenever a module adds a dependency.
 *   - Deterministic SHA-256 source hashing (`computeTargetSourceHash`).
 *
 * Kept out of compiled runtime entry points so Node.js fallback never pays
 * `node:crypto` load cost at startup.
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const SCRIPTC_VERSION = '0.5.2';

/**
 * Published SHA-256 digests from `vercel-labs/scriptc` release `v0.5.2` `SHA256SUMS`.
 * Keys follow `${process.platform}-${process.arch}` (+ `-gnu` on Linux).
 */
const SCRIPTC_ARCHIVES = {
  'darwin-arm64': {
    asset: `scriptc-${SCRIPTC_VERSION}-darwin-arm64.tar.gz`,
    sha256: 'f43f68038ea10c735f2a18f801cb0e06c2bdf07068819607e7a7eb717ffae2a2',
  },
  'darwin-x64': {
    asset: `scriptc-${SCRIPTC_VERSION}-darwin-x64.tar.gz`,
    sha256: '4908e8d31c36381c7212d107d922bd785507fa3e9361d0bb13e4b23438777347',
  },
  'linux-arm64-gnu': {
    asset: `scriptc-${SCRIPTC_VERSION}-linux-arm64-gnu.tar.gz`,
    sha256: '6adabe43ced38b5ba0e59756eb52229930a1e994c924de7ca50950bb5ea55cdf',
  },
  'linux-x64-gnu': {
    asset: `scriptc-${SCRIPTC_VERSION}-linux-x64-gnu.tar.gz`,
    sha256: '649b35f3f9213b9249847832678d87b2e61ad9925668b9a7fe73c84fb3cda637',
  },
};

function defaultConfigDir(env = process.env) {
  return env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
}

/**
 * Resolve the installed `papercut@hov` plugin cache path when it carries the
 * native dispatcher entry point, otherwise fall back to the repo checkout copy.
 */
function resolvePapercutRoot(repoRoot, opts = {}) {
  const repoCopy = path.join(repoRoot, 'plugins', 'papercut');
  const env = opts.env || process.env;
  if (opts.repoOnly) return fs.realpathSync(repoCopy);
  const cfgDir = opts.configDir || defaultConfigDir(env);
  const installedFile = path.join(cfgDir, 'plugins', 'installed_plugins.json');
  try {
    if (fs.existsSync(installedFile)) {
      const parsed = JSON.parse(fs.readFileSync(installedFile, 'utf8'));
      const entries = parsed && parsed.plugins && parsed.plugins['papercut@hov'];
      if (Array.isArray(entries)) {
        for (const entry of entries) {
          const installPath = entry && typeof entry.installPath === 'string' ? entry.installPath : '';
          if (installPath && fs.existsSync(path.join(installPath, 'hooks', 'papercut-hooks.js'))) {
            return fs.realpathSync(installPath);
          }
        }
      }
    }
  } catch {
    // Fall back to repo copy on unreadable or absent installed_plugins.json.
  }
  return fs.realpathSync(repoCopy);
}

/**
 * Declarative registry of all ScriptC-compiled native targets.
 * Order determines default build order when `build-native.mjs` runs without `--target`.
 */
const TARGETS = Object.freeze({
  'hov-hooks': Object.freeze({
    id: 'hov-hooks',
    description: 'Unified Claude Code & Antigravity CLI hook dispatcher',
    rootRel: 'hooks',
    entryRel: 'bin/hov-hooks.js',
    binEnvOverride: 'HOV_NATIVE_BIN',
    versionArgs: ['--version'],
    versionMatch: 'hov-hooks',
    defaultOptimization: 'release',
  }),
  'hov-statusline': Object.freeze({
    id: 'hov-statusline',
    description: 'Unified Claude Code & Antigravity CLI statusline and title renderer',
    rootRel: 'statusline-stack',
    entryRel: 'hov-statusline.mjs',
    binEnvOverride: 'HOV_STATUSLINE_NATIVE_BIN',
    versionArgs: ['--version'],
    versionMatch: 'hov-statusline',
    defaultOptimization: 'release',
  }),
  'papercut-hooks': Object.freeze({
    id: 'papercut-hooks',
    description: 'Standalone papercut plugin hook dispatcher (Read ceiling, StructuredOutput unwrap, failure capture)',
    rootRel: 'plugins/papercut',
    entryRel: 'hooks/papercut-hooks.js',
    binEnvOverride: 'PAPERCUT_NATIVE_BIN',
    versionArgs: ['--version'],
    versionMatch: 'papercut-hooks',
    defaultOptimization: 'release',
    resolveRoot: resolvePapercutRoot,
  }),
});

const TARGET_IDS = Object.freeze(Object.keys(TARGETS));

function getTarget(id) {
  const target = TARGETS[id];
  if (!target) {
    throw new Error(`unknown native target '${id}' (valid: ${TARGET_IDS.join(', ')})`);
  }
  return target;
}

function listTargetIds() {
  return [...TARGET_IDS];
}

function resolveTargetRoot(repoRoot, target, opts = {}) {
  if (opts.rootOverride) return fs.realpathSync(path.resolve(opts.rootOverride));
  if (typeof target.resolveRoot === 'function') {
    return target.resolveRoot(repoRoot, opts);
  }
  return fs.realpathSync(path.join(repoRoot, target.rootRel));
}

/**
 * Strip JS comments while preserving string/template/regex literals so commented-out
 * `require()` or `import` examples do not pollute static dependency tracing.
 */
function stripComments(src) {
  let out = '';
  let i = 0;
  const n = src.length;
  // Track previous non-whitespace token kind to distinguish regex literals from division.
  let prev = 'start';
  const REGEX_PREV_WORDS = new Set([
    'return', 'throw', 'case', 'in', 'instanceof', 'typeof', 'void', 'delete',
    'new', 'yield', 'await', 'of', 'do', 'else',
  ]);

  while (i < n) {
    const ch = src[i];
    const next = src[i + 1];

    // Line comment
    if (ch === '/' && next === '/') {
      i += 2;
      while (i < n && src[i] !== '\n') i += 1;
      continue;
    }
    // Block comment
    if (ch === '/' && next === '*') {
      i += 2;
      while (i < n && !(src[i] === '*' && src[i + 1] === '/')) {
        if (src[i] === '\n') out += '\n';
        i += 1;
      }
      i += 2;
      out += ' ';
      continue;
    }
    // Single- or double-quoted string
    if (ch === "'" || ch === '"') {
      const quote = ch;
      out += ch;
      i += 1;
      while (i < n) {
        const c = src[i];
        out += c;
        i += 1;
        if (c === '\\' && i < n) {
          out += src[i];
          i += 1;
        } else if (c === quote) {
          break;
        }
      }
      prev = 'value';
      continue;
    }
    // Template literal (preserve characters; ignore nested comment syntax inside text)
    if (ch === '`') {
      out += ch;
      i += 1;
      while (i < n) {
        const c = src[i];
        out += c;
        i += 1;
        if (c === '\\' && i < n) {
          out += src[i];
          i += 1;
        } else if (c === '`') {
          break;
        }
      }
      prev = 'value';
      continue;
    }
    // Regex literal
    if (ch === '/' && prev !== 'value') {
      out += ch;
      i += 1;
      let inClass = false;
      while (i < n) {
        const c = src[i];
        out += c;
        i += 1;
        if (c === '\\' && i < n) {
          out += src[i];
          i += 1;
        } else if (c === '[') {
          inClass = true;
        } else if (c === ']') {
          inClass = false;
        } else if (c === '/' && !inClass) {
          break;
        } else if (c === '\n') {
          break;
        }
      }
      prev = 'value';
      continue;
    }

    if (/[A-Za-z0-9_$]/.test(ch)) {
      let word = ch;
      i += 1;
      while (i < n && /[A-Za-z0-9_$]/.test(src[i])) {
        word += src[i];
        i += 1;
      }
      out += word;
      prev = REGEX_PREV_WORDS.has(word) ? 'op' : 'value';
      continue;
    }

    out += ch;
    if (!/\s/.test(ch)) {
      prev = (ch === ')' || ch === ']' || ch === '}') ? 'value' : 'op';
    }
    i += 1;
  }
  return out;
}

function extractRelativeSpecifiers(src) {
  const clean = stripComments(src);
  const specs = [];
  const patterns = [
    /\brequire\(\s*['"](\.[^'"]+)['"]\s*\)/g,
    /\b(?:import|export)\s+(?:[^'"`;]*?\s+from\s+)?['"](\.[^'"]+)['"]/g,
    /\bimport\(\s*['"](\.[^'"]+)['"]\s*\)/g,
  ];
  for (const re of patterns) {
    let m;
    while ((m = re.exec(clean)) !== null) {
      specs.push(m[1]);
    }
  }
  return specs;
}

function resolveLocalModule(fromFile, specifier) {
  const base = path.resolve(path.dirname(fromFile), specifier);
  const candidates = [
    base,
    `${base}.js`,
    `${base}.mjs`,
    `${base}.cjs`,
    path.join(base, 'index.js'),
    path.join(base, 'index.mjs'),
    path.join(base, 'index.cjs'),
  ];
  for (const cand of candidates) {
    try {
      if (fs.statSync(cand).isFile()) return fs.realpathSync(cand);
    } catch {
      // Try next candidate.
    }
  }
  throw new Error(`unresolved local import '${specifier}' from ${fromFile}`);
}

/**
 * Walk the exact transitive static dependency graph starting at `entryRel`
 * under `rootDir`. Returns POSIX-normalized paths relative to `rootDir`, sorted
 * lexicographically. Throws if any relative import cannot be resolved or
 * escapes `rootDir`.
 */
function traceTargetSources(rootDir, entryRel) {
  const rootReal = fs.realpathSync(rootDir);
  const entryAbs = fs.realpathSync(path.join(rootReal, entryRel));
  const seen = new Set();
  const stack = [entryAbs];

  while (stack.length > 0) {
    const file = stack.pop();
    if (seen.has(file)) continue;
    seen.add(file);
    const src = fs.readFileSync(file, 'utf8');
    for (const spec of extractRelativeSpecifiers(src)) {
      const resolved = resolveLocalModule(file, spec);
      stack.push(resolved);
    }
  }

  return [...seen]
    .map((abs) => {
      const rel = path.relative(rootReal, abs).split(path.sep).join('/');
      if (!rel || rel === '..' || rel.startsWith('../') || path.isAbsolute(rel)) {
        throw new Error(`compiled source escapes target root (${rootReal}): ${abs}`);
      }
      return rel;
    })
    .sort();
}

/**
 * Compute a deterministic SHA-256 over `SCRIPTC_VERSION` and every file listed
 * in `sourceFiles` under `rootDir`.
 */
function computeTargetSourceHash(rootDir, sourceFiles) {
  const hash = crypto.createHash('sha256');
  hash.update(`scriptc:${SCRIPTC_VERSION}\n`);
  for (const rel of sourceFiles) {
    const abs = path.join(rootDir, rel);
    const bytes = fs.readFileSync(abs);
    hash.update(`file:${rel}:${bytes.length}\n`);
    hash.update(bytes);
    hash.update('\n');
  }
  return hash.digest('hex');
}

/**
 * Resolve the platform key in `SCRIPTC_ARCHIVES` for the current host, or null.
 */
function hostArchiveKey(platform = process.platform, arch = process.arch) {
  if (platform === 'darwin' && (arch === 'arm64' || arch === 'x64')) {
    return `${platform}-${arch}`;
  }
  if (platform === 'linux' && (arch === 'x64' || arch === 'arm64')) {
    return `${platform}-${arch}-gnu`;
  }
  return null;
}

module.exports = {
  SCRIPTC_VERSION,
  SCRIPTC_ARCHIVES,
  TARGETS,
  TARGET_IDS,
  getTarget,
  listTargetIds,
  resolveTargetRoot,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
};
