// Session PR associations come from native job children or typed transcript events.
// State is a separate, disposable cache: no network work runs on the render path.
// The pass that reads those events also counts the session's compactions.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const READ_MAX = 1048576;
const key = (s) => createHash('sha256').update(s).digest('hex').slice(0, 24);
const cacheDir = () => process.env.STATUSLINE_PR_CACHE_DIR || path.join(os.homedir(), '.cache', 'claude-statusline');

function readJson(file, max = READ_MAX) {
  let fd;
  try {
    fd = fs.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NONBLOCK);
    const st = fs.fstatSync(fd);
    if (!st.isFile() || st.size > max) return null;
    return JSON.parse(fs.readFileSync(fd, 'utf8'));
  } catch { return null; } finally { if (fd !== undefined) fs.closeSync(fd); }
}

function atomicJson(file, value) {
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

function nativeLinks(session) {
  const matches = (d) => d && (d.sessionId === session || d.resumeSessionId === session);
  const links = (d) => Array.isArray(d.children) ? d.children.filter((c) => c?.kind === 'pr').map((c) => c.href) : [];
  const current = process.env.CLAUDE_JOB_DIR;
  const found = [];
  if (current) {
    const d = readJson(path.join(current, 'state.json'));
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
      const d = readJson(path.join(dir.path, entry.name, 'state.json'), 65536);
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
function* markedLines(bytes, start, end) {
  const next = MARKERS.map((m) => bytes.indexOf(m, start));
  for (let from = start; from < end;) {
    let hit = -1;
    for (let i = 0; i < MARKERS.length; i++) {
      if (next[i] >= 0 && next[i] < from) next[i] = bytes.indexOf(MARKERS[i], from);
      if (next[i] >= 0 && next[i] < end && (hit < 0 || next[i] < hit)) hit = next[i];
    }
    if (hit < 0) return;
    const lineEnd = bytes.indexOf(10, hit);
    yield bytes.subarray(Math.max(start, bytes.lastIndexOf(10, hit) + 1), lineEnd).toString('utf8');
    from = lineEnd + 1;
  }
}

// The older part of a transcript is read in pieces this size. It is the part
// most likely to come from disk, where one read can take far longer than the
// render's time budget, and the budget is only checked between reads. Both
// records are far smaller: measured on 2026-11-29, a PR event was 233 bytes
// and the largest compaction record 22,754.
const BACK_PIECE = 262144;

// Read one piece of [cursor.at, limit), at most `piece` bytes: hand each
// complete marked line to `each` and move the cursor past the lines consumed.
// False when nothing could be consumed: the range is done, or its last line
// is unfinished.
function readPiece(fd, buffer, cursor, limit, each, piece = READ_MAX) {
  const want = Math.min(piece, buffer.length, limit - cursor.at);
  const length = want > 0 ? fs.readSync(fd, buffer, 0, want, cursor.at) : 0;
  if (!length) return false;
  const bytes = buffer.subarray(0, length);
  const end = bytes.lastIndexOf(10);
  if (end >= 0) {
    // After a line longer than a piece, the bytes up to the first newline are its tail.
    const start = cursor.skipping ? bytes.indexOf(10) + 1 : 0;
    for (const line of markedLines(bytes, start, end)) each(line);
    cursor.at += end + 1;
    cursor.skipping = false;
    return true;
  }
  // Less than a full piece without a line end is the unfinished last line.
  if (length < piece) return false;
  // A line longer than a piece holds neither record: step over it.
  cursor.at += length;
  cursor.skipping = true;
  return true;
}

// Where to start following a file from: the end of its last complete line.
function lastLineStart(fd, size, buffer) {
  const length = Math.min(buffer.length, size);
  const got = length ? fs.readSync(fd, buffer, 0, length, size - length) : 0;
  const end = buffer.subarray(0, got).lastIndexOf(10);
  if (end >= 0) return { at: size - length + end + 1, skipping: false };
  // No line ends in the last 1 MiB: the file is one unfinished line, or it
  // ends inside a line too long to read.
  return length === size ? { at: 0, skipping: false } : { at: size, skipping: true };
}

const whole = (n) => Number.isSafeInteger(n) && n >= 0;

// One reader over the session's transcript serves typed PR events and the
// count of compactions. It keeps two places in the file. `offset` follows the
// end, so a record written now is seen on the next render. `back` reads the
// part that was already there when following began (`from`): a transcript met
// for the first time, or one a cache that did not count had already followed.
// A render reads what is new at the end first, in 1 MiB pieces. The older part
// is read in 256 KiB pieces: one, if the render found anything new and has
// time left; until the time budget is spent, if it found nothing. `complete`
// is false while either place has more, so the count is then a lower bound.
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
      // A transcript this cache has not followed, or one cut short: follow it
      // from its last line and read what came before behind that. The links
      // the cache already holds are kept.
      const { at, skipping } = lastLineStart(fd, st.size, buffer);
      saved = { path: transcript, ino: st.ino, dev: st.dev, offset: at, urls: Array.isArray(saved?.urls) ? saved.urls : [], skipping };
    }
    // `countedTo` is the offset a counting reader last wrote. A reader that
    // does not count leaves it behind when it moves `offset`, and writes a
    // new cache without any of these fields: either way the count starts over.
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
    // Claude Code shows a status line only when its script exits, and cancels
    // a run still going at the next update. A render that found new records
    // belongs to a busy session: with time left it reads one older piece, and
    // out of time none. A render that found nothing new spends its time on
    // the older part, and always reads one piece.
    const busy = read;
    while (back.at < saved.from && !(busy && Date.now() >= until)) {
      // Nothing more to consume before `from`: what is left there is the
      // start of the line following began inside.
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

// How many times this conversation has been compacted, counted from the
// `compact_boundary` records in the session's current transcript. Null when
// there is no session to ask about.
export function sessionCompactions(d) {
  const session = typeof d?.session_id === 'string' && d.session_id.length <= 200 ? d.session_id : '';
  if (!session) return null;
  const { compactions, complete } = transcriptScan(session, d.transcript_path);
  return { count: compactions, complete };
}

const STATE_TTL = 120000;
const statePath = (session) => path.join(cacheDir(), `states-${key(session)}.json`);
const fresh = (cache) => cache && Number.isFinite(cache.at) && Date.now() >= cache.at && Date.now() - cache.at < STATE_TTL;

function release(lock, token) {
  try {
    // Only the owner of this exact marker may remove the directory. A delayed
    // worker cannot remove a successor's lock after stale-lock recovery.
    fs.unlinkSync(path.join(lock, token));
    fs.rmdirSync(lock);
  } catch { /* another process recovered it, or nothing was acquired */ }
}

function acquire(lock) {
  const token = randomUUID();
  const temporary = `${lock}.${token}`;
  try {
    fs.mkdirSync(path.dirname(lock), { recursive: true, mode: 0o700 });
    try {
      if (Date.now() - fs.statSync(lock).mtimeMs > 30000) {
        const names = fs.readdirSync(lock);
        if (names.length === 1 && /^[a-f0-9-]{36}$/.test(names[0])) release(lock, names[0]);
      }
    } catch { /* absent lock */ }
    // Publish a nonempty directory atomically. Concurrent renames cannot
    // replace it; an interrupted launch expires without a process registry.
    fs.mkdirSync(temporary, { mode: 0o700 });
    fs.writeFileSync(path.join(temporary, token), '', { mode: 0o600 });
    fs.renameSync(temporary, lock);
    return token;
  } catch { return null; } finally { release(temporary, token); }
}

function stateOf(pr) {
  if (pr?.state === 'MERGED') return 'merged';
  // Reported apart: the renderer shows each state as a word, and a draft that
  // read "closed" would be a false statement on screen.
  if (pr?.state === 'CLOSED') return 'closed';
  if (pr?.isDraft === true) return 'draft';
  if (pr?.state !== 'OPEN' || pr?.isDraft !== false) return 'unknown';
  const checks = pr.commits?.nodes?.[0]?.commit?.statusCheckRollup?.state;
  if (pr.reviewDecision === 'CHANGES_REQUESTED' || pr.reviewDecision === 'REVIEW_REQUIRED') return 'waiting';
  if (['PENDING', 'FAILURE', 'ERROR', 'EXPECTED'].includes(checks)) return 'waiting';
  if (checks === 'SUCCESS' && (pr.reviewDecision === 'APPROVED' || pr.reviewDecision === null)) return 'ready';
  return 'unknown';
}

function refreshStates(session, urls, inheritedToken) {
  const file = statePath(session), lock = `${file}.lock`;
  const token = inheritedToken || acquire(lock);
  if (!token) return;
  try {
    if (!fs.existsSync(path.join(lock, token)) || fresh(readJson(file))) return;
    const prs = [...new Set(urls)].map(parsePr).filter(Boolean);
    if (!prs.length) return;
    const fields = 'state isDraft reviewDecision commits(last:1){nodes{commit{statusCheckRollup{state}}}}';
    const query = `{${prs.map((p, i) => {
      const [owner, name] = p.repo.split('/');
      return `p${i}:repository(owner:${JSON.stringify(owner)},name:${JSON.stringify(name)}){pr:pullRequest(number:${p.number}){${fields}}}`;
    }).join(' ')}}`;
    let states = {};
    try {
      let raw;
      try {
        raw = execFileSync('gh', ['api', 'graphql', '--hostname', 'github.com', '-f', `query=${query}`], {
          encoding: 'utf8', timeout: 8000, killSignal: 'SIGKILL', maxBuffer: 4 * READ_MAX,
          stdio: ['ignore', 'pipe', 'ignore'], env: { ...process.env, GH_PROMPT_DISABLED: '1' },
        });
      } catch (error) { raw = error.stdout; }
      const result = JSON.parse(raw);
      const errors = result.errors ?? [];
      if (result.data && Array.isArray(errors) && errors.every((error) => /^p[0-9]+$/.test(error?.path?.[0] ?? ''))) {
        const affected = new Set(errors.map((error) => error.path[0]));
        states = Object.fromEntries(prs.map((p, i) => [p.url, affected.has(`p${i}`) ? 'unknown' : stateOf(result.data[`p${i}`]?.pr)]));
      }
    } catch { /* offline, missing gh/auth, malformed response or timeout: unknown */ }
    // Failures also get a TTL, so an offline terminal doesn't retry every redraw.
    if (fs.existsSync(path.join(lock, token))) atomicJson(file, { at: Date.now(), states });
  } catch { /* cache may be read-only */ } finally { release(lock, token); }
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
        const child = spawn(process.execPath, [fileURLToPath(import.meta.url), '--refresh', session, JSON.stringify(prs.map((p) => p.url)), token], {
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
    // Native children survive last-wins transcript replay; the typed events add
    // links not yet collected by the job monitor and cover interactive sessions.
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
    // A maximum-length GitHub repository can exceed an entire HUD row. Keep
    // its unique list position and PR number on that rare abbreviated label.
    if (label.length > 104) label = `${label.slice(0, 75)}…~${i + 1}#${pr.number}`;
    return { ...pr, label };
  });
}

if (process.argv[1] === fileURLToPath(import.meta.url) && process.argv[2] === '--refresh') {
  try {
    const urls = JSON.parse(process.argv[4]);
    const token = process.argv[5];
    if (Array.isArray(urls) && (!token || /^[a-f0-9-]{36}$/.test(token))) refreshStates(process.argv[3], urls, token);
  } catch { /* detached worker must stay silent */ }
}
