'use strict';
/**
 * Deterministic mechanical anchors and historical user-message evidence for
 * PreCompact (`hooks/PreCompact/compact-preserve.js`).
 *
 * Ceremony Test (HARNESS.md, Doctrine -> Evidence regime):
 *   consumer     the compaction summarizer (stdout rides into custom compact
 *                instructions) and the next context window reading the summary.
 *   gate         none. PreCompact must never block compaction, so every error
 *                returns '' (silence, not interference) and nothing writes to
 *                the filesystem.
 *   defect       Repeated summaries can lose file paths, corrections and tool
 *                outcomes. Re-read bounded evidence from the original records;
 *                including it in the prompt does not guarantee its retention.
 *   delete-when  Claude Code natively pins verbatim human directives and
 *                deterministic workspace/transcript anchors across compaction
 *                boundaries.
 *
 * SECURITY & SAFETY INVARIANTS:
 *   - Read-only: zero writes to HOME, cwd, or tmp; git runs with
 *     `--no-optional-locks` so it never contends with active git operations.
 *   - Historical quotes retain their transcript source. Legacy user records
 *     without clear provenance are marked ambiguous, not counted as authority.
 *     Synthetic records and known wrappers are excluded. File paths and check
 *     commands come from structured tool_use arguments; outcomes require a
 *     matching tool_result with a boolean is_error, never its output.
 *   - Secret-safe: drops user messages matching built-in secret patterns or
 *     the host overlay's `drop_operator_messages_matching`, redacts email
 *     addresses to `[address]`, and strips control/ANSI/bidi characters.
 *   - Bounded time & size: raw Buffer pre-filtering scans even 200 MB
 *     transcripts in ~285 ms (with a hard wall-clock budget falling back to
 *     Head+Tail), and total emitted text is strictly capped at 2,400 chars.
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const MAX_ANCHOR_BLOCK_CHARS = 2_400;
const MAX_DIRECTIVES_SECTION_CHARS = 1_350;
const MAX_DIRECTIVE_ITEM_CHARS = 240;
const MAX_DIRECTIVES = 6;
const MAX_ACTIVE_FILES = 10;
const MAX_REFS = 10;
const MAX_CHECKS = 4;
const MAX_DIRTY_FILES = 12;
const MAX_PATH_CHARS = 120;
const MAX_CHECK_CMD_CHARS = 90;

const SCAN_CHUNK_BYTES = 4 * 1024 * 1024;
const FULL_SCAN_MAX_BYTES = 256 * 1024 * 1024;
const HEAD_SLICE_BYTES = 512 * 1024;
const TAIL_SLICE_BYTES = 4 * 1024 * 1024;
const MAX_USER_LINE_BYTES = 200_000;
const MAX_TAIL_LINE_BYTES = 2_000_000;
const SCAN_BUDGET_MS = 1_500;
const GIT_TIMEOUT_MS = 1_500;

const NEEDLE_USER = Buffer.from('"type":"user"');
const NEEDLE_USER_SPACED = Buffer.from('"type": "user"');
const NEEDLE_QUEUE = Buffer.from('"queue-operation"');
const NEEDLE_QUEUED_ATTACHMENT = Buffer.from('"queued_command"');
const NEEDLE_COMPACT_BOUNDARY = Buffer.from('"compact_boundary"');

const NOT_TYPED = [
  '<task-notification', '<system-reminder', 'This session is being continued', '<command-',
  '<local-command', 'Caveat:', '<bash-', '<artifact-content', '<hov-mail', '[Request interrupted',
  'hov restarted this finished session',
];

// A token starts at a word boundary, or straight after an encoded separator (a literal \n,
// \u000a, %0A, a colour code), whose last character hides the boundary.
const BUILTIN_SECRET_PATTERNS = [
  /\b(?:password|passphrase|passwd)\b/i,
  /\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|private[_-]?key)\b/i,
  /\bbearer\s+[A-Za-z0-9._~+/-]{12,}/i,
  /(?:\b|(?<=\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]|\[[0-9;]*m))(?:sk|pk|rk)-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}/,
  /(?:\b|(?<=\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]|\[[0-9;]*m))(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}/,
  /(?:\b|(?<=\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]|\[[0-9;]*m))xox[bpoa]-[A-Za-z0-9-]{10,}/,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /\bsudo\b/i,
  /\bdcg\s+allow-once\b/i,
];

const CONSTRAINT_CUE_RE =
  /\b(never|don't|do not|must|always|only|avoid|keep|make sure|ensure|require|approve|approved|proceed|go ahead|go|stay on|pin|verbatim|without|stop|wait|hold|pause|cancel|withdraw|revoke|instead|correction|actually|not yet|no longer|stand down)\b/i;

const ENV_ASSIGN_LEAD_RE = /^[A-Za-z_][A-Za-z0-9_]*=\S+\s+/;
const WRAPPER_LEAD_RE = /^(?:npx|bunx|uv\s+run|mise\s+exec\s+--)\s+/i;
const CHECK_VERB_RE =
  /^(?:pytest|vitest|jest|tsc|biome|eslint|ruff|mypy|flake8|phpunit|rspec|ctest|bun\s+(?:test|run\s+(?:test|lint|typecheck|check|build|format))|pnpm\s+(?:test|lint|typecheck|check|build|exec\s+(?:vitest|jest|tsc|biome|eslint|playwright))|npm\s+(?:test|run\s+(?:test|lint|typecheck|check|build))|node\s+--test|cargo\s+(?:test|check|clippy|build)|go\s+(?:test|vet|build)|python3?\s+-m\s+(?:pytest|unittest)|make\s+(?:test|check|lint|build)|gh\s+pr\s+checks|(?:~\/|\.\.?\/|\/)[^\s]*\/(?:pr-land\.sh|run\.sh|harness-doctor\.sh))\b/i;

const REF_RE = /(?<![A-Za-z0-9_/#])#[1-9][0-9]{1,5}\b/g;
const EMAIL_RE = /[\w.+-]+@[\w-]+\.[\w.]+/g;
const ANSI_RE = /\x1b\[[0-9;?]*[ -/]*[@-~]/g;
const CONTROL_AND_BIDI_RE = /[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

const EDIT_TOOLS = new Set(['Edit', 'MultiEdit', 'Write', 'NotebookEdit', 'edit_file', 'write_file']);
const READ_TOOLS = new Set(['Read', 'Grep', 'Glob', 'read_file']);

function stripSystemReminders(text) {
  if (typeof text !== 'string' || !text.includes('<system-reminder>')) return text || '';
  let out = text;
  for (;;) {
    const start = out.indexOf('<system-reminder>');
    if (start < 0) return out;
    const end = out.indexOf('</system-reminder>', start);
    if (end < 0) return out.slice(0, start);
    out = out.slice(0, start) + ' ' + out.slice(end + '</system-reminder>'.length);
  }
}

function verificationCommand(raw, secretPatterns) {
  // Only attribute a result to a simple foreground command. Quoting, shell
  // operators, expansion, redirection and multiline scripts are not parsed here.
  if (!/^[ A-Za-z0-9_./:@%+=,~-]+$/.test(raw) || /[\r\n]/.test(raw)) return '';
  const cmd = raw.trim();
  if (cmd.length > MAX_CHECK_CMD_CHARS || cmd.replace(EMAIL_RE, '[address]') !== cmd ||
      containsSecret(cmd, secretPatterns)) return '';
  let verb = cmd;
  while (ENV_ASSIGN_LEAD_RE.test(verb)) verb = verb.replace(ENV_ASSIGN_LEAD_RE, '');
  verb = verb.replace(WRAPPER_LEAD_RE, '');
  const match = CHECK_VERB_RE.exec(verb);
  if (!match || (verb.length > match[0].length && verb[match[0].length] !== ' ')) return '';
  // These are invocations, not executions of the check itself.
  if (/(?:^| )(-h|-v|--help|--version|--listTests|--list)(?= |$)/.test(verb)) return '';
  return cmd;
}

function homeOf(env) {
  return env.HOME || os.homedir();
}

function overlayDir(env) {
  return env.HOV_STACK_OVERLAY || path.join(env.XDG_CONFIG_HOME || path.join(homeOf(env), '.config'), 'hov-stack');
}

function sanitizeInline(text, maxLen = 0) {
  if (typeof text !== 'string') return '';
  let clean = stripSystemReminders(text)
    .replace(ANSI_RE, '')
    .replace(CONTROL_AND_BIDI_RE, ' ')
    .replace(EMAIL_RE, '[address]')
    .replace(/\s+/g, ' ')
    .trim();
  if (maxLen > 0 && clean.length > maxLen) {
    clean = clean.slice(0, Math.max(1, maxLen - 1)).trimEnd() + '…';
  }
  return clean;
}

function loadExtraSecretPatterns(env) {
  try {
    const raw = JSON.parse(fs.readFileSync(path.join(overlayDir(env), 'outside-read.json'), 'utf8'));
    if (!raw || typeof raw !== 'object' || !Array.isArray(raw.drop_operator_messages_matching)) return [];
    const out = [];
    for (const src of raw.drop_operator_messages_matching) {
      if (typeof src !== 'string' || !src) continue;
      try {
        out.push(new RegExp(src, 'i'));
      } catch {
        // Ignore uncompilable regex.
      }
    }
    return out;
  } catch {
    return [];
  }
}

function containsSecret(text, extraPatterns) {
  if (BUILTIN_SECRET_PATTERNS.some((re) => re.test(text))) return true;
  if (extraPatterns.some((re) => re.test(text))) return true;
  return false;
}

function isSynthetic(record) {
  return !record || typeof record !== 'object' || record.isSidechain || record.isMeta ||
    record.isCompactSummary || record.isReplay || record.isSynthetic || record.isInjected;
}

function userEvidence(record) {
  if (isSynthetic(record) || (record.origin != null && record.origin.kind !== 'human')) return null;
  const mode = record.promptSource;
  if (mode != null && mode !== 'typed' && mode !== 'queued') return null;
  if (record.type === 'attachment') {
    const att = record.attachment;
    if (att?.type !== 'queued_command' || att.commandMode !== 'prompt' ||
        isSynthetic(att) || (att.origin != null && att.origin.kind !== 'human') ||
        typeof att.prompt !== 'string') return null;
    if (att.prompt.replace(ANSI_RE, '').replace(CONTROL_AND_BIDI_RE, ' ').trimStart().startsWith('<')) return null;
    return { source: 'queued attachment', raw: att.prompt };
  }
  if (record.type === 'queue-operation') {
    // Legacy enqueue records carry no author; agent and operator text can look identical.
    if (record.operation !== 'enqueue' || record.origin?.kind !== 'human') return null;
    return { source: 'queued enqueue', raw: record.content };
  }
  if (record.type !== 'user' || record.toolUseResult !== undefined || record.sourceToolAssistantUUID !== undefined) return null;
  if (record.message?.role !== 'user') return null;
  let raw = record.message.content;
  if (Array.isArray(raw)) {
    if (raw.some((b) => !b || b.type !== 'text' || typeof b.text !== 'string' || isSynthetic(b))) return null;
    raw = raw.map((b) => b.text).join('\n');
  }
  return { source: record.origin?.kind === 'human' && mode ? mode : 'ambiguous user record', raw };
}

function normalizePath(rawPath, cwd) {
  if (typeof rawPath !== 'string') return { path: '', inCwd: false };
  const cleaned = sanitizeInline(rawPath);
  if (!cleaned || cleaned.length > 512) return { path: '', inCwd: false };
  if (!cleaned.includes('/') && !cleaned.includes('\\')) return { path: '', inCwd: false };
  if (/\/\.claude\/jobs\/[^/]+\/tmp\//.test(cleaned)) return { path: '', inCwd: false };
  if (/\/\.claude\/plugins\/cache\//.test(cleaned)) return { path: '', inCwd: false };
  let rel = cleaned;
  let inCwd = false;
  if (cwd && (cleaned === cwd || cleaned.startsWith(cwd + path.sep))) {
    rel = cleaned.slice(cwd.length + 1);
    inCwd = true;
  } else if (cleaned.startsWith('/tmp/') || cleaned.startsWith('/var/tmp/')) {
    return { path: '', inCwd: false };
  }
  if (!rel || rel.length > MAX_PATH_CHARS) return { path: '', inCwd: false };
  return { path: rel, inCwd };
}

function collectRefs(text, scoreMap, weight) {
  if (typeof text !== 'string' || !text.includes('#')) return;
  const matches = text.match(REF_RE);
  if (!matches) return;
  for (const ref of matches) {
    scoreMap.set(ref, (scoreMap.get(ref) || 0) + weight);
  }
}

function extractGitAnchor(cwd) {
  if (typeof cwd !== 'string' || !path.isAbsolute(cwd)) return null;
  let stat;
  try {
    stat = fs.statSync(cwd);
  } catch {
    return null;
  }
  if (!stat.isDirectory()) return null;

  try {
    const statusOut = execFileSync(
      'git',
      ['--no-optional-locks', 'status', '--porcelain=v1', '-b', '--untracked-files=normal'],
      { cwd, encoding: 'utf8', timeout: GIT_TIMEOUT_MS, maxBuffer: 256 * 1024, stdio: ['ignore', 'pipe', 'ignore'] }
    );
    const lines = statusOut.split('\n').filter((l) => l.length > 0);
    let branch = '';
    if (lines[0] && lines[0].startsWith('## ')) {
      const header = lines[0].slice(3).trim();
      branch = header.split('...')[0].replace(/^No commits yet on /, '').trim();
    }
    let head = '';
    try {
      head = execFileSync(
        'git',
        ['--no-optional-locks', 'rev-parse', '--short', 'HEAD'],
        { cwd, encoding: 'utf8', timeout: 1_000, stdio: ['ignore', 'pipe', 'ignore'] }
      ).trim();
    } catch {
      // Unborn repo has no HEAD yet.
    }
    const dirtyAll = [];
    for (let i = 1; i < lines.length; i += 1) {
      const code = lines[i].slice(0, 2).trim() || '?';
      const file = sanitizeInline(lines[i].slice(3).trim(), MAX_PATH_CHARS);
      if (file) dirtyAll.push(`${code} ${file}`);
    }
    return {
      cwd: sanitizeInline(cwd, MAX_PATH_CHARS),
      branch: sanitizeInline(branch, 80),
      head: sanitizeInline(head, 20),
      dirty: dirtyAll.slice(0, MAX_DIRTY_FILES),
      dirtyOverflow: Math.max(0, dirtyAll.length - MAX_DIRTY_FILES),
    };
  } catch {
    return null;
  }
}

function scanUserLine(lineBuf, ops) {
  if (lineBuf.length < 20 || lineBuf.length > MAX_USER_LINE_BYTES) return false;
  if (!lineBuf.includes(NEEDLE_USER) && !lineBuf.includes(NEEDLE_USER_SPACED) &&
      !lineBuf.includes(NEEDLE_QUEUE) && !lineBuf.includes(NEEDLE_QUEUED_ATTACHMENT) &&
      !lineBuf.includes(NEEDLE_COMPACT_BOUNDARY)) return false;
  let r;
  try {
    r = JSON.parse(lineBuf.toString('utf8'));
  } catch {
    return false;
  }
  if (isCompactBoundary(r)) return true;
  const evidence = userEvidence(r);
  if (typeof evidence?.raw !== 'string') return false;
  ops.push(evidence);
  return false;
}

function isCompactBoundary(r) {
  return !isSynthetic(r) && r.type === 'system' && r.subtype === 'compact_boundary';
}

function selectUserEvidence(ops, secretPatterns, refScores) {
  const kept = [];
  for (const { source, raw } of ops) {
    const stripped = stripSystemReminders(raw);
    const text = sanitizeInline(stripped);
    const untrusted = !text || text.startsWith('<') || NOT_TYPED.some((p) =>
      p.startsWith('<') ? text.includes(p) : text.startsWith(p)) ||
      /^\s*(?:>|```|~~~)/m.test(stripped) || text.includes('[Workflow harness —');
    // Even a typed record can wrap someone else's words. Don't manufacture
    // a fresh quote by stitching together the text surrounding a paste.
    if (untrusted || /<\/?pasted_content\b/i.test(text) || containsSecret(text, secretPatterns) || containsSecret(stripped, secretPatterns)) continue;
    const last = kept[kept.length - 1];
    // Collapse adjacent carry-through copies, not A → B → A reversals.
    if (last?.raw === raw && last.source !== source &&
        last.source !== 'ambiguous user record' && source.startsWith('queued')) continue;
    if (source !== 'ambiguous user record') collectRefs(text, refScores, 3);
    kept.push({ source, raw, text, exact: raw === text });
  }
  return kept;
}

const CORRECTION_CUE_RE = /\b(stop|wait|hold|pause|cancel|withdraw|revoke|instead|correction|actually|not yet|no longer|stand down)\b/i;

function selectPinnedDirectives(userMessages) {
  if (!userMessages.length) return [];
  const picked = new Set([0]);
  const verified = (m) => m.source !== 'ambiguous user record';
  const addRecent = (predicate, limit = MAX_DIRECTIVES) => {
    for (let i = userMessages.length - 1; i > 0 && picked.size < limit; i -= 1) {
      if (predicate(userMessages[i])) picked.add(i);
    }
  };
  addRecent((m) => verified(m) && CORRECTION_CUE_RE.test(m.text), 2);
  addRecent((m) => verified(m) && CONSTRAINT_CUE_RE.test(m.text));
  addRecent(verified);
  addRecent((m) => CONSTRAINT_CUE_RE.test(m.text));
  addRecent(() => true);
  return Array.from(picked).sort((a, b) => a - b).map((idx) => {
    const { source, text, exact } = userMessages[idx];
    return { index: idx + 1, total: userMessages.length, source, text, exact };
  });
}

// ScriptC 0.5.2 has no String.localeCompare; a tie would drop the entire block.
function compareScores(a, b) {
  const diff = b[1] - a[1];
  if (diff) return diff;
  if (a[0] === b[0]) return 0;
  return a[0] < b[0] ? -1 : 1;
}

function extractTailWindowAnchors(fd, fileSize, cwd, refScores, secretPatterns) {
  const tailStart = Math.max(0, fileSize - TAIL_SLICE_BYTES);
  const tailLen = fileSize - tailStart;
  if (tailLen <= 0) return { activeFiles: [], checks: [] };

  const buf = Buffer.allocUnsafe(tailLen);
  const n = fs.readSync(fd, buf, 0, tailLen, tailStart);
  const slice = buf.subarray(0, n);
  const rawLines = slice.toString('utf8').split('\n');
  // Drop partial leading line when reading mid-file
  const lines = tailStart > 0 ? rawLines.slice(1) : rawLines;

  // Focus on the active pre-compaction window (records after the last compact_boundary in tail),
  // falling back to earlier tail records with lower weight when the current window is tiny (back-to-back compacts).
  let boundaryIdx = -1;
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    if (lines[i].length > MAX_TAIL_LINE_BYTES || !lines[i].includes('"compact_boundary"')) continue;
    try {
      if (!isCompactBoundary(JSON.parse(lines[i]))) continue;
      boundaryIdx = i;
      break;
    } catch {
      // A malformed or truncated line cannot delimit a window.
    }
  }
  const windowStart = boundaryIdx >= 0 ? boundaryIdx + 1 : 0;

  const scanRange = (fromIdx, toIdx, windowFactor) => {
    const fileScores = new Map();
    const pendingBash = new Map();
    const seenCalls = new Set();
    const duplicateCalls = new Set();
    const completedChecks = [];
    let seq = 0;

    for (let i = fromIdx; i < toIdx; i += 1) {
      const ln = lines[i];
      if (ln.length < 20 || ln.length > MAX_TAIL_LINE_BYTES) continue;
      if (!ln.includes('"assistant"') && !ln.includes('"tool_result"')) continue;
      let r;
      try {
        r = JSON.parse(ln);
      } catch {
        continue;
      }
      if (isSynthetic(r) || r.message?.role !== r.type) continue;
      const blocks = r.message.content;
      if (!Array.isArray(blocks)) continue;
      seq += 1;
      const recencyBoost = (1 + (i - fromIdx) / Math.max(1, toIdx - fromIdx)) * windowFactor;

      if (r.type === 'assistant') {
        for (const b of blocks) {
          if (isSynthetic(b) || b.type !== 'tool_use') continue;
          if (typeof b.id === 'string' && b.id) {
            if (seenCalls.has(b.id)) duplicateCalls.add(b.id);
            seenCalls.add(b.id);
          }
          const name = typeof b.name === 'string' ? b.name : '';
          const inp = b.input && typeof b.input === 'object' ? b.input : {};

          if (EDIT_TOOLS.has(name) || READ_TOOLS.has(name)) {
            const baseWeight = (EDIT_TOOLS.has(name) ? 4 : 1.5) * recencyBoost;
            for (const key of ['file_path', 'notebook_path', 'path', 'Path']) {
              const norm = normalizePath(inp[key], cwd);
              if (norm.path) {
                const weight = norm.inCwd ? baseWeight * 1.5 : baseWeight;
                fileScores.set(norm.path, (fileScores.get(norm.path) || 0) + weight);
              }
            }
          } else if (name === 'Bash' || name === 'run_command') {
            const cmdRaw = typeof inp.command === 'string' ? inp.command : typeof inp.CommandLine === 'string' ? inp.CommandLine : '';
            if (!cmdRaw || containsSecret(cmdRaw, secretPatterns)) continue;
            collectRefs(cmdRaw, refScores, 2 * windowFactor);
            if (!b.id || typeof b.id !== 'string' ||
                (inp.run_in_background !== undefined && inp.run_in_background !== false)) continue;
            const cmd = verificationCommand(cmdRaw, secretPatterns);
            if (cmd) pendingBash.set(b.id, { cmd, order: seq, uuid: r.uuid, sessionId: r.sessionId });
          }
        }
      } else if (r.type === 'user' && r.promptSource == null && r.origin?.kind !== 'human') {
        for (const b of blocks) {
          if (isSynthetic(b) || b.type !== 'tool_result') continue;
          const id = b.tool_use_id;
          const info = pendingBash.get(id);
          if (!info || (r.sourceToolAssistantUUID !== undefined && r.sourceToolAssistantUUID !== info.uuid) ||
              (r.sessionId !== undefined && r.sessionId !== info.sessionId)) continue;
          if (info.reported) duplicateCalls.add(id);
          info.reported = true;
          if (typeof b.is_error !== 'boolean' || r.toolUseResult?.backgroundTaskId || r.toolUseResult?.interrupted) continue;
          completedChecks.push({ id, cmd: info.cmd, status: b.is_error ? 'tool-error' : 'tool-ok', order: info.order });
        }
      }
    }
    return { fileScores, completedChecks: completedChecks.filter((c) => !duplicateCalls.has(c.id)) };
  };

  const primary = scanRange(windowStart, lines.length, 1);
  if (boundaryIdx > 0 && primary.fileScores.size < 3) {
    const prior = scanRange(0, boundaryIdx, 0.4);
    for (const [p, score] of prior.fileScores.entries()) {
      primary.fileScores.set(p, (primary.fileScores.get(p) || 0) + score);
    }
    if (primary.completedChecks.length === 0 && prior.completedChecks.length > 0) {
      primary.completedChecks.push(...prior.completedChecks);
    }
  }

  // Dedupe checks keeping newest outcome per command
  const checkByCmd = new Map();
  for (const c of primary.completedChecks) {
    checkByCmd.set(c.cmd, c);
  }
  const checks = Array.from(checkByCmd.values())
    .sort((a, b) => a.order - b.order)
    .slice(-MAX_CHECKS);

  const activeFiles = Array.from(primary.fileScores.entries())
    .sort(compareScores)
    .slice(0, MAX_ACTIVE_FILES)
    .map(([p]) => p);

  return { activeFiles, checks };
}

function extractTranscriptAnchors(transcriptPath, cwd, env = process.env, opts = null) {
  if (typeof transcriptPath !== 'string' || !path.isAbsolute(transcriptPath) || !transcriptPath.endsWith('.jsonl')) {
    return null;
  }
  let fileSize = 0;
  try {
    // ScriptC 0.5.2 throws SC1101 if a Stats object escapes into an untyped local.
    const stat = fs.statSync(transcriptPath);
    if (!stat.isFile()) return null;
    fileSize = stat.size;
  } catch {
    return null;
  }
  if (opts && typeof opts === 'object' && Number.isFinite(opts.maxBytes) && opts.maxBytes >= 0) {
    fileSize = Math.min(fileSize, Math.floor(opts.maxBytes));
  }
  if (fileSize === 0) return null;

  const secretPatterns = loadExtraSecretPatterns(env);
  const ops = [];
  const refScores = new Map();
  let boundaries = 0;
  let partialScan = false;
  const startedMs = Date.now();

  const fd = fs.openSync(transcriptPath, 'r');
  try {
    if (fileSize <= FULL_SCAN_MAX_BYTES) {
      const buf = Buffer.allocUnsafe(Math.min(SCAN_CHUNK_BYTES, fileSize));
      let leftover = Buffer.alloc(0);
      let pos = 0;
      while (pos < fileSize) {
        if (Date.now() - startedMs > SCAN_BUDGET_MS) {
          partialScan = true;
          break;
        }
        const n = fs.readSync(fd, buf, 0, Math.min(buf.length, fileSize - pos), pos);
        if (n <= 0) break;
        pos += n;
        const chunk = leftover.length ? Buffer.concat([leftover, buf.subarray(0, n)]) : buf.subarray(0, n);
        let start = 0;
        for (;;) {
          const nl = chunk.indexOf(10, start);
          if (nl < 0) {
            leftover = Buffer.from(chunk.subarray(start));
            break;
          }
          const lineBuf = chunk.subarray(start, nl);
          start = nl + 1;
          if (scanUserLine(lineBuf, ops)) boundaries += 1;
        }
      }
      if (!partialScan && scanUserLine(leftover, ops)) boundaries += 1;
    } else {
      partialScan = true;
    }

    // Restart with disjoint head and tail slices when the full scan is partial.
    // Overlapping scans would reintroduce old turns at the end of the history.
    if (partialScan) {
      ops.length = 0;
      boundaries = 0;
      const readSliceUsers = (offset, length) => {
        if (length <= 0) return;
        const sbuf = Buffer.allocUnsafe(length);
        const n = fs.readSync(fd, sbuf, 0, length, offset);
        const bytes = sbuf.subarray(0, n);
        let start = 0;
        if (offset > 0) {
          const before = Buffer.alloc(1);
          if (fs.readSync(fd, before, 0, 1, offset - 1) !== 1) return;
          if (before[0] !== 10) {
            const firstNl = bytes.indexOf(10);
            if (firstNl < 0) return;
            start = firstNl + 1;
          }
        }
        while (start < n) {
          const nl = bytes.indexOf(10, start);
          if (nl < 0 && offset + n !== fileSize) break;
          if (scanUserLine(bytes.subarray(start, nl < 0 ? n : nl), ops)) boundaries += 1;
          if (nl < 0) break;
          start = nl + 1;
        }
      };
      const tailOffset = Math.max(0, fileSize - TAIL_SLICE_BYTES);
      readSliceUsers(0, Math.min(tailOffset, HEAD_SLICE_BYTES));
      readSliceUsers(tailOffset, fileSize - tailOffset);
    }

    const tail = extractTailWindowAnchors(fd, fileSize, cwd, refScores, secretPatterns);
    const userMessages = selectUserEvidence(ops, secretPatterns, refScores);
    const directives = selectPinnedDirectives(userMessages);
    const refs = Array.from(refScores.entries())
      .sort(compareScores)
      .slice(0, MAX_REFS)
      .map(([ref]) => ref);

    return {
      transcriptPath: sanitizeInline(transcriptPath, 240),
      fileSize,
      compactionNumber: boundaries + 1,
      totalUserMessages: userMessages.length,
      partialScan,
      refs,
      activeFiles: tail.activeFiles,
      checks: tail.checks,
      directives,
    };
  } finally {
    fs.closeSync(fd);
  }
}

function formatDirective(d, budget) {
  const prefix = `  [${d.index}/${d.total}] ${d.source} `;
  const quoted = JSON.stringify(d.text);
  const label = d.exact ? 'quote' : 'sanitized';
  if (quoted.length <= MAX_DIRECTIVE_ITEM_CHARS && prefix.length + label.length + 1 + quoted.length <= budget) {
    return `${prefix}${label} ${quoted}`;
  }
  const marker = ' [omitted] ';
  const limit = Math.min(MAX_DIRECTIVE_ITEM_CHARS, budget - prefix.length - 'excerpt '.length);
  // Use Unicode code points and budget the serialized quote, including escapes.
  const points = Array.from(d.text);
  for (let keep = Math.min(points.length - 1, limit - marker.length - 2); keep > 1; keep -= 1) {
    const head = Math.floor(keep / 3);
    const excerpt = points.slice(0, head).join('').trimEnd() + marker + points.slice(-(keep - head)).join('').trimStart();
    const encoded = JSON.stringify(excerpt);
    if (encoded.length <= limit) return `${prefix}excerpt ${encoded}`;
  }
  return `${prefix}excerpt "[omitted]"`;
}

function formatAnchorBlock(git, transcript) {
  if (!git && !transcript) return '';

  let out = 'Pinned session anchors (extracted mechanically — preserve the source and limits of this evidence):';
  const append = (line) => {
    if (out.length + line.length + 1 > MAX_ANCHOR_BLOCK_CHARS) return false;
    out += '\n' + line;
    return true;
  };
  const appendList = (items, prefix, separator, suffix = () => '') => {
    for (let n = items.length; n > 0; n -= 1) {
      if (append(prefix + items.slice(0, n).join(separator) + suffix(n))) return;
    }
  };

  let repo = '';
  if (git) {
    const parts = [];
    if (git.branch) parts.push(`branch=${git.branch}`);
    if (git.head) parts.push(`head=${git.head}`);
    if (git.cwd) parts.push(`cwd=${git.cwd}`);
    repo = parts.join(' ');
  }

  if (transcript) {
    const compaction = transcript.partialScan ? 'partial scan' : `compaction=#${transcript.compactionNumber}`;
    append(`- transcript: ${transcript.transcriptPath} (byte=${transcript.fileSize}, ${compaction}; grep here if exact pre-compaction history is needed)`);
    if (transcript.directives.length) {
      // Allocate the whole selection before mechanical lists can fill the block.
      append('- historical user-message evidence in transcript order (not current authority): later corrections supersede earlier approvals; never infer consent from excerpts.');
      let remaining = MAX_DIRECTIVES_SECTION_CHARS;
      for (const [i, directive] of transcript.directives.entries()) {
        const budget = Math.floor(remaining / (transcript.directives.length - i)) - 1;
        const entry = formatDirective(directive, budget);
        append(entry);
        remaining -= entry.length + 1;
      }
    }
    if (transcript.checks.length) {
      append(`- recent_checks (tool status only, not proof tests passed): ${transcript.checks.map((c) => `[${c.status}] ${c.cmd}`).join('; ')}`);
    }
    appendList(transcript.refs, '- refs: ', ', ');
  }
  if (git) {
    const prefix = `- repo: ${repo}`;
    const start = out.length;
    appendList(git.dirty, `${prefix} dirty=[`, ', ', (n) => {
      const overflow = (git.dirtyOverflow || 0) + git.dirty.length - n;
      return overflow > 0 ? `, +${overflow} more]` : ']';
    });
    if (out.length === start && repo) append(prefix);
  }
  if (transcript) appendList(transcript.activeFiles, '- active_files: ', ', ');
  return out.includes('\n') ? out : '';
}

/**
 * Build the mechanical anchor and historical evidence block for a PreCompact
 * hook invocation. Returns '' on subagent compactions, missing inputs, opt-out,
 * or any error so compaction is never delayed or blocked.
 */
function buildAnchorBlock(input, env = process.env) {
  try {
    if (env.CLAUDE_COMPACT_ANCHORS === '0') return '';
    if (!input || typeof input !== 'object') return '';
    // Subagent compactions carry the lead's transcript_path with agent_id set:
    // never inject the lead session's directives into a subagent's summary.
    if (input.agent_id) return '';
    const transcriptPath = typeof input.transcript_path === 'string' ? input.transcript_path : '';
    if (transcriptPath && transcriptPath.split(path.sep).includes('subagents')) return '';

    const cwd = typeof input.cwd === 'string' ? input.cwd : '';
    const git = extractGitAnchor(cwd);
    const transcript = extractTranscriptAnchors(transcriptPath, cwd, env);
    return formatAnchorBlock(git, transcript);
  } catch {
    return '';
  }
}

module.exports = {
  MAX_ANCHOR_BLOCK_CHARS,
  buildAnchorBlock,
  extractGitAnchor,
  extractTranscriptAnchors,
  formatAnchorBlock,
  sanitizeInline,
};
