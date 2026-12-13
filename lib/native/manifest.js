'use strict';
/**
 * Declarative native-target manifest loader, static dependency-graph tracer,
 * and deterministic source hasher (issue #1256).
 *
 * Single source of truth for both hov-stack's built-in `lib/native/targets.json`
 * and any external repository's `hov-native.manifest.v1` file (`--manifest`).
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const MANIFEST_SCHEMA = 'hov-native.manifest.v1';
const DEFAULT_MANIFEST_PATH = path.join(__dirname, 'targets.json');

function defaultConfigDir(env = process.env) {
  return env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
}

function deepFreeze(obj) {
  if (!obj || typeof obj !== 'object' || Object.isFrozen(obj)) return obj;
  Object.freeze(obj);
  for (const val of Object.values(obj)) {
    deepFreeze(val);
  }
  return obj;
}

/**
 * Expand leading `~` and `${VAR}` / `${VAR:-default}` placeholders in a
 * declarative directory strategy path without invoking a shell.
 */
function expandPathTemplate(raw, env = process.env) {
  const home = env.HOME || os.homedir();
  const expandedEnv = String(raw || '').replace(
    /\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}/g,
    (_, name, fallback = '') => {
      const val = env[name];
      return typeof val === 'string' && val.length > 0 ? val : fallback;
    }
  );
  if (expandedEnv === '~') return home;
  if (expandedEnv.startsWith('~/')) return path.join(home, expandedEnv.slice(2));
  return expandedEnv;
}

/**
 * Resolve an installed Claude Code plugin cache root when it carries `entryRel`,
 * returning null otherwise so an ordered `rootStrategies` chain can fall through.
 */
function resolvePluginCacheRoot(pluginKey, target, opts = {}) {
  const env = opts.env || process.env;
  const cfgDir = opts.configDir || defaultConfigDir(env);
  const installedFile = path.join(cfgDir, 'plugins', 'installed_plugins.json');
  try {
    if (fs.existsSync(installedFile)) {
      const parsed = JSON.parse(fs.readFileSync(installedFile, 'utf8'));
      const entries = parsed && parsed.plugins && parsed.plugins[pluginKey];
      if (Array.isArray(entries)) {
        for (const entry of entries) {
          const installPath = entry && typeof entry.installPath === 'string' ? entry.installPath : '';
          if (installPath && fs.existsSync(path.join(installPath, target.entryRel))) {
            return fs.realpathSync(installPath);
          }
        }
      }
    }
  } catch {
    // Fall through to next strategy on unreadable or absent installed_plugins.json.
  }
  return null;
}

/**
 * Resolve an installed host directory (e.g. `dir:${WSL_CDP_DIR:-~/.local/share/wsl-cdp}`)
 * when it exists and carries `entryRel`, returning null otherwise.
 */
function resolveInstalledDirRoot(pathExpr, target, opts = {}) {
  const env = opts.env || process.env;
  const expanded = expandPathTemplate(pathExpr, env);
  if (!expanded) return null;
  const candidate = path.resolve(expanded);
  try {
    if (fs.existsSync(path.join(candidate, target.entryRel))) {
      return fs.realpathSync(candidate);
    }
  } catch {
    // Fall through to next strategy on unreadable/missing directory.
  }
  return null;
}

/**
 * Pluggable root-resolution strategy registry (Open/Closed Principle).
 * Each strategy returns a canonical directory path when applicable, or null
 * to fall through to the next entry in `target.rootStrategies`.
 */
const ROOT_STRATEGIES = new Map([
  ['repo', ({ baseDir, target }) => fs.realpathSync(path.join(baseDir, target.rootRel))],
  ['plugin-cache', ({ arg, target, opts }) => resolvePluginCacheRoot(arg, target, opts)],
  ['dir', ({ arg, target, opts }) => resolveInstalledDirRoot(arg, target, opts)],
]);

function registerRootStrategy(name, resolver) {
  if (typeof name !== 'string' || !name) {
    throw new Error('root strategy name must be a non-empty string');
  }
  if (typeof resolver !== 'function') {
    throw new Error(`root strategy resolver for '${name}' must be a function`);
  }
  ROOT_STRATEGIES.set(name, resolver);
}

/**
 * Validate and normalize a `hov-native.manifest.v1` JSON object.
 */
function parseManifestObject(raw, sourceLabel = '<inline>') {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error(`invalid native manifest (${sourceLabel}): expected JSON object`);
  }
  if (raw.schema !== MANIFEST_SCHEMA) {
    throw new Error(
      `unsupported native manifest schema in ${sourceLabel}: expected '${MANIFEST_SCHEMA}', got '${raw.schema}'`
    );
  }
  const compiler = raw.compiler;
  if (!compiler || typeof compiler !== 'object' || typeof compiler.name !== 'string' || !compiler.name) {
    throw new Error(`invalid native manifest (${sourceLabel}): missing compiler.name`);
  }
  if (typeof compiler.version !== 'string' || !compiler.version) {
    throw new Error(`invalid native manifest (${sourceLabel}): missing compiler.version`);
  }
  if (!Array.isArray(raw.targets) || raw.targets.length === 0) {
    throw new Error(`invalid native manifest (${sourceLabel}): targets must be a non-empty array`);
  }

  const targetsById = {};
  const targetIds = [];
  for (const item of raw.targets) {
    if (!item || typeof item !== 'object') {
      throw new Error(`invalid native manifest (${sourceLabel}): target entry must be an object`);
    }
    for (const field of ['id', 'rootRel', 'entryRel']) {
      if (typeof item[field] !== 'string' || !item[field]) {
        throw new Error(`invalid native manifest (${sourceLabel}): target missing required '${field}'`);
      }
    }
    if (targetsById[item.id]) {
      throw new Error(`invalid native manifest (${sourceLabel}): duplicate target id '${item.id}'`);
    }
    let rootStrategies;
    if (Array.isArray(item.rootStrategies) && item.rootStrategies.length > 0) {
      for (const s of item.rootStrategies) {
        if (typeof s !== 'string' || !s) {
          throw new Error(`invalid native manifest (${sourceLabel}): target '${item.id}' has invalid rootStrategies entry`);
        }
      }
      rootStrategies = [...item.rootStrategies];
    } else if (typeof item.rootStrategy === 'string' && item.rootStrategy) {
      rootStrategies = [item.rootStrategy];
    } else {
      rootStrategies = ['repo'];
    }
    const normalized = {
      id: item.id,
      description: typeof item.description === 'string' ? item.description : '',
      rootRel: item.rootRel,
      entryRel: item.entryRel,
      binEnvOverride: typeof item.binEnvOverride === 'string' ? item.binEnvOverride : '',
      versionArgs: Array.isArray(item.versionArgs) && item.versionArgs.length > 0 ? [...item.versionArgs] : ['--version'],
      versionMatch: typeof item.versionMatch === 'string' && item.versionMatch ? item.versionMatch : item.id,
      defaultOptimization: typeof item.defaultOptimization === 'string' ? item.defaultOptimization : 'release',
      strip: item.strip !== false,
      rootStrategy: rootStrategies[0],
      rootStrategies,
      routes: Array.isArray(item.routes) ? item.routes : [],
    };
    targetsById[normalized.id] = normalized;
    targetIds.push(normalized.id);
  }

  return deepFreeze({
    schema: raw.schema,
    compiler: {
      name: compiler.name,
      version: compiler.version,
      archives: compiler.archives && typeof compiler.archives === 'object' ? compiler.archives : {},
    },
    targets: targetsById,
    targetIds,
  });
}

/**
 * Load a `hov-native.manifest.v1` JSON file from disk.
 * When `manifestPath` is the built-in `lib/native/targets.json`, `baseDir`
 * defaults to the repository root (`../..`). For external manifests (e.g.
 * `<repo>/.hov-native.json`), `baseDir` defaults to the manifest's directory.
 */
function loadManifest(manifestPath = DEFAULT_MANIFEST_PATH, opts = {}) {
  const absPath = path.resolve(manifestPath);
  const raw = JSON.parse(fs.readFileSync(absPath, 'utf8'));
  const parsed = parseManifestObject(raw, absPath);
  const isBuiltin = fs.realpathSync(absPath) === fs.realpathSync(DEFAULT_MANIFEST_PATH);
  const baseDir = opts.baseDir
    ? path.resolve(opts.baseDir)
    : (isBuiltin ? path.resolve(path.dirname(absPath), '..', '..') : path.dirname(absPath));
  return Object.freeze({
    ...parsed,
    manifestPath: absPath,
    baseDir,
    getTarget(id) {
      const target = parsed.targets[id];
      if (!target) {
        throw new Error(`unknown native target '${id}' (valid: ${parsed.targetIds.join(', ')})`);
      }
      return target;
    },
    listTargetIds() {
      return [...parsed.targetIds];
    },
  });
}

function resolveTargetRoot(baseDir, target, opts = {}) {
  if (opts.rootOverride) return fs.realpathSync(path.resolve(opts.rootOverride));
  if (typeof target.resolveRoot === 'function') {
    return target.resolveRoot(baseDir, opts);
  }
  if (opts.repoOnly) {
    return fs.realpathSync(path.join(baseDir, target.rootRel));
  }
  const strategies = Array.isArray(target.rootStrategies) && target.rootStrategies.length > 0
    ? target.rootStrategies
    : [typeof target.rootStrategy === 'string' && target.rootStrategy ? target.rootStrategy : 'repo'];
  for (const spec of strategies) {
    const colon = spec.indexOf(':');
    const name = colon >= 0 ? spec.slice(0, colon) : spec;
    const arg = colon >= 0 ? spec.slice(colon + 1) : '';
    const resolver = ROOT_STRATEGIES.get(name);
    if (!resolver) {
      throw new Error(`unknown rootStrategy '${spec}' for target '${target.id}'`);
    }
    const resolved = resolver({ arg, baseDir, target, opts });
    if (resolved) return resolved;
  }
  return fs.realpathSync(path.join(baseDir, target.rootRel));
}

function assertRouteFieldSafe(val, label) {
  if (typeof val !== 'string' || !val || /[\t\r\n\0]/.test(val)) {
    throw new Error(`invalid route field '${label}': ${JSON.stringify(val)}`);
  }
}

function shSingleQuote(val) {
  if (typeof val !== 'string' || val.includes('\0')) {
    throw new Error(`invalid shell literal: ${JSON.stringify(val)}`);
  }
  return `'${val.replace(/'/g, "'\\''")}'`;
}

function collectSerializedRoutes(target) {
  const routes = Array.isArray(target && target.routes) ? target.routes : [];
  const entries = [];
  for (const route of routes) {
    if (!route || typeof route !== 'object') continue;
    const sub = route.subcommand;
    if (typeof sub !== 'string' || !sub) continue;
    const flagsList = [];
    if (route.needsNodeBin) flagsList.push('node_bin');
    const flags = flagsList.length > 0 ? flagsList.join(',') : '-';

    let kind = '';
    let key = '';
    if (route.launcher === 'node-hook') {
      if (route.flagWrap) {
        kind = 'flagWrap';
        key = `${route.flagWrap.hookId}|${route.flagWrap.script}|${route.flagWrap.profiles}`;
      } else if (Array.isArray(route.entryArgs) && route.entryArgs.length > 0) {
        kind = 'entryArgs';
        key = `${target.entryRel}|${route.entryArgs.join('|')}`;
      } else if (route.script) {
        kind = 'script';
        key = route.script;
      }
    } else if (route.script && route.launcher && route.launcher !== 'internal') {
      kind = route.launcher;
      key = route.script;
    }
    if (!kind || !key) continue;
    assertRouteFieldSafe(kind, 'kind');
    if (kind.includes('|')) {
      throw new Error(`invalid route kind (must not contain '|'): ${JSON.stringify(kind)}`);
    }
    assertRouteFieldSafe(key, 'key');
    assertRouteFieldSafe(sub, 'subcommand');
    assertRouteFieldSafe(flags, 'flags');
    entries.push({ kind, key, sub, flags });
  }
  return entries;
}

/**
 * Serialize a target's declarative `routes` into the deterministic 4-column
 * tab-separated table consumed by `hov_native_route_lookup` in
 * `hooks/lib/native-dispatch.sh`:
 *   <kind>\t<key>\t<subcommand>\t<flags-or-dash>
 *
 * Pure data (never sourced or eval'd by shells). Every field is non-empty so
 * POSIX `IFS=<tab> read` never collapses adjacent delimiters.
 */
function serializeTargetRoutes(target) {
  const entries = collectSerializedRoutes(target);
  const lines = entries.map(({ kind, key, sub, flags }) => `${kind}\t${key}\t${sub}\t${flags}`);
  return lines.length > 0 ? `${lines.join('\n')}\n` : '';
}

/**
 * Serialize an immutable generation's `root`, `files`, and `routes` metadata
 * into a single POSIX `/bin/sh` helper (`<genDir>/dispatch.sh`) so
 * `hooks/lib/native-dispatch.sh` can load it via one buffered `.` read instead
 * of ~2,700 1-byte `read -r` syscalls under `dash`.
 *
 * Lives in the same immutable generation directory as the compiled native
 * executable (identical trust boundary). Every literal is POSIX single-quoted.
 */
function serializeTargetDispatch(target, rootDir, sourceFiles) {
  const entries = collectSerializedRoutes(target);
  const files = Array.isArray(sourceFiles) ? sourceFiles : [];
  const lines = [
    '# shellcheck shell=sh',
    '# Generated by lib/native/store.js — immutable generation dispatch sidecar.',
    `_hnd_d_root=${shSingleQuote(rootDir)}`,
  ];
  if (files.length === 0) {
    lines.push('_hnd_d_check_files() { return 1; }');
  } else {
    lines.push('_hnd_d_check_files() {');
    lines.push('  for _hnd_f in \\');
    for (const rel of files) {
      lines.push(`    ${shSingleQuote(rel)} \\`);
    }
    lines.push('  ; do');
    lines.push('    [ -f "$_hnd_dir/$_hnd_f" ] && [ ! "$_hnd_dir/$_hnd_f" -nt "$_hnd_exe" ] || return 1');
    lines.push('  done');
    lines.push('  return 0');
    lines.push('}');
  }
  lines.push('_hnd_d_route_lookup() {');
  lines.push('  case "$1|$2" in');
  for (const { kind, key, sub, flags } of entries) {
    const flagAssign = flags === '-' ? '_HOV_NATIVE_FLAGS=' : `_HOV_NATIVE_FLAGS=${shSingleQuote(flags)}`;
    lines.push(`    ${shSingleQuote(`${kind}|${key}`)}) _HOV_NATIVE_SUBCMD=${shSingleQuote(sub)}; ${flagAssign}; return 0 ;;`);
  }
  lines.push('    *) return 1 ;;');
  lines.push('  esac');
  lines.push('}');
  return `${lines.join('\n')}\n`;
}

/**
 * Strip JS/TS comments while preserving string/template/regex literals so
 * commented-out `require()` or `import` examples do not pollute static
 * dependency tracing.
 */
function stripComments(src) {
  let out = '';
  let i = 0;
  const n = src.length;
  let prev = 'start';
  const REGEX_PREV_WORDS = new Set([
    'return', 'throw', 'case', 'in', 'instanceof', 'typeof', 'void', 'delete',
    'new', 'yield', 'await', 'of', 'do', 'else',
  ]);

  while (i < n) {
    const ch = src[i];
    const next = src[i + 1];

    if (ch === '/' && next === '/') {
      i += 2;
      while (i < n && src[i] !== '\n') i += 1;
      continue;
    }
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
    /\b(?:import|export)\s+(?:type\s+)?(?:[^'"`;]*?\s+from\s+)?['"](\.[^'"]+)['"]/g,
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
  const candidates = [base];
  // Support TypeScript NodeNext/ESM `.js` -> `.ts`/`.tsx` specifier mapping.
  if (base.endsWith('.js')) {
    const stem = base.slice(0, -3);
    candidates.push(`${stem}.ts`, `${stem}.tsx`);
  } else if (base.endsWith('.mjs')) {
    candidates.push(`${base.slice(0, -4)}.mts`);
  } else if (base.endsWith('.cjs')) {
    candidates.push(`${base.slice(0, -4)}.cts`);
  }
  candidates.push(
    `${base}.js`,
    `${base}.mjs`,
    `${base}.cjs`,
    `${base}.ts`,
    `${base}.mts`,
    `${base}.cts`,
    `${base}.tsx`,
    path.join(base, 'index.js'),
    path.join(base, 'index.mjs'),
    path.join(base, 'index.cjs'),
    path.join(base, 'index.ts'),
    path.join(base, 'index.mts'),
    path.join(base, 'index.cts'),
  );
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
 * Compute a deterministic SHA-256 over the compiler fingerprint and every file
 * listed in `sourceFiles` under `rootDir`.
 */
function computeTargetSourceHash(rootDir, sourceFiles, compilerFingerprint) {
  const fp = compilerFingerprint || `scriptc:${loadManifest().compiler.version}`;
  const hash = crypto.createHash('sha256');
  hash.update(`${fp}\n`);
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
 * Resolve the archive key in `compiler.archives` for the current host, or null.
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
  MANIFEST_SCHEMA,
  DEFAULT_MANIFEST_PATH,
  parseManifestObject,
  loadManifest,
  expandPathTemplate,
  registerRootStrategy,
  resolveTargetRoot,
  serializeTargetRoutes,
  serializeTargetDispatch,
  stripComments,
  extractRelativeSpecifiers,
  resolveLocalModule,
  traceTargetSources,
  computeTargetSourceHash,
  hostArchiveKey,
};
