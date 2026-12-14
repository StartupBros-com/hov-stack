// Render-path PR association & compaction-count scanner for local-statusline.
// Separated from pr-links.mjs's detached `--refresh` CLI worker so the render
// hot path compiles 100% statically with ScriptC (`--node-islands=off`, 0
// deferred sites) while the background refresh child keeps `killSignal: SIGKILL`.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

export const READ_MAX = 1048576;
export const STATE_TTL = 120000;
export const key = (s) => createHash('sha256').update(s).digest('hex').slice(0, 24);
export const cacheDir = () => process.env.STATUSLINE_PR_CACHE_DIR || path.join(os.homedir(), '.cache', 'claude-statusline');
export const statePath = (session) => path.join(cacheDir(), `states-${key(session)}.json`);
export const fresh = (cache) => cache && Number.isFinite(cache.at) && Date.now() >= cache.at && Date.now() - cache.at < STATE_TTL;

export function readJson(file, max = READ_MAX) {
  let fd;
  try {
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size > max) return null;
    return JSON.parse(fs.readFileSync(fd, 'utf8'));
  } catch { return null; } finally { if (fd !== undefined) fs.closeSync(fd); }
}

export function atomicJson(file, value) {
  const temporary = `${file}.${process.pid}.tmp`;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    fs.writeFileSync(temporary, JSON.stringify(value), { mode: 0o600 });
    fs.renameSync(temporary, file);
  } finally { try { fs.unlinkSync(temporary); } catch { /* renamed or unavailable */ } }
}

export function parsePr(url) {
  if (typeof url !== 'string') return null;
  const m = /^https:\/\/github\.com\/([A-Za-z0-9-]{1,39})\/([A-Za-z0-9_.-]{1,100})\/pull\/([1-9][0-9]{0,9})$/.exec(url);
  if (!m || m[2] === '.' || m[2] === '..') return null;
  const repo = `${m[1]}/${m[2]}`.toLowerCase();
  return { repo, number: Number(m[3]), url: `https://github.com/${repo}/pull/${m[3]}` };
}

function readJsonIfContains(file, needleBuf, max = READ_MAX) {
  let fd;
  try {
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size === 0 || st.size > max) return null;
    const buf = Buffer.allocUnsafe(st.size);
    let offset = 0;
    while (offset < st.size) {
      const got = fs.readSync(fd, buf, offset, st.size - offset, offset);
      if (got <= 0) break;
      offset += got;
    }
    const view = offset === st.size ? buf : buf.subarray(0, offset);
    if (needleBuf instanceof Uint8Array && view.indexOf(needleBuf) < 0) return null;
    return JSON.parse(view.toString('utf8'));
  } catch { return null; } finally { if (fd !== undefined) fs.closeSync(fd); }
}

function nativeLinks(session) {
  const matches = (d) => d && (d.sessionId === session || d.resumeSessionId === session);
  const links = (d) => Array.isArray(d.children) ? d.children.filter((c) => c?.kind === 'pr').map((c) => c.href) : [];
  const needleBuf = typeof session === 'string' && session && !/[\\"\x00-\x1f]/.test(session)
    ? Buffer.from(session, 'utf8')
    : null;
  const current = process.env.CLAUDE_JOB_DIR;
  const found = [];
  if (current) {
    const d = readJsonIfContains(path.join(current, 'state.json'), needleBuf);
    if (matches(d)) found.push(...links(d));
  }
  // Bounded discovery for resumed jobs. Read only state.json, never job output.
  let dir;
  try {
    dir = fs.opendirSync(path.join(os.homedir(), '.claude', 'jobs'));
    const until = Date.now() + 25;
    for (let i = 0; i < 256 && Date.now() < until; i++) {
      const entry = dir.readSync();
      if (!entry) break;
      if (!entry.isDirectory()) continue;
      const d = readJsonIfContains(path.join(dir.path, entry.name, 'state.json'), needleBuf, 65536);
      if (matches(d)) found.push(...links(d));
    }
  } catch { /* interactive session or unavailable metadata */ } finally { if (dir) dir.closeSync(); }
  return found;
}

// How long one render may spend reading the transcript. A session file can run
// to gigabytes, so a first read is spread over several renders.
function scanBudgetMs() {
  const raw = process.env.STATUSLINE_TRANSCRIPT_SCAN_MS;
  const n = /^\d{1,4}$/.test(raw ?? '') ? Number(raw) : NaN;
  return n <= 1000 ? n : 40;
}

// The two records the scan reads. Quotes inside a JSON string are escaped, so
// each marker matches a record's own field and not a message that quotes it.
const MARKERS = [Buffer.from('"pr-link"'), Buffer.from('"compact_boundary"')];

// The complete lines of bytes[start, end) that carry a marker, decoded. Lines
// without one are never decoded, which is what keeps a large file cheap.
function forEachMarkedLine(bytes, start, end, each) {
  const next = MARKERS.map((m) => bytes.indexOf(m, start));
  for (let from = start; from < end;) {
    let hit = -1;
    for (let i = 0; i < MARKERS.length; i++) {
      if (next[i] >= 0 && next[i] < from) next[i] = bytes.indexOf(MARKERS[i], from);
      if (next[i] >= 0 && next[i] < end && (hit < 0 || next[i] < hit)) hit = next[i];
    }
    if (hit < 0) return;
    const lineEnd = bytes.indexOf(10, hit);
    each(bytes.subarray(Math.max(start, bytes.lastIndexOf(10, hit) + 1), lineEnd).toString('utf8'));
    from = lineEnd + 1;
  }
}

const BACK_PIECE = 262144;

function readPiece(fd, buffer, cursor, limit, each, piece = READ_MAX) {
  const want = Math.min(piece, buffer.length, limit - cursor.at);
  const length = want > 0 ? fs.readSync(fd, buffer, 0, want, cursor.at) : 0;
  if (!length) return false;
  const bytes = buffer.subarray(0, length);
  const end = bytes.lastIndexOf(10);
  if (end >= 0) {
    const start = cursor.skipping ? bytes.indexOf(10) + 1 : 0;
    forEachMarkedLine(bytes, start, end, each);
    cursor.at += end + 1;
    cursor.skipping = false;
    return true;
  }
  if (length < piece) return false;
  cursor.at += length;
  cursor.skipping = true;
  return true;
}

function lastLineStart(fd, size, buffer) {
  const length = Math.min(buffer.length, size);
  const got = length ? fs.readSync(fd, buffer, 0, length, size - length) : 0;
  const end = buffer.subarray(0, got).lastIndexOf(10);
  if (end >= 0) return { at: size - length + end + 1, skipping: false };
  return length === size ? { at: 0, skipping: false } : { at: size, skipping: true };
}

const whole = (n) => Number.isSafeInteger(n) && n >= 0;

function scanTranscript(session, transcript) {
  if (typeof transcript !== 'string' || !transcript) return { urls: [], compactions: 0, complete: false };
  const file = path.join(cacheDir(), `links-${key(session)}.json`);
  let saved = readJson(file);
  let fd;
  try {
    fd = fs.openSync(transcript, fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
    const st = fs.fstatSync(fd);
    if (!st.isFile()) return { urls: [], compactions: 0, complete: false };
    const buffer = Buffer.allocUnsafe(Math.min(READ_MAX, st.size));
    const followed = saved?.path === transcript && saved?.ino === st.ino && saved?.dev === st.dev && whole(saved?.offset) && saved.offset <= st.size;
    if (!followed) {
      const { at, skipping } = lastLineStart(fd, st.size, buffer);
      saved = { path: transcript, ino: st.ino, dev: st.dev, offset: at, urls: Array.isArray(saved?.urls) ? saved.urls : [], skipping };
    }
    if (!followed || !whole(saved.compactions) || !whole(saved.from) || !whole(saved.back?.at) || saved.back.at > saved.from || saved.from > saved.offset || saved.countedTo !== saved.offset) {
      saved.compactions = 0;
      saved.from = saved.offset;
      saved.back = { at: 0, skipping: false };
    }
    const urls = new Set(Array.isArray(saved.urls) ? saved.urls.filter((u) => parsePr(u)) : []);
    const each = (line) => {
      try {
        const d = JSON.parse(line);
        if (d.type === 'pr-link' && d.sessionId === session) {
          const pr = parsePr(d.prUrl);
          if (pr && pr.number === d.prNumber) urls.add(pr.url);
        }
        if (d.type === 'system' && d.subtype === 'compact_boundary' && d.isSidechain !== true) saved.compactions += 1;
      } catch { /* non-JSON record */ }
    };
    const until = Date.now() + scanBudgetMs();
    const end = { at: saved.offset, skipping: saved.skipping === true };
    const back = { at: saved.back.at, skipping: saved.back.skipping === true };
    let read = false;
    let current = false;
    do {
      if (!readPiece(fd, buffer, end, st.size, each)) { current = true; break; }
      read = true;
      if (end.at >= st.size) { current = true; break; }
    } while (Date.now() < until);
    const busy = read;
    while (back.at < saved.from && !(busy && Date.now() >= until)) {
      if (!readPiece(fd, buffer, back, saved.from, each, BACK_PIECE)) back.at = saved.from;
      read = true;
      if (busy || Date.now() >= until) break;
    }
    saved.urls = [...urls];
    saved.offset = end.at;
    saved.skipping = end.skipping;
    saved.back = back;
    saved.countedTo = saved.offset;
    if (read) atomicJson(file, saved);
    return { urls: saved.urls, compactions: saved.compactions, complete: current && back.at >= saved.from };
  } catch { return { urls: Array.isArray(saved?.urls) ? saved.urls : [], compactions: 0, complete: false }; }
  finally { if (fd !== undefined) fs.closeSync(fd); }
}

// A render asks for the links and for the count; the file is read once.
let scanned = null;
function transcriptScan(session, transcript) {
  if (!scanned || scanned.session !== session || scanned.transcript !== transcript)
    scanned = { session, transcript, result: scanTranscript(session, transcript) };
  return scanned.result;
}

export function resetTranscriptScanCache() {
  scanned = null;
}

export function sessionCompactions(d) {
  const session = typeof d?.session_id === 'string' && d.session_id.length <= 200 ? d.session_id : '';
  if (!session) return null;
  const { compactions, complete } = transcriptScan(session, d.transcript_path);
  return { count: compactions, complete };
}

export function release(lock, token) {
  try {
    fs.unlinkSync(path.join(lock, token));
    fs.rmdirSync(lock);
  } catch { /* another process recovered it, or nothing was acquired */ }
}

export function acquire(lock) {
  const token = randomUUID();
  const temporary = `${lock}.${token}`;
  try {
    fs.mkdirSync(path.dirname(lock), { recursive: true, mode: 0o700 });
    try {
      if (Date.now() - fs.statSync(lock).mtimeMs > 30000) {
        const names = fs.readdirSync(lock);
        if (names.length === 1 && /^[a-f0-9-]{36}$/.test(String(names[0]))) release(lock, String(names[0]));
      }
    } catch { /* absent lock */ }
    fs.mkdirSync(temporary, { mode: 0o700 });
    fs.writeFileSync(path.join(temporary, token), '', { mode: 0o600 });
    fs.renameSync(temporary, lock);
    return token;
  } catch { return null; } finally { release(temporary, token); }
}

function resolveRefreshHelperPath() {
  if (process.env.HOV_STATUSLINE_DIR) {
    return path.join(process.env.HOV_STATUSLINE_DIR, 'pr-links.mjs');
  }
  return path.join(path.dirname(fileURLToPath(import.meta.url)), 'pr-links.mjs');
}

export function prStates(session, prs) {
  if (typeof session !== 'string' || !session || !prs.length) return {};
  const file = statePath(session);
  const saved = readJson(file);
  if (fresh(saved)) return saved.states && typeof saved.states === 'object' ? saved.states : {};
  if (process.env.STATUSLINE_PR_REFRESH !== '0') {
    const lock = `${file}.lock`, token = acquire(lock);
    if (token) {
      try {
        const nodeBin = process.argv[0] === 'scriptc'
          ? (process.env.HOV_NODE_BIN || 'node')
          : process.execPath;
        const child = spawn(nodeBin, [resolveRefreshHelperPath(), '--refresh', session, JSON.stringify(prs.map((p) => p.url)), token], {
          detached: true, stdio: 'ignore', env: process.env,
        });
        child.on('error', () => release(lock, token));
        child.unref();
      } catch { release(lock, token); }
    }
  }
  return {};
}

export function sessionPrs(d) {
  const urls = [];
  const session = typeof d.session_id === 'string' && d.session_id.length <= 200 ? d.session_id : '';
  if (session) {
    urls.push(...nativeLinks(session));
    urls.push(...transcriptScan(session, d.transcript_path).urls);
  }
  const current = parsePr(d.pr?.url);
  if (current && current.number === d.pr?.number) urls.push(current.url);
  const distinct = new Map();
  for (const url of urls) {
    const pr = parsePr(url);
    if (pr) distinct.set(pr.url, pr);
  }
  const prs = [...distinct.values()];
  const primary = current?.repo || prs[0]?.repo;
  const owners = new Map();
  for (const pr of prs) {
    const [owner, repo] = pr.repo.split('/');
    if (!owners.has(repo)) owners.set(repo, new Set());
    owners.get(repo).add(owner);
  }
  return prs.map((pr, i) => {
    const repo = pr.repo.split('/')[1];
    let label = `${pr.repo === primary ? '' : owners.get(repo).size > 1 ? pr.repo : repo}#${pr.number}`;
    if (label.length > 104) label = `${label.slice(0, 75)}…~${i + 1}#${pr.number}`;
    return { ...pr, label };
  });
}
