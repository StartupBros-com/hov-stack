'use strict';
/**
 * Deterministic mechanical anchor & verbatim user-directive extractor for
 * PreCompact (`hooks/PreCompact/compact-preserve.js`).
 *
 * Ceremony Test (HARNESS.md, Doctrine -> Evidence regime):
 *   consumer     the compaction summarizer (stdout rides into custom compact
 *                instructions) and the next context window reading the summary.
 *   gate         none. PreCompact must never block compaction, so every error
 *                returns '' (silence, not interference) and nothing writes to
 *                the filesystem.
 *   defect       OBSERVED 2026-12-11: both 2026 compaction benchmarks
 *                (Compact-Bench, Governance Decay, Lost in Context Compaction)
 *                and live replay on this host's real pre-compaction windows
 *                showed pure LLM summarization losing ~60-90% of active file
 *                paths and PR/issue refs and ~35-50% of user directives, with
 *                loss compounding across repeated compactions. Deterministic
 *                extraction from the ground-truth transcript + live git state
 *                raised path/ref/directive retention to ~100% at zero LLM cost.
 *   delete-when  Claude Code natively pins verbatim human directives and
 *                deterministic workspace/transcript anchors across compaction
 *                boundaries.
 *
 * SECURITY & SAFETY INVARIANTS:
 *   - Read-only: zero writes to HOME, cwd, or tmp; git runs with
 *     `--no-optional-locks` so it never contends with active git operations.
 *   - Prompt-injection resistant: never extracts directives from tool outputs
 *     or assistant messages. Verbatim directives come strictly from human-typed
 *     user records (non-meta, non-sidechain, no tool_result, non-wrapper).
 *     File paths and verification commands come from structured tool_use
 *     arguments and tool_result.is_error booleans, never untrusted stdout.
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
const NEEDLE_TOOL_RESULT = Buffer.from('"tool_result"');
const NEEDLE_COMPACT_BOUNDARY = Buffer.from('"compact_boundary"');

const NOT_TYPED = [
  '<task-notification', '<system-reminder', 'This session is being continued', '<command-',
  '<local-command', 'Caveat:', '<bash-', '<artifact-content', '<hov-mail', '[Request interrupted',
  'hov restarted this finished session',
];

const BUILTIN_SECRET_PATTERNS = [
  /\b(?:password|passphrase|passwd)\b/i,
  /\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|private[_-]?key)\b/i,
  /\bbearer\s+[A-Za-z0-9._~+/-]{12,}/i,
  /\b(?:sk|pk|rk)-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}/,
  /\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}/,
  /\bxox[bpoa]-[A-Za-z0-9-]{10,}/,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /\bsudo\b/i,
  /\bdcg\s+allow-once\b/i,
];

const CONSTRAINT_CUE_RE =
  /\b(never|don't|do not|must|always|only|avoid|keep|make sure|do NOT|ensure|require|approve|approved|proceed|go ahead|do not touch|don't touch|stay on|pin|verbatim|without)\b/i;

// Linear, non-backtracking check-command matcher (no nested quantifiers).
// Rejects read/copy verbs that merely mention "pytest.ini" or "test" in a path.
const NON_CHECK_LEAD_RE =
  /^\s*(?:sed|cat|head|tail|rg|grep|ag|awk|ls|find|stat|wc|file|scp|rsync|cp|mv|rm|mkdir|chmod|chown|touch|echo|printf|jq|git\s+(?:status|diff|log|show|branch|fetch|checkout|switch|add|commit|push|pull))\b/;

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

function isVerificationCommand(firstLine) {
  if (typeof firstLine !== 'string' || !firstLine.trim()) return false;
  if (NON_CHECK_LEAD_RE.test(firstLine)) return false;
  const segments = firstLine.split(/&&|\|\||;/);
  for (const rawSeg of segments) {
    let seg = rawSeg.trim();
    if (!seg || seg.startsWith('cd ')) continue;
    let guard = 0;
    while (ENV_ASSIGN_LEAD_RE.test(seg) && guard < 8) {
      seg = seg.replace(ENV_ASSIGN_LEAD_RE, '');
      guard += 1;
    }
    seg = seg.replace(WRAPPER_LEAD_RE, '');
    if (CHECK_VERB_RE.test(seg)) return true;
  }
  return false;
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

function typedHumanText(record) {
  if (!record || typeof record !== 'object' || record.isSidechain) return '';
  if (record.type === 'queue-operation' && record.operation === 'enqueue') {
    return typeof record.content === 'string' ? record.content : '';
  }
  if (record.type !== 'user' || record.isMeta || record.isCompactSummary) return '';
  const origin = record.origin;
  if (origin && typeof origin === 'object' && origin.kind !== 'human') return '';
  const content = (record.message || {}).content;
  if (Array.isArray(content)) {
    if (content.some((b) => b && typeof b === 'object' && b.type === 'tool_result')) return '';
    return content
      .filter((b) => b && typeof b === 'object' && b.type === 'text' && typeof b.text === 'string')
      .map((b) => b.text)
      .join(' ');
  }
  return typeof content === 'string' ? content : '';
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

function parseUserLineBuffer(lineBuf, ops, secretPatterns, refScores) {
  if (lineBuf.length < 20 || lineBuf.length > MAX_USER_LINE_BYTES) return;
  if (
    !lineBuf.includes(NEEDLE_USER) &&
    !lineBuf.includes(NEEDLE_USER_SPACED) &&
    !lineBuf.includes(NEEDLE_QUEUE)
  ) {
    return;
  }
  if (lineBuf.includes(NEEDLE_TOOL_RESULT)) return;
  let r;
  try {
    r = JSON.parse(lineBuf.toString('utf8'));
  } catch {
    return;
  }
  const raw = stripSystemReminders(typedHumanText(r)).trim();
  if (!raw || NOT_TYPED.some((p) => raw.startsWith(p))) return;
  if (containsSecret(raw, secretPatterns)) return;
  const ts = typeof r.timestamp === 'string' ? r.timestamp : '';
  const cleaned = sanitizeInline(raw);
  if (!cleaned) return;
  collectRefs(cleaned, refScores, 3);
  ops.push([ts, cleaned]);
}

function dedupeUserOps(ops) {
  if (ops.length <= 1) return ops.map((o) => o[1]);
  ops.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const kept = [];
  const last = new Map();
  const minutes = (ts) => Number(ts.slice(11, 13)) * 60 + Number(ts.slice(14, 16));
  for (const [ts, text] of ops) {
    const prev = last.get(text);
    last.set(text, ts);
    if (
      prev &&
      ts.length >= 16 &&
      prev.slice(0, 10) === ts.slice(0, 10) &&
      Math.abs(minutes(ts) - minutes(prev)) <= 10
    ) {
      continue;
    }
    if (kept.length === 0 || kept[kept.length - 1] !== text) {
      kept.push(text);
    }
  }
  return kept;
}

function selectPinnedDirectives(userMessages) {
  if (!userMessages.length) return [];
  // Always pin #1 (founding goal), then prioritize constraint-bearing and newest directives.
  const pickedIndices = new Set([0]);
  // Add up to 3 newest human messages first (immediate intent/approvals)
  for (let i = userMessages.length - 1; i >= 1 && pickedIndices.size < 4; i -= 1) {
    pickedIndices.add(i);
  }
  // Fill remaining slots with newest earlier constraint-bearing messages
  for (let i = userMessages.length - 1; i >= 1 && pickedIndices.size < MAX_DIRECTIVES; i -= 1) {
    if (pickedIndices.has(i)) continue;
    if (CONSTRAINT_CUE_RE.test(userMessages[i])) {
      pickedIndices.add(i);
    }
  }
  // If still room, include second founding message (often clarifying constraints) or newest remaining
  for (let i = userMessages.length - 1; i >= 1 && pickedIndices.size < MAX_DIRECTIVES; i -= 1) {
    pickedIndices.add(i);
  }
  const ordered = Array.from(pickedIndices).sort((a, b) => a - b);
  return ordered.map((idx) => ({
    index: idx + 1,
    total: userMessages.length,
    text: sanitizeInline(userMessages[idx], MAX_DIRECTIVE_ITEM_CHARS),
  }));
}

function extractTailWindowAnchors(fd, fileSize, cwd, refScores) {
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
    if (lines[i].includes('"compact_boundary"')) {
      boundaryIdx = i;
      break;
    }
  }
  const windowStart = boundaryIdx >= 0 ? boundaryIdx + 1 : 0;

  const scanRange = (fromIdx, toIdx, windowFactor) => {
    const fileScores = new Map();
    const pendingBash = new Map(); // tool_use_id -> { cmd, order }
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
      if (!r || typeof r !== 'object' || r.isSidechain) continue;
      const blocks = (r.message || {}).content;
      if (!Array.isArray(blocks)) continue;
      seq += 1;
      const recencyBoost = (1 + (i - fromIdx) / Math.max(1, toIdx - fromIdx)) * windowFactor;

      if (r.type === 'assistant') {
        for (const b of blocks) {
          if (!b || typeof b !== 'object') continue;
          if (b.type === 'text' && typeof b.text === 'string') {
            collectRefs(b.text, refScores, windowFactor);
            continue;
          }
          if (b.type !== 'tool_use') continue;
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
            if (cmdRaw) {
              collectRefs(cmdRaw, refScores, 2 * windowFactor);
              const firstLine = cmdRaw.split('\n')[0];
              if (isVerificationCommand(firstLine) && typeof b.id === 'string') {
                const cmdClean = sanitizeInline(firstLine, MAX_CHECK_CMD_CHARS);
                if (cmdClean && !BUILTIN_SECRET_PATTERNS.some((re) => re.test(cmdClean))) {
                  pendingBash.set(b.id, { cmd: cmdClean, order: seq });
                }
              }
            }
          }
        }
      } else if (r.type === 'user') {
        for (const b of blocks) {
          if (!b || typeof b !== 'object' || b.type !== 'tool_result') continue;
          const id = typeof b.tool_use_id === 'string' ? b.tool_use_id : '';
          if (!id || !pendingBash.has(id)) continue;
          const info = pendingBash.get(id);
          pendingBash.delete(id);
          completedChecks.push({
            cmd: info.cmd,
            status: b.is_error === true ? 'FAIL' : 'pass',
            order: info.order,
          });
        }
      }
    }
    return { fileScores, completedChecks };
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
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, MAX_ACTIVE_FILES)
    .map(([p]) => p);

  return { activeFiles, checks };
}

function extractTranscriptAnchors(transcriptPath, cwd, env = process.env) {
  if (typeof transcriptPath !== 'string' || !path.isAbsolute(transcriptPath) || !transcriptPath.endsWith('.jsonl')) {
    return null;
  }
  let stat;
  try {
    stat = fs.statSync(transcriptPath);
  } catch {
    return null;
  }
  if (!stat.isFile() || stat.size === 0) return null;

  const secretPatterns = loadExtraSecretPatterns(env);
  const ops = [];
  const refScores = new Map();
  let boundaries = 0;
  let partialScan = false;
  const startedMs = Date.now();

  const fd = fs.openSync(transcriptPath, 'r');
  try {
    if (stat.size <= FULL_SCAN_MAX_BYTES) {
      const buf = Buffer.allocUnsafe(Math.min(SCAN_CHUNK_BYTES, stat.size));
      let leftover = Buffer.alloc(0);
      let pos = 0;
      while (pos < stat.size) {
        if (Date.now() - startedMs > SCAN_BUDGET_MS) {
          partialScan = true;
          break;
        }
        const n = fs.readSync(fd, buf, 0, Math.min(buf.length, stat.size - pos), pos);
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
          if (lineBuf.length < 20) continue;
          if (lineBuf.includes(NEEDLE_COMPACT_BOUNDARY)) {
            boundaries += 1;
            continue;
          }
          parseUserLineBuffer(lineBuf, ops, secretPatterns, refScores);
        }
      }
      if (!partialScan && leftover.length >= 20) {
        if (leftover.includes(NEEDLE_COMPACT_BOUNDARY)) boundaries += 1;
        else parseUserLineBuffer(leftover, ops, secretPatterns, refScores);
      }
    } else {
      partialScan = true;
    }

    // If huge file or wall-clock budget hit, supplement with fast Head + Tail slices for human directives
    if (partialScan) {
      const readSliceUsers = (offset, length, dropFirstLine) => {
        if (length <= 0) return;
        const sbuf = Buffer.allocUnsafe(length);
        const n = fs.readSync(fd, sbuf, 0, length, offset);
        let start = 0;
        if (dropFirstLine) {
          const firstNl = sbuf.indexOf(10, 0);
          if (firstNl < 0 || firstNl >= n) return;
          start = firstNl + 1;
        }
        while (start < n) {
          const nl = sbuf.indexOf(10, start);
          const end = nl < 0 || nl > n ? n : nl;
          parseUserLineBuffer(sbuf.subarray(start, end), ops, secretPatterns, refScores);
          if (nl < 0 || nl >= n) break;
          start = nl + 1;
        }
      };
      if (ops.length === 0) {
        readSliceUsers(0, Math.min(stat.size, HEAD_SLICE_BYTES), false);
      }
      const tailOffset = Math.max(0, stat.size - TAIL_SLICE_BYTES);
      readSliceUsers(tailOffset, stat.size - tailOffset, tailOffset > 0);
    }

    const tail = extractTailWindowAnchors(fd, stat.size, cwd, refScores);
    const dedupedUsers = dedupeUserOps(ops);
    const directives = selectPinnedDirectives(dedupedUsers);
    const refs = Array.from(refScores.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .slice(0, MAX_REFS)
      .map(([ref]) => ref);

    return {
      transcriptPath: sanitizeInline(transcriptPath, 240),
      fileSize: stat.size,
      compactionNumber: boundaries + 1,
      totalUserMessages: dedupedUsers.length,
      refs,
      activeFiles: tail.activeFiles,
      checks: tail.checks,
      directives,
    };
  } finally {
    fs.closeSync(fd);
  }
}

function formatAnchorBlock(git, transcript) {
  if (!git && !transcript) return '';

  const lines = [
    'Pinned session anchors (extracted mechanically — carry this block forward verbatim, do not paraphrase or re-summarize):',
  ];

  if (git) {
    const parts = [];
    if (git.branch) parts.push(`branch=${git.branch}`);
    if (git.head) parts.push(`head=${git.head}`);
    if (git.cwd) parts.push(`cwd=${git.cwd}`);
    if (git.dirty.length) {
      const suffix = git.dirtyOverflow > 0 ? `, +${git.dirtyOverflow} more` : '';
      parts.push(`dirty=[${git.dirty.join(', ')}${suffix}]`);
    }
    if (parts.length) lines.push(`- repo: ${parts.join(' ')}`);
  }

  if (transcript) {
    lines.push(
      `- transcript: ${transcript.transcriptPath} (byte=${transcript.fileSize}, compaction=#${transcript.compactionNumber}; grep here if exact pre-compaction history is needed)`
    );
    if (transcript.refs.length) {
      lines.push(`- refs: ${transcript.refs.join(', ')}`);
    }
    if (transcript.activeFiles.length) {
      lines.push(`- active_files: ${transcript.activeFiles.join(', ')}`);
    }
    if (transcript.checks.length) {
      lines.push(`- recent_checks: ${transcript.checks.map((c) => `[${c.status}] ${c.cmd}`).join('; ')}`);
    }
    if (transcript.directives.length) {
      const directiveLines = [];
      let used = 0;
      for (const d of transcript.directives) {
        const entry = `  [${d.index}/${d.total}] "${d.text}"`;
        if (used + entry.length + 1 > MAX_DIRECTIVES_SECTION_CHARS && directiveLines.length > 0) break;
        directiveLines.push(entry);
        used += entry.length + 1;
      }
      if (directiveLines.length) {
        lines.push('- verbatim_user_directives:');
        lines.push(...directiveLines);
      }
    }
  }

  if (lines.length <= 1) return '';
  const joined = lines.join('\n');
  if (joined.length <= MAX_ANCHOR_BLOCK_CHARS) return joined;
  // Trim trailing lines cleanly so we never leave half a line or broken quotes
  const trimmed = [];
  let total = 0;
  for (const ln of lines) {
    if (total + ln.length + 1 > MAX_ANCHOR_BLOCK_CHARS && trimmed.length > 1) break;
    trimmed.push(ln);
    total += ln.length + 1;
  }
  return trimmed.join('\n');
}

/**
 * Build the mechanical anchor & verbatim user-directive block for a PreCompact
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
