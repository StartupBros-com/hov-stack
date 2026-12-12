#!/usr/bin/env node
/**
 * SessionStart Hook: keep Claude Code's gateway model cache current
 *
 * Claude Code fills the /model picker for an LLM gateway from
 * <config dir>/cache/gateway-models.json, which only its own discovery request
 * (GET <ANTHROPIC_BASE_URL>/v1/models?limit=1000) rewrites. That request is
 * skipped when no credential resolves from ANTHROPIC_AUTH_TOKEN, an
 * apiKeyHelper or an API key ("[gatewayDiscovery] skipped: no credential"), and
 * a credential that lives only in ANTHROPIC_CUSTOM_HEADERS does not count
 * (llm-gateway-protocol docs, "Model discovery"). A new gateway route then never
 * shows up in /model until someone refreshes the file by hand.
 *
 * This hook makes the same request for exactly that case, with the custom
 * headers as HTTP headers, and rewrites the cache. It mirrors Claude Code:
 *   - same path and query, 3 s default timeout (or the
 *     CLAUDE_CODE_GATEWAY_MODEL_DISCOVERY_TIMEOUT_MS value), no redirects;
 *   - keeps entries whose id contains "claude" or "anthropic", any case;
 *   - cache file {baseUrl, fetchedAt, models:[{id, display_name, description}]}
 *     under CLAUDE_CONFIG_DIR (else ~/.claude)/cache, mode 600.
 * It acts only when discovery is switched on
 * (CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY), ANTHROPIC_BASE_URL is a
 * non-Anthropic address, no CLAUDE_CODE_USE_* provider is set, no auth token
 * or apiKeyHelper is set, and ANTHROPIC_CUSTOM_HEADERS has a header. An
 * ANTHROPIC_API_KEY in the environment does not stop it (see plan()); the
 * request never sends that key.
 *
 * The cache is read at session start, so a refresh helps the NEXT session; one
 * already running keeps its list.
 *
 * Never blocks session start: the hook starts a detached child and returns at
 * once with no output. The child leaves the existing file untouched on any
 * error, non-200, redirect, timeout, malformed body or empty filtered list, and
 * skips the request when the cache for the same baseUrl is under 60 s old.
 * Header values and the base URL are never printed or logged.
 *
 * Settings: process.env first, then the user's settings.json and
 * settings.local.json "env" blocks (read by code, never printed).
 */
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn } = require('child_process');

const FRESH_MS = 60 * 1000;
const DEFAULT_TIMEOUT_MS = 3000;
const MAX_BODY_BYTES = 8 * 1024 * 1024;
const WANTED_ENV = [
  'ANTHROPIC_BASE_URL',
  'ANTHROPIC_CUSTOM_HEADERS',
  'ANTHROPIC_AUTH_TOKEN',
  'CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY',
  'CLAUDE_CODE_GATEWAY_MODEL_DISCOVERY_TIMEOUT_MS',
];

function configDir() {
  return process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
}

function readJson(file) {
  try {
    const v = JSON.parse(fs.readFileSync(file, 'utf8'));
    return v && typeof v === 'object' ? v : {};
  } catch {
    return {};
  }
}

// Effective values: the process environment wins, then settings.local.json,
// then settings.json (the user-level files Claude Code merges into its env).
function resolveSettings() {
  const dir = configDir();
  const files = [readJson(path.join(dir, 'settings.json')), readJson(path.join(dir, 'settings.local.json'))];
  const out = {};
  for (const name of [...WANTED_ENV]) {
    let v = process.env[name];
    if (v === undefined || v === '') {
      for (const f of files) {
        const e = f.env && typeof f.env === 'object' ? f.env[name] : undefined;
        if (typeof e === 'string' && e !== '') v = e;
      }
    }
    out[name] = typeof v === 'string' ? v : '';
  }
  out.apiKeyHelper = files.some((f) => typeof f.apiKeyHelper === 'string' && f.apiKeyHelper !== '');
  return out;
}

function truthy(v) {
  return /^(1|true|yes|on)$/i.test(String(v || '').trim());
}

function anyProviderVar() {
  return Object.keys(process.env).some((k) => k.startsWith('CLAUDE_CODE_USE_') && truthy(process.env[k]));
}

// Header lines are "Name: value", newline separated; a value may contain colons.
function parseHeaders(raw) {
  const headers = {};
  for (const line of String(raw || '').split(/\r?\n/)) {
    const i = line.indexOf(':');
    if (i <= 0) continue;
    const name = line.slice(0, i).trim();
    const value = line.slice(i + 1).trim();
    if (!/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(name) || value === '') continue;
    headers[name] = value;
  }
  return headers;
}

function normalizeBase(raw) {
  let u;
  try {
    u = new URL(String(raw).trim());
  } catch {
    return null;
  }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
  if (u.username || u.password) return null; // never carry credentials in the URL
  if (u.hostname.toLowerCase() === 'api.anthropic.com') return null;
  return String(raw).trim().replace(/\/+$/, '');
}

// Returns {base, headers, timeoutMs} when the refresh applies, else null.
function plan() {
  const s = resolveSettings();
  if (!truthy(s.CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY)) return null;
  if (anyProviderVar()) return null;
  if (!s.ANTHROPIC_BASE_URL) return null;
  const base = normalizeBase(s.ANTHROPIC_BASE_URL);
  if (!base) return null;
  // Claude Code's own request runs with either of these; leave it to Claude Code. An
  // ANTHROPIC_API_KEY in the environment does not count: interactive Claude Code uses it only
  // after the user approves it at its prompt (customApiKeyResponses), and with a rejected key it
  // still logs "skipped: no credential". When the key is in use, the cost is one duplicate GET.
  if (s.ANTHROPIC_AUTH_TOKEN || s.apiKeyHelper) return null;
  const headers = parseHeaders(s.ANTHROPIC_CUSTOM_HEADERS);
  if (Object.keys(headers).length === 0) return null;
  const t = s.CLAUDE_CODE_GATEWAY_MODEL_DISCOVERY_TIMEOUT_MS;
  const timeoutMs = /^\d+$/.test(t) && Number(t) > 0 ? Number(t) : DEFAULT_TIMEOUT_MS;
  return { base, headers, timeoutMs };
}

function cachePath() {
  return path.join(configDir(), 'cache', 'gateway-models.json');
}

function freshForBase(base, now) {
  const c = readJson(cachePath());
  return c.baseUrl === base && typeof c.fetchedAt === 'number' && now - c.fetchedAt >= 0 && now - c.fetchedAt < FRESH_MS;
}

// Same filter as Claude Code: id contains "claude" or "anthropic", any case.
function filterModels(body) {
  if (!body || typeof body !== 'object' || !Array.isArray(body.data)) return null;
  const models = [];
  for (const e of body.data) {
    if (!e || typeof e.id !== 'string' || e.id === '') continue;
    if (!/claude|anthropic/i.test(e.id)) continue;
    const m = { id: e.id };
    if (typeof e.display_name === 'string') m.display_name = e.display_name;
    if (typeof e.description === 'string') m.description = e.description;
    models.push(m);
  }
  return models;
}

function writeCache(base, models, now) {
  const file = cachePath();
  const dir = path.dirname(file);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = path.join(dir, `.gateway-models.${process.pid}.${now}.tmp`);
  try {
    fs.writeFileSync(tmp, JSON.stringify({ baseUrl: base, fetchedAt: now, models }), { mode: 0o600 });
    fs.chmodSync(tmp, 0o600);
    fs.renameSync(tmp, file);
  } catch (err) {
    try { fs.unlinkSync(tmp); } catch { /* already gone */ }
    throw err;
  }
}

// Runs the request; resolves true when the cache was rewritten. Never throws.
async function refresh() {
  try {
    const p = plan();
    if (!p) return false;
    const now = Date.now();
    if (freshForBase(p.base, now)) return false;
    const res = await fetch(`${p.base}/v1/models?limit=1000`, {
      method: 'GET',
      headers: p.headers,
      redirect: 'manual', // a redirect is a failure: the credential must not follow it
      signal: AbortSignal.timeout(p.timeoutMs),
    });
    if (res.status !== 200) return false;
    const len = Number(res.headers.get('content-length'));
    if (Number.isFinite(len) && len > MAX_BODY_BYTES) return false;
    const text = await res.text();
    if (text.length > MAX_BODY_BYTES) return false;
    const models = filterModels(JSON.parse(text));
    if (!models || models.length === 0) return false;
    writeCache(p.base, models, Date.now());
    return true;
  } catch {
    return false;
  }
}

// The hook proper: decide cheaply, start the detached child, print nothing.
function run(rawInput, opts = {}) {
  try {
    if (!plan()) return rawInput;
    const execPath = opts.execPath || process.execPath;
    const fetchArgs = Array.isArray(opts.fetchArgs) ? opts.fetchArgs : [__filename, '--fetch'];
    const child = spawn(execPath, fetchArgs, {
      detached: true,
      stdio: 'ignore',
      env: process.env,
    });
    child.on('error', () => {});
    child.unref();
  } catch {
    /* fail-open: never break session start */
  }
  return rawInput;
}

function runFetch() {
  // Hard stop a little past the request timeout so the child can never linger.
  const killer = setTimeout(() => process.exit(0), 15000);
  killer.unref();
  refresh().then(() => process.exit(0), () => process.exit(0));
}

module.exports = { run, runFetch, refresh, plan, parseHeaders, filterModels, normalizeBase };

if (require.main === module) {
  if (process.argv.includes('--fetch')) {
    runFetch();
  } else {
    // SessionStart output becomes session context: stay silent, return at once.
    // Stdin (the event payload) is not needed, so it is never waited on.
    run('');
  }
}
