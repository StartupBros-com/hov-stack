#!/usr/bin/env node
// Direct Chrome DevTools Protocol (CDP) driver for gemini.google.com (Gemini 4 Carbon/Neon).
//
// Zero external dependencies; requires Node >= 21 (global WebSocket + fetch).
// Speaks the same CLI + session-metadata contract that oracle-review.sh expects from
// @steipete/oracle, so pro-gate's provenance, nonce binding, delivery-disposition, refund proof,
// and --harvest recovery work identically on Google AI Ultra's separate web chat pool.
//
// Live-verified against boq_gemini-web-uiserver_20261214.04_p0 (WebChannel processSession):
//   - Model picker button: [data-test-id="bard-mode-menu-button"]
//   - Model menu:          [data-test-id="gem-mode-menu"]
//   - Thinking reset trap: Carbon persists across new chats, but Thinking Level resets to Low on
//     fresh /app tabs. This driver selects both model and thinking level and fails closed unless
//     the picker button's aria-label confirms the exact requested pair (e.g. "currently Carbon High").
//   - Direct file upload:  input.hidden-file-input (document/code input accepting .diff/.patch/...)
//     via CDP DOM.setFileInputFiles.
//   - Usage pre-flight:    /u/<authuser>/usage exposes live 5-hour and weekly percentages + resets.

import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { parseTestPollMs } from './cdp-test-timing.mjs';

export const GEMINI_CDP_VERSION = 'gemini-cdp-1.0.0';

export const GEMINI_MODELS = {
  'gemini-4-carbon': {
    key: 'gemini-4-carbon',
    displayName: 'Gemini 4 Carbon',
    shortLabel: 'Carbon',
    optionTestId: 'bard-mode-option-95a4c0abcba24364',
    optionPattern: '(?:^|\\b)4\\s+carbon(?:\\b|$)',
    supportsThinking: true,
  },
  'gemini-4-neon': {
    key: 'gemini-4-neon',
    displayName: 'Gemini 4 Neon',
    shortLabel: 'Neon',
    optionTestId: 'bard-mode-option-797f3d0293f288ad',
    optionPattern: '(?:^|\\b)4\\s+neon(?:\\b|$)',
    supportsThinking: true,
  },
  'gemini-4-hydrogen': {
    key: 'gemini-4-hydrogen',
    displayName: 'Gemini 4 Hydrogen',
    shortLabel: 'Hydrogen',
    optionTestId: 'bard-mode-option-56fdd199312815e2',
    optionPattern: '(?:^|\\b)4\\s+hydrogen(?:\\b|$)',
    supportsThinking: true,
  },
  auto: {
    key: 'auto',
    displayName: 'Gemini Auto',
    shortLabel: 'Auto',
    optionTestId: 'bard-mode-option-1d44b34bcaa1c04d',
    optionPattern: '^auto\\b',
    supportsThinking: false,
  },
};

const MODEL_ALIASES = {
  'gemini-4-carbon': 'gemini-4-carbon',
  carbon: 'gemini-4-carbon',
  '4-carbon': 'gemini-4-carbon',
  'gemini-4-neon': 'gemini-4-neon',
  neon: 'gemini-4-neon',
  '4-neon': 'gemini-4-neon',
  'gemini-4-hydrogen': 'gemini-4-hydrogen',
  hydrogen: 'gemini-4-hydrogen',
  '4-hydrogen': 'gemini-4-hydrogen',
  auto: 'auto',
  'gemini-auto': 'auto',
};

export const THINKING_LEVELS = {
  low: { key: 'low', label: 'Low', ariaSuffix: '' },
  medium: { key: 'medium', label: 'Medium', ariaSuffix: 'Medium' },
  high: { key: 'high', label: 'High', ariaSuffix: 'High' },
};

export const GEMINI_CONVERSATION_URL_RE =
  /^https:\/\/gemini\.google\.com(?:\/u\/\d+)?\/app\/[A-Za-z0-9_-]+(?:[?#].*)?$/;

export const GEMINI_THROTTLE_RE =
  /reached your (?:usage |daily |weekly |5-hour |five-hour )?limit|you(?:'ve| have) reached (?:the |your )?(?:usage )?limit|limit (?:will )?refresh(?:es)?|continue(?: your conversation)? with flash-lite|temporarily unavailable due to high demand|too many requests/i;

const GEMINI_ERROR_RE =
  /something went wrong|there was an error generating|couldn't process your request|unable to complete your request/i;

const MARKER_RE = /\b(pg-run-[A-Za-z0-9.-]+)\b/;
const MARKER_SAFE_RE = /^pg-run-[A-Za-z0-9.-]+$/;

export function normalizeModel(raw) {
  const key = String(raw ?? 'gemini-4-carbon').trim().toLowerCase().replace(/[\s_]+/g, '-');
  const resolved = MODEL_ALIASES[key];
  if (!resolved) return null;
  return GEMINI_MODELS[resolved];
}

export function normalizeThinking(raw) {
  const key = String(raw ?? 'high').trim().toLowerCase();
  return THINKING_LEVELS[key] ?? null;
}

export function parseDurationSeconds(raw, fallback = 3600) {
  if (raw === undefined || raw === null || raw === '') return fallback;
  const text = String(raw).trim().toLowerCase();
  if (/^\d+$/.test(text)) {
    const value = Number(text);
    return value > 0 ? value : null;
  }
  const match = text.match(/^(\d+(?:\.\d+)?)(ms|s|m|h)$/);
  if (!match) return null;
  const value = Number(match[1]);
  if (!Number.isFinite(value) || value <= 0) return null;
  const mult = match[2] === 'ms' ? 0.001 : match[2] === 's' ? 1 : match[2] === 'm' ? 60 : 3600;
  return Math.max(1, Math.ceil(value * mult));
}

export function parseHostPort(raw, defaultPort = '9222') {
  const value = String(raw ?? '').trim();
  if (!value) return { host: '127.0.0.1', port: String(defaultPort) };
  const stripped = value.replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
  if (/^\d+$/.test(stripped)) return { host: '127.0.0.1', port: stripped };
  const idx = stripped.lastIndexOf(':');
  if (idx > 0 && /^\d+$/.test(stripped.slice(idx + 1))) {
    return { host: stripped.slice(0, idx), port: stripped.slice(idx + 1) };
  }
  return null;
}

export function geminiBasePath(authuser) {
  if (authuser === null || authuser === undefined || authuser === '') return '';
  const text = String(authuser).trim();
  if (!/^\d+$/.test(text)) return null;
  return `/u/${text}`;
}

export function geminiAppUrl(authuser) {
  const prefix = geminiBasePath(authuser);
  if (prefix === null) return null;
  return `https://gemini.google.com${prefix}/app`;
}

export function geminiUsageUrl(authuser) {
  const prefix = geminiBasePath(authuser);
  if (prefix === null) return null;
  return `https://gemini.google.com${prefix}/usage`;
}

export function expectedPickerAriaMatches(ariaLabel, modelSpec, thinkingSpec) {
  const label = String(ariaLabel ?? '').trim().replace(/\s+/g, ' ');
  if (!label) return false;
  if (!modelSpec.supportsThinking) {
    return new RegExp(`currently\\s+${modelSpec.shortLabel}\\b`, 'i').test(label);
  }
  if (thinkingSpec.ariaSuffix) {
    return new RegExp(
      `currently\\s+${modelSpec.shortLabel}\\s+${thinkingSpec.ariaSuffix}\\b`,
      'i',
    ).test(label);
  }
  return (
    new RegExp(`currently\\s+${modelSpec.shortLabel}\\b`, 'i').test(label) &&
    !/\b(medium|high|extra)\b/i.test(label)
  );
}

export function resolvedModelLabel(modelSpec, thinkingSpec) {
  if (!modelSpec.supportsThinking) return modelSpec.displayName;
  return `${modelSpec.displayName} (${thinkingSpec.label})`;
}

export function extractUsageWindow(raw) {
  const text = String(raw ?? '');
  const tail = text.slice(-12_000);
  const currentIdx = tail.search(/current usage/i);
  const limitsIdx = tail.search(/usage limits/i);
  let anchor = -1;
  if (limitsIdx >= 0 && (currentIdx < 0 || limitsIdx <= currentIdx)) {
    anchor = limitsIdx;
  } else if (currentIdx >= 0) {
    anchor = currentIdx;
  }
  if (anchor >= 0) {
    const start = Math.max(0, anchor - 500);
    return tail.slice(start, start + 4_500);
  }
  return tail.slice(-8_000);
}

export function parseUsageText(text) {
  const normalized = String(text ?? '').replace(/\r\n?/g, '\n');
  const lines = normalized.split('\n').map((l) => l.trim()).filter(Boolean);
  let fiveHourPct = null;
  let fiveHourReset = null;
  let weeklyPct = null;
  let weeklyReset = null;
  let extraUsage = null;

  const SECTION_RE = /^(?:current usage|weekly limit|usage settings|extra usage)$/i;
  const findNext = (startIdx, regex, span = 5) => {
    for (let i = startIdx; i < Math.min(lines.length, startIdx + span); i += 1) {
      if (SECTION_RE.test(lines[i])) break;
      const m = lines[i].match(regex);
      if (m) return m;
    }
    return null;
  };

  for (let i = 0; i < lines.length; i += 1) {
    const lower = lines[i].toLowerCase();
    if (fiveHourPct === null && lower === 'current usage') {
      const pct = findNext(i + 1, /^(\d+)%\s*used$/i, 5);
      const rst = findNext(i + 1, /^resets\s+(.+)$/i, 6);
      if (pct) fiveHourPct = Number(pct[1]);
      if (rst) fiveHourReset = rst[1].trim();
    } else if (weeklyPct === null && lower === 'weekly limit') {
      const pct = findNext(i + 1, /^(\d+)%\s*used$/i, 5);
      const rst = findNext(i + 1, /^resets\s+(.+)$/i, 5);
      if (pct) weeklyPct = Number(pct[1]);
      if (rst) weeklyReset = rst[1].trim();
    } else if (extraUsage === null && lower === 'extra usage') {
      const st = findNext(i + 1, /^(on|off)$/i, 3);
      if (st) extraUsage = st[1].toLowerCase();
    }
  }
  return {
    fiveHourPct,
    fiveHourReset,
    weeklyPct,
    weeklyReset,
    extraUsage,
    exhausted: (fiveHourPct !== null && fiveHourPct >= 100) || (weeklyPct !== null && weeklyPct >= 100),
  };
}

export function extractConversationId(url) {
  const match = String(url ?? '').match(
    /^https:\/\/gemini\.google\.com(?:\/u\/\d+)?\/app\/([A-Za-z0-9_-]+)(?:[?#].*)?$/,
  );
  return match ? match[1] : null;
}

export function parseArgs(argv, env = process.env) {
  const opts = {
    version: false,
    help: false,
    model: env.PRO_GATE_GEMINI_MODEL || 'gemini-4-carbon',
    thinking: env.PRO_GATE_GEMINI_THINKING || 'high',
    authuser: env.PRO_GATE_GEMINI_AUTHUSER ?? '',
    tempChat: env.PRO_GATE_GEMINI_TEMP_CHAT === '1',
    checkUsage: env.PRO_GATE_GEMINI_USAGE_CHECK !== '0',
    closeTab: false,
    remoteChrome: env.ORACLE_BROWSER_PORT ? `127.0.0.1:${env.ORACLE_BROWSER_PORT}` : '127.0.0.1:9222',
    slug: null,
    prompt: null,
    promptFile: null,
    files: [],
    writeOutput: null,
    timeoutRaw: '3600',
    browserArchive: 'never',
    browserAttachments: env.PRO_GATE_BROWSER_ATTACHMENTS || 'auto',
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const next = () => {
      if (i + 1 >= argv.length) throw new Error(`missing value for ${arg}`);
      i += 1;
      return argv[i];
    };
    switch (arg) {
      case '--version':
      case '-V':
        opts.version = true;
        break;
      case '--help':
      case '-h':
        opts.help = true;
        break;
      case '-m':
      case '--model':
        opts.model = next();
        break;
      case '--thinking':
      case '--thinking-level':
        opts.thinking = next();
        break;
      case '--authuser':
        opts.authuser = next();
        break;
      case '--temp-chat':
        opts.tempChat = true;
        break;
      case '--no-temp-chat':
        opts.tempChat = false;
        break;
      case '--check-usage':
        opts.checkUsage = true;
        break;
      case '--no-check-usage':
        opts.checkUsage = false;
        break;
      case '--close-tab':
        opts.closeTab = true;
        break;
      case '--remote-chrome':
        opts.remoteChrome = next();
        break;
      case '--port':
        opts.remoteChrome = `127.0.0.1:${next()}`;
        break;
      case '--slug':
        opts.slug = next();
        break;
      case '-p':
      case '--prompt':
        opts.prompt = next();
        break;
      case '--prompt-file':
        opts.promptFile = next();
        break;
      case '--file':
      case '-f':
        opts.files.push(next());
        break;
      case '--write-output':
      case '--out':
      case '-o':
        opts.writeOutput = next();
        break;
      case '--timeout':
        opts.timeoutRaw = next();
        break;
      case '--browser-archive':
        opts.browserArchive = next();
        break;
      case '--browser-attachments':
        opts.browserAttachments = next();
        break;
      // Accepted Oracle compatibility flags (ignored cleanly)
      case '-e':
      case '--engine':
      case '--browser-model-strategy':
      case '--browser-url':
      case '--chatgpt-url':
      case '--browser-thinking-time':
      case '--gemini-browser-mode':
        next();
        break;
      case '--no-notify':
      case '--force':
      case '--no-gemini-fallback':
      case '--wait':
        break;
      default:
        throw new Error(`unknown option: ${arg}`);
    }
  }
  return opts;
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class CdpSession {
  constructor(wsUrl, defaultTimeoutMs = 30_000) {
    this.wsUrl = wsUrl;
    this.defaultTimeoutMs = defaultTimeoutMs;
    this.ws = null;
    this.nextId = 1;
    this.pending = new Map();
    this.closed = false;
  }

  async connect(timeoutMs = 15_000) {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`CDP connect timeout: ${this.wsUrl}`)), timeoutMs);
      this.ws.addEventListener('open', () => {
        clearTimeout(timer);
        resolve();
      }, { once: true });
      this.ws.addEventListener('error', (err) => {
        clearTimeout(timer);
        reject(new Error(`CDP WebSocket error: ${err?.message || 'connection failed'}`));
      }, { once: true });
    });

    this.ws.addEventListener('message', (event) => {
      let msg;
      try { msg = JSON.parse(String(event.data)); } catch { return; }
      if (!msg.id || !this.pending.has(msg.id)) return;
      const entry = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      clearTimeout(entry.timer);
      if (msg.error) {
        entry.reject(new Error(`CDP ${entry.method}: ${msg.error.message || JSON.stringify(msg.error)}`));
      } else {
        entry.resolve(msg.result ?? {});
      }
    });

    this.ws.addEventListener('close', () => {
      this.closed = true;
      for (const [, entry] of this.pending) {
        clearTimeout(entry.timer);
        entry.reject(new Error(`CDP closed during ${entry.method}`));
      }
      this.pending.clear();
    });
  }

  send(method, params = {}, timeoutMs = this.defaultTimeoutMs) {
    if (!this.ws || this.closed) return Promise.reject(new Error(`CDP not connected (${method})`));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP ${method} timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      this.pending.set(id, { method, resolve, reject, timer });
      try {
        this.ws.send(JSON.stringify({ id, method, params }));
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(id);
        reject(err);
      }
    });
  }

  async evaluate(expression, { awaitPromise = false, timeoutMs = 20_000 } = {}) {
    const res = await this.send('Runtime.evaluate', {
      expression,
      returnByValue: true,
      awaitPromise,
    }, timeoutMs);
    if (res.exceptionDetails) {
      const text = res.exceptionDetails.exception?.description || res.exceptionDetails.text || 'Runtime.evaluate exception';
      throw new Error(text);
    }
    return res.result?.value;
  }

  close() {
    this.closed = true;
    try { this.ws?.close(); } catch {}
  }
}

async function fetchJson(url, init = {}, timeoutMs = 15_000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { ...init, signal: controller.signal });
    const text = await response.text();
    let value = null;
    try { value = JSON.parse(text); } catch {}
    return { ok: response.ok, status: response.status, value, text };
  } finally {
    clearTimeout(timer);
  }
}

async function openTab(baseUrl, targetUrl) {
  const encoded = encodeURIComponent(targetUrl);
  let res = await fetchJson(`${baseUrl}/json/new?${encoded}`, { method: 'PUT' });
  if (!res.ok) res = await fetchJson(`${baseUrl}/json/new?${encoded}`, {});
  if (!res.ok || !res.value?.id || !res.value?.webSocketDebuggerUrl) {
    throw new Error(`failed to open CDP tab for ${targetUrl} (HTTP ${res.status})`);
  }
  return res.value;
}

async function closeTab(baseUrl, targetId) {
  if (!targetId) return false;
  try {
    const res = await fetchJson(`${baseUrl}/json/close/${encodeURIComponent(targetId)}`, {}, 5_000);
    return res.ok;
  } catch {
    return false;
  }
}

function writeAtomic(filePath, content) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  const tmp = `${filePath}.tmp.${process.pid}.${Date.now()}`;
  fs.writeFileSync(tmp, content, 'utf8');
  fs.renameSync(tmp, filePath);
}

function writeSessionMeta(slug, state) {
  if (!slug) return;
  const oracleHome = process.env.ORACLE_HOME_DIR || path.join(os.homedir(), '.oracle');
  const metaPath = path.join(oracleHome, 'sessions', slug, 'meta.json');
  try {
    writeAtomic(metaPath, `${JSON.stringify(state, null, 2)}\n`);
  } catch (err) {
    console.error(`[gemini-cdp] warning: failed writing session metadata: ${err.message}`);
  }
}

function rememberConversationUrl(marker, url) {
  if (!marker || !MARKER_SAFE_RE.test(marker) || !GEMINI_CONVERSATION_URL_RE.test(url || '')) return;
  const pgHome = process.env.PRO_GATE_HOME || path.join(os.homedir(), '.pro-review-daemon');
  const memoDir = path.join(pgHome, 'conversation-urls');
  const memoFile = path.join(memoDir, marker);
  try {
    if (fs.existsSync(memoFile)) return;
    writeAtomic(memoFile, `${url}\n`);
  } catch {}
}

function recordThrottleCooldown(reason = 'gemini-throttle') {
  const pgHome = process.env.PRO_GATE_HOME;
  const file = process.env.PRO_GATE_COOLDOWN_FILE || (pgHome ? path.join(pgHome, 'throttle.cooldown') : null);
  if (!file) return;
  try {
    writeAtomic(file, `${new Date().toISOString()} ${reason}\n`);
  } catch {}
}

// Browser-side serializer converting Gemini's <message-content> DOM into faithful Markdown
// without touching the shared OS clipboard (safe under concurrent pro-gate slots).
export const EXTRACT_MARKDOWN_EXPR = `(() => {
  const turns = Array.from(document.querySelectorAll('model-response'));
  const last = turns[turns.length - 1];
  if (!last) return null;
  const root = last.querySelector('message-content .markdown-main-panel')
    || last.querySelector('message-content');
  if (!root) return null;

  const SKIP_TAGS = new Set([
    'BUTTON', 'MAT-ICON', 'GEM-ICON', 'SVG', 'SCRIPT', 'STYLE',
    'SOURCES-LIST', 'SOURCES-CAROUSEL-INLINE', 'SOURCE-INLINE-CHIP', 'SOURCE-FOOTNOTE',
    'MODEL-RESPONSE-DISCLAIMERS', 'THINKING-OVERLAY',
  ]);
  const isSkipped = (el) => SKIP_TAGS.has(el.tagName)
    || (el.tagName === 'RESPONSE-ELEMENT' && el.classList?.contains('no-md'))
    || Boolean(el.classList?.contains('hide-from-message-actions'));

  const inlineText = (node) => {
    if (!node) return '';
    if (node.nodeType === 3) return node.nodeValue || '';
    if (node.nodeType !== 1) return '';
    const tag = node.tagName;
    if (isSkipped(node)) return '';
    if (tag === 'BR') return '\\n';
    if (tag === 'CODE' && !node.closest('pre')) {
      const inner = (node.textContent || '').replace(/\\r\\n?/g, '\\n');
      const fence = inner.includes('\`') ? '\`\`' : '\`';
      return fence + inner + fence;
    }
    if (tag === 'STRONG' || tag === 'B') {
      const inner = childrenInline(node);
      return inner ? '**' + inner + '**' : '';
    }
    if (tag === 'EM' || tag === 'I') {
      const inner = childrenInline(node);
      return inner ? '*' + inner + '*' : '';
    }
    if (tag === 'A') {
      const text = childrenInline(node).trim();
      const href = node.getAttribute('href') || '';
      if (!href || text === href) return text;
      return '[' + text + '](' + href + ')';
    }
    return childrenInline(node);
  };

  const childrenInline = (el) => Array.from(el.childNodes).map(inlineText).join('');

  const serializeBlock = (node, indent = '') => {
    if (!node) return '';
    if (node.nodeType === 3) {
      const t = (node.nodeValue || '').trim();
      return t ? indent + t : '';
    }
    if (node.nodeType !== 1) return '';
    const tag = node.tagName;
    if (isSkipped(node)) return '';
    if (tag === 'CODE-BLOCK' || tag === 'PRE') {
      const pre = tag === 'PRE' ? node : node.querySelector('pre');
      const code = (pre?.querySelector('code') || pre || node).textContent || '';
      const langNode = tag === 'CODE-BLOCK'
        ? node.querySelector('.code-block-decoration span, [class*="language"]')
        : null;
      const lang = (langNode?.textContent || '').trim().toLowerCase().replace(/[^a-z0-9_+-]/g, '');
      const body = code.replace(/\\r\\n?/g, '\\n').replace(/\\n$/, '');
      return indent + '\`\`\`' + lang + '\\n' + body + '\\n' + indent + '\`\`\`';
    }
    if (/^H[1-6]$/.test(tag)) {
      const level = Number(tag[1]);
      const text = childrenInline(node).trim();
      return text ? indent + '#'.repeat(level) + ' ' + text : '';
    }
    if (tag === 'HR') return indent + '---';
    if (tag === 'BLOCKQUOTE') {
      const inner = serializeChildren(node, '');
      return inner.split('\\n').map((l) => indent + '> ' + l).join('\\n');
    }
    if (tag === 'UL' || tag === 'OL') {
      const items = Array.from(node.children).filter((c) => c.tagName === 'LI');
      return items.map((li, idx) => {
        const prefix = tag === 'OL' ? (idx + 1) + '. ' : '- ';
        const parts = [];
        let inlineBuf = '';
        for (const child of Array.from(li.childNodes)) {
          if (child.nodeType === 1 && ['UL', 'OL', 'PRE', 'CODE-BLOCK', 'BLOCKQUOTE'].includes(child.tagName)) {
            if (inlineBuf.trim()) { parts.push(inlineBuf.trim()); inlineBuf = ''; }
            const sub = serializeBlock(child, indent + '  ');
            if (sub) parts.push(sub);
          } else if (child.nodeType === 1 && child.tagName === 'P') {
            const p = childrenInline(child).trim();
            if (p) { if (inlineBuf.trim()) { parts.push(inlineBuf.trim()); inlineBuf = ''; } parts.push(p); }
          } else {
            inlineBuf += inlineText(child);
          }
        }
        if (inlineBuf.trim()) parts.push(inlineBuf.trim());
        if (parts.length === 0) return '';
        const first = indent + prefix + parts[0];
        if (parts.length === 1) return first;
        return [first, ...parts.slice(1).map((p) => (p.startsWith(indent + '  ') ? p : indent + '  ' + p))].join('\\n');
      }).filter(Boolean).join('\\n');
    }
    if (tag === 'TABLE') {
      const rows = Array.from(node.querySelectorAll('tr')).map((tr) =>
        Array.from(tr.querySelectorAll('th, td')).map((cell) =>
          childrenInline(cell).replace(/\\s+/g, ' ').replace(/\\|/g, '\\\\|').trim()
        )
      ).filter((r) => r.length > 0);
      if (rows.length === 0) return '';
      const out = ['| ' + rows[0].join(' | ') + ' |', '| ' + rows[0].map(() => '---').join(' | ') + ' |'];
      for (const row of rows.slice(1)) out.push('| ' + row.join(' | ') + ' |');
      return out.join('\\n');
    }
    if (tag === 'P') {
      const text = childrenInline(node).trim();
      return text ? indent + text : '';
    }
    const blockChildren = Array.from(node.children).some((c) =>
      ['P', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'UL', 'OL', 'PRE', 'CODE-BLOCK', 'BLOCKQUOTE', 'TABLE', 'HR'].includes(c.tagName)
    );
    if (blockChildren) return serializeChildren(node, indent);
    const text = childrenInline(node).trim();
    return text ? indent + text : '';
  };

  const serializeChildren = (el, indent = '') =>
    Array.from(el.childNodes).map((c) => serializeBlock(c, indent)).filter(Boolean).join('\\n\\n');

  const md = serializeChildren(root).trim();
  return md || (root.innerText || root.textContent || '').trim();
})()`;

function signedOutHint(authuser) {
  const slot = String(authuser ?? '').trim();
  if (!slot) {
    return 'Sign into gemini.google.com, or if your Google AI Ultra account is a secondary Chrome slot, set PRO_GATE_GEMINI_AUTHUSER=1 (check /u/1/app).';
  }
  return `Sign into gemini.google.com/u/${slot}/app or verify PRO_GATE_GEMINI_AUTHUSER=${slot}.`;
}

// #1489: exit codes for a failure before Send that says the provider, not this review, is the
// problem. The engine refunds the round, skips retries and salvage, and defers (exit 8).
export const EXIT_GEMINI_UNAVAILABLE = 6; // neither the usage counters nor the composer rendered
export const EXIT_SIGNED_OUT = 7;         // a person must sign into Google or solve its CAPTCHA
const COMPOSER_NUDGE_MS = 15_000;
// Test-only: a tagged fixture run may shorten the 60s composer wait (parseTestPollMs caps it at
// 20s, so the override can never lengthen it). Production never sets either variable.
const COMPOSER_WAIT_MS = process.env.PRO_GATE_TEST_MODE === 'ci-fixture'
  ? (parseTestPollMs(process.env.PRO_GATE_TEST_COMPOSER_MS) ?? 60_000)
  : 60_000;

function signedOutError(message) {
  const err = new Error(message);
  err.exitCode = EXIT_SIGNED_OUT;
  err.detailCode = 'signed-out';
  return err;
}

// #1561: Google sends a browser it distrusts to www.google.com/sorry/. Only a person can solve that
// CAPTCHA, and more page loads can prolong the block, so stop at the first sight of it.
function assertNoUnusualTrafficPage(href) {
  if (!/^https:\/\/([a-z0-9-]+\.)*google\.com\/sorry\//i.test(href || '')) return;
  const err = new Error('Google is showing its "unusual traffic" CAPTCHA instead of Gemini. Open the review browser (login-view.sh on Linux and WSL), load gemini.google.com and solve it.');
  err.exitCode = EXIT_SIGNED_OUT;
  err.detailCode = 'unusual-traffic';
  throw err;
}

// #1489: what the page showed when it never became ready, so the next incident names its cause
// (outage page, consent or sign-in interstitial, blank renderer, hidden tab). Field lengths are
// capped so the one log line stays bounded and valid JSON; `main` keeps the history sidebar out.
async function readinessSnapshot(cdp) {
  try {
    const snap = await cdp.evaluate(`(() => {
      // A sign-in or account page can show the account's address: never log or record it.
      const text = ((document.querySelector('main') || document.body)?.innerText || '')
        .replace(/[^\\s@]+@[^\\s@]+/g, '[email]').replace(/\\s+/g, ' ').trim();
      return {
        href: (location.href || '').slice(0, 200),
        title: (document.title || '').slice(0, 120),
        readyState: document.readyState,
        visibilityState: document.visibilityState,
        editor: Boolean(document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i], div[contenteditable="true"]')),
        modeButton: Boolean(document.querySelector('[data-test-id="bard-mode-menu-button"]')),
        textLength: text.length,
        text: text.slice(0, 300),
      };
    })()`, { timeoutMs: 5_000 });
    return snap && typeof snap === 'object' ? snap : { unreadable: true };
  } catch (err) {
    return { unreadable: true, error: String(err?.message || err).slice(0, 200) };
  }
}

async function waitForComposer(cdp, deadline, authuser = '') {
  let sawSignIn = false;
  let lastNudge = 0;
  while (Date.now() < deadline) {
    const state = await cdp.evaluate(`(() => {
      const href = location.href || '';
      const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i], div[contenteditable="true"]');
      const modeBtn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
      const signInBtn = document.querySelector('a[href*="ServiceLogin"], button[aria-label="Sign in"]');
      const hasSNlM0e = Boolean(window.WIZ_global_data && window.WIZ_global_data.SNlM0e);
      const bodySignIn = href.includes('accounts.google.com')
        || (Boolean(signInBtn) && !hasSNlM0e)
        || (Array.from(document.querySelectorAll('button, a')).some((el) => (el.innerText || '').trim() === 'Sign in') && !hasSNlM0e);
      return {
        href,
        ready: Boolean(editor && modeBtn),
        signedOut: bodySignIn,
        hasSNlM0e,
        modeAria: modeBtn ? modeBtn.getAttribute('aria-label') : null,
        hidden: document.visibilityState === 'hidden',
      };
    })()`);
    assertNoUnusualTrafficPage(state?.href);
    if (state?.signedOut) sawSignIn = true;
    if (state?.ready && !state.signedOut) return state;
    if (sawSignIn && Date.now() + 25_000 > deadline) break;
    // #1489: a background tab can sit unpainted, so the composer never appears. #1457 flushes a
    // hidden tab after Send; do the same before it, at most once per COMPOSER_NUDGE_MS.
    if (state?.hidden && Date.now() - lastNudge >= COMPOSER_NUDGE_MS) {
      lastNudge = Date.now();
      console.error('[gemini-cdp] Composer tab is hidden and not ready; calling Page.bringToFront to flush its first paint.');
      await cdp.send('Page.bringToFront').catch(() => {});
    }
    await sleep(1_000);
  }
  if (sawSignIn) {
    throw signedOutError(
      `Gemini is not signed in for this authuser slot (Sign in button visible / accounts.google.com). ${signedOutHint(authuser)}`,
    );
  }
  const page = await readinessSnapshot(cdp);
  console.error(`[gemini-cdp] page at readiness timeout: ${JSON.stringify(page)}`);
  const err = new Error('Timed out waiting for Gemini composer and mode picker to become ready.');
  err.detailCode = 'composer-timeout';
  err.page = page;
  throw err;
}

async function checkUsagePreflight(cdp, usageUrl, alreadyAtUrl = false, authuser = '') {
  if (!alreadyAtUrl) {
    await cdp.send('Page.navigate', { url: usageUrl });
  }
  const deadline = Date.now() + 15_000;
  let parsed = null;
  while (Date.now() < deadline) {
    await sleep(1_000);
    const state = await cdp.evaluate(`(() => {
      const bodyText = document.body?.innerText || '';
      const raw = document.querySelector('main')?.innerText || bodyText;
      const extractUsageWindow = ${extractUsageWindow.toString()};
      return {
        href: location.href || '',
        text: extractUsageWindow(raw),
        signedOut: location.href.includes('accounts.google.com') || (!window.WIZ_global_data?.SNlM0e && /\\bsign in\\b/i.test(bodyText)),
      };
    })()`);
    assertNoUnusualTrafficPage(state?.href);
    if (state?.signedOut) {
      throw signedOutError(`Gemini /usage page indicates signed-out session. ${signedOutHint(authuser)}`);
    }
    if (state?.text && /current usage|weekly limit/i.test(state.text)) {
      parsed = parseUsageText(state.text);
      if (parsed.fiveHourPct !== null || parsed.weeklyPct !== null) break;
    }
  }
  if (!parsed) {
    console.error('[gemini-cdp] pre-flight usage check inconclusive (usage counters did not render within 15s); continuing.');
    console.error(`[gemini-cdp] usage page at pre-flight timeout: ${JSON.stringify(await readinessSnapshot(cdp))}`);
    // #1489: `rendered: false` lets a later composer timeout be read as provider-wide.
    return { exhausted: false, rendered: false };
  }
  console.error(
    `[gemini-cdp] Usage pre-flight: 5h=${parsed.fiveHourPct ?? '?'}%${parsed.fiveHourReset ? ` (resets ${parsed.fiveHourReset})` : ''}, weekly=${parsed.weeklyPct ?? '?'}%${parsed.weeklyReset ? ` (resets ${parsed.weeklyReset})` : ''}, extra=${parsed.extraUsage ?? '?'}`,
  );
  return parsed;
}

async function selectModelAndThinking(cdp, modelSpec, thinkingSpec) {
  const openMenu = async () => {
    const alreadyOpen = await cdp.evaluate(`Boolean(document.querySelector('[data-test-id="gem-mode-menu"]'))`);
    if (alreadyOpen) return;
    const clicked = await cdp.evaluate(`(() => {
      const btn = document.querySelector('[data-test-id="bard-mode-menu-button"]');
      if (!(btn instanceof HTMLElement)) return false;
      btn.click();
      return true;
    })()`);
    if (!clicked) throw new Error('Gemini mode picker button ([data-test-id="bard-mode-menu-button"]) not found.');
    const deadline = Date.now() + 8_000;
    while (Date.now() < deadline) {
      const open = await cdp.evaluate(`Boolean(document.querySelector('[data-test-id="gem-mode-menu"]'))`);
      if (open) return;
      await sleep(200);
    }
    throw new Error('Gemini mode picker menu ([data-test-id="gem-mode-menu"]) did not open.');
  };

  const readAria = async () =>
    cdp.evaluate(`document.querySelector('[data-test-id="bard-mode-menu-button"]')?.getAttribute('aria-label') || ''`);

  // Step 1: Select model if not already selected (or always verify explicitly).
  await openMenu();
  const modelResult = await cdp.evaluate(`(() => {
    const menu = document.querySelector('[data-test-id="gem-mode-menu"]');
    if (!menu) return { ok: false, reason: 'menu-missing' };
    const optionRe = new RegExp(${JSON.stringify(modelSpec.optionPattern)}, 'i');
    const radios = Array.from(menu.querySelectorAll('[role="menuitemradio"]'));
    let target = menu.querySelector(${JSON.stringify(`[data-test-id="${modelSpec.optionTestId}"]`)});
    if (!target) {
      target = radios.find((el) => optionRe.test((el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim()));
    }
    if (!target) {
      return {
        ok: false,
        reason: 'option-not-found',
        available: radios.map((r) => ({ testId: r.getAttribute('data-test-id'), text: (r.innerText || '').replace(/\\s+/g, ' ').trim() })),
      };
    }
    if (target.getAttribute('aria-disabled') === 'true' || target.disabled) {
      return { ok: false, reason: 'option-disabled', text: (target.innerText || '').trim() };
    }
    const alreadyChecked = target.getAttribute('aria-checked') === 'true';
    if (!alreadyChecked) target.click();
    return { ok: true, alreadyChecked, text: (target.innerText || '').replace(/\\s+/g, ' ').trim() };
  })()`);
  if (!modelResult?.ok) {
    throw new Error(
      `Failed to select Gemini model ${modelSpec.key}: ${modelResult?.reason || 'unknown'}${modelResult?.available ? ` (available: ${JSON.stringify(modelResult.available)})` : ''}`,
    );
  }
  await sleep(600);

  // Step 2: Explicitly select thinking level (critical: Gemini resets thinking to Low on fresh tabs!).
  if (modelSpec.supportsThinking) {
    await openMenu();
    const triggerResult = await cdp.evaluate(`(() => {
      const menu = document.querySelector('[data-test-id="gem-mode-menu"]');
      if (!menu) return { ok: false, reason: 'menu-missing' };
      const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
      const trigger = items.find((el) => /thinking\\s*level/i.test((el.innerText || el.textContent || '').trim()));
      if (!trigger) return { ok: false, reason: 'thinking-trigger-not-found' };
      trigger.click();
      return { ok: true };
    })()`);
    if (!triggerResult?.ok) {
      throw new Error(`Failed to open Gemini Thinking level submenu: ${triggerResult?.reason || 'unknown'}`);
    }

    const subDeadline = Date.now() + 6_000;
    let levelResult = null;
    while (Date.now() < subDeadline) {
      await sleep(250);
      levelResult = await cdp.evaluate(`(() => {
        const menus = Array.from(document.querySelectorAll('[role="menu"]'));
        const re = new RegExp(${JSON.stringify(`^${thinkingSpec.label}\\b`)}, 'i');
        for (let i = menus.length - 1; i >= 0; i -= 1) {
          const radios = Array.from(menus[i].querySelectorAll('[role="menuitemradio"]'));
          const hit = radios.find((el) => re.test((el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim()));
          if (hit) {
            if (hit.getAttribute('aria-disabled') === 'true' || hit.disabled) {
              return { ok: false, reason: 'thinking-option-disabled' };
            }
            hit.click();
            return { ok: true, text: (hit.innerText || '').replace(/\\s+/g, ' ').trim() };
          }
        }
        return null;
      })()`);
      if (levelResult) break;
    }
    if (!levelResult?.ok) {
      throw new Error(
        `Failed to select Gemini thinking level "${thinkingSpec.label}": ${levelResult?.reason || 'submenu option not found'}`,
      );
    }
    await sleep(600);
  }

  // Step 3: Fail-closed verification on the live picker button's aria-label.
  const verifyDeadline = Date.now() + 5_000;
  let aria = '';
  while (Date.now() < verifyDeadline) {
    aria = await readAria();
    if (expectedPickerAriaMatches(aria, modelSpec, thinkingSpec)) {
      const label = resolvedModelLabel(modelSpec, thinkingSpec);
      console.log(
        `Model selection evidence: requestedKey=${modelSpec.key}; resolvedLabel=${label}; status=selected.`,
      );
      return { aria, label };
    }
    await sleep(300);
  }
  throw new Error(
    `Fail-closed model verification failed: expected ${modelSpec.shortLabel} (${thinkingSpec.label}), but mode picker reported aria-label=${JSON.stringify(aria)}.`,
  );
}

async function enableTempChat(cdp) {
  const clicked = await cdp.evaluate(`(() => {
    const btn = document.querySelector('button[aria-label="Turn on temporary chat"]');
    if (!(btn instanceof HTMLElement)) {
      const already = document.querySelector('button[aria-label="Turn off temporary chat"]');
      return already ? 'already' : 'missing';
    }
    btn.click();
    return 'clicked';
  })()`);
  if (clicked === 'missing') {
    throw new Error('Requested --temp-chat, but "Turn on temporary chat" button was not found.');
  }
  if (clicked === 'clicked') {
    const deadline = Date.now() + 5_000;
    while (Date.now() < deadline) {
      const active = await cdp.evaluate(`Boolean(document.querySelector('button[aria-label="Turn off temporary chat"]'))`);
      if (active) return;
      await sleep(250);
    }
    throw new Error('Temporary chat toggle did not activate after clicking.');
  }
}

export function toBrowserFilePath(absPath, filePathStyle) {
  if (String(filePathStyle || '').toLowerCase() === 'windows' && process.platform === 'linux') {
    try {
      const converted = execFileSync('wslpath', ['-w', absPath], { encoding: 'utf8', timeout: 5_000 }).trim();
      if (converted) return converted;
    } catch {}
  }
  return absPath;
}

async function attachFiles(cdp, filePaths, filePathStyle = '') {
  if (!filePaths.length) return;
  const resolved = filePaths.map((f) => path.resolve(f));
  for (const abs of resolved) {
    const stat = fs.statSync(abs);
    if (!stat.isFile()) throw new Error(`Attachment is not a regular file: ${abs}`);
  }
  const browserPaths = resolved.map((abs) => toBrowserFilePath(abs, filePathStyle));

  await cdp.send('DOM.enable');
  const { root } = await cdp.send('DOM.getDocument', { depth: -1, pierce: true });
  const { nodeIds } = await cdp.send('DOM.querySelectorAll', {
    nodeId: root.nodeId,
    selector: 'input[type="file"].hidden-file-input, input[type="file"]',
  });
  if (!nodeIds?.length) {
    throw new Error('No <input type="file"> element found in Gemini composer for attachment upload.');
  }

  // Prefer the code/document file input (accept includes .diff/.txt) over the image/video input.
  let chosenNodeId = nodeIds[0];
  for (const nodeId of nodeIds) {
    const { attributes = [] } = await cdp.send('DOM.getAttributes', { nodeId });
    const acceptIdx = attributes.indexOf('accept');
    const acceptVal = acceptIdx >= 0 ? attributes[acceptIdx + 1] || '' : '';
    if (/\.(diff|txt|md)\b/i.test(acceptVal)) {
      chosenNodeId = nodeId;
      break;
    }
  }

  await cdp.send('DOM.setFileInputFiles', { nodeId: chosenNodeId, files: browserPaths });
  console.error(`[gemini-cdp] Uploaded ${resolved.length} attachment(s) via DOM.setFileInputFiles; waiting for UI confirmation...`);

  const basenames = resolved.map((f) => path.basename(f));
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    await sleep(600);
    const status = await cdp.evaluate(`(() => {
      const sel = 'uploader-file-preview, .file-preview-container, [data-test-id*="file-preview"], .file-preview, [class*="attachment-chip"]';
      const area = document.querySelector('input-container, input-area-v2, .input-area-container') || document.body;
      const isVisible = (el) => el instanceof HTMLElement && el.offsetParent !== null;
      const rawMatches = Array.from(document.querySelectorAll(sel)).filter((el) =>
        isVisible(el) && !el.closest('user-query, model-response, message-content'),
      );
      const chips = rawMatches.filter((el) => !el.parentElement?.closest(sel));
      const chipText = chips.map((c) => [
        c.innerText,
        c.textContent,
        c.getAttribute('aria-label'),
        c.getAttribute('title'),
      ].filter(Boolean).join('\\n')).join('\\n');
      const areaText = (area?.innerText || '') + '\\n' + chipText;
      const names = ${JSON.stringify(basenames)};
      const matched = names.filter((n) => areaText.includes(n)).length;
      const spinnerSet = new Set();
      for (const rootEl of [area, ...chips]) {
        if (!rootEl) continue;
        for (const sp of rootEl.querySelectorAll('[role="progressbar"], mat-progress-spinner')) {
          if (isVisible(sp)) spinnerSet.add(sp);
        }
      }
      const errText = (document.querySelector('[role="alert"], .mat-mdc-snack-bar-label')?.innerText || '').trim();
      return { previews: chips.length, matched, spinners: spinnerSet.size, errText };
    })()`);
    if (status?.errText && /unsupported|failed|cannot upload|too large/i.test(status.errText)) {
      throw new Error(`Gemini rejected attachment upload: ${status.errText}`);
    }
    if ((status.previews >= resolved.length || status.matched >= resolved.length) && status.spinners === 0) {
      console.error(`[gemini-cdp] Attachment(s) confirmed in composer (previews=${status.previews}, matched=${status.matched}).`);
      return;
    }
  }
  throw new Error(`Timed out waiting for Gemini to confirm ${resolved.length} uploaded attachment(s).`);
}

async function insertAndSubmitPrompt(cdp, prompt, onBeforeSend) {
  const focused = await cdp.evaluate(`(() => {
    const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i], div[contenteditable="true"]');
    if (!(editor instanceof HTMLElement)) return false;
    editor.focus();
    editor.textContent = '';
    return true;
  })()`);
  if (!focused) throw new Error('Gemini prompt editor disappeared before typing.');

  // Chunk large prompts so CDP Input.insertText never overflows frame limits.
  const CHUNK = 32_768;
  for (let offset = 0; offset < prompt.length; offset += CHUNK) {
    await cdp.send('Input.insertText', { text: prompt.slice(offset, offset + CHUNK) }, 30_000);
  }
  await sleep(400);

  const editorLen = await cdp.evaluate(`(() => {
    const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i], div[contenteditable="true"]');
    return (editor?.innerText || editor?.textContent || '').trim().length;
  })()`);
  if (!editorLen) throw new Error('Prompt did not appear in Gemini composer after CDP Input.insertText.');

  // Fail-closed spend boundary: record promptSubmitted=true BEFORE clicking Send so a crash
  // during dispatch never authorizes a double-spending retry.
  if (typeof onBeforeSend === 'function') onBeforeSend();

  const sent = await cdp.evaluate(`(() => {
    const btn = document.querySelector('button.send-button:not([disabled]), button[aria-label="Send message"]:not([disabled])');
    if (btn instanceof HTMLElement && btn.getAttribute('aria-disabled') !== 'true') {
      btn.click();
      return 'clicked';
    }
    return 'enter';
  })()`);
  if (sent !== 'clicked') {
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
    await cdp.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13 });
  }
  console.error(`[gemini-cdp] Prompt dispatched (${sent}, ${editorLen} chars).`);
}

async function waitForCommitAndResponse(cdp, {
  timeoutSecs,
  tempChat,
  marker,
  slug,
  metaState,
}) {
  const startMs = Date.now();
  const commitDeadline = startMs + 60_000;
  const hardDeadline = startMs + timeoutSecs * 1000;
  let committed = false;
  let lastHeartbeat = startMs;
  let recordedUrl = null;
  let settledStableTicks = 0;
  let failureTicks = 0;
  let lastBringToFrontMs = 0;

  while (Date.now() < hardDeadline) {
    const snap = await cdp.evaluate(`(() => {
      const href = location.href || '';
      const userQueries = document.querySelectorAll('user-query').length;
      const pending = Boolean(document.querySelector('pending-response'));
      const stopBtn = Boolean(document.querySelector('button[aria-label*="Stop" i]'));
      const turns = Array.from(document.querySelectorAll('model-response'));
      const lastTurn = turns[turns.length - 1] || null;
      const footerComplete = Boolean(lastTurn?.querySelector('.response-footer.complete'));
      const busy = Boolean(lastTurn?.querySelector('[aria-busy="true"], [role="progressbar"]'));
      const copyBtn = Boolean(lastTurn?.querySelector('button[aria-label="Copy"]'));
      const content = lastTurn?.querySelector('message-content');
      const contentLen = (content?.innerText || content?.textContent || '').trim().length;
      const notice = lastTurn?.querySelector('response-failure-notice');
      const noticeNode = notice && !notice.closest('message-content')
        ? (notice.querySelector('.failure-message') || notice)
        : null;
      const failureNotice = (noticeNode?.innerText || noticeNode?.textContent || '')
        .replace(/\\s+/g, ' ').trim().slice(0, 200);
      const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i]');
      const editorLen = (editor?.innerText || editor?.textContent || '').trim().length;
      const bannerText = Array.from(document.querySelectorAll('[role="alert"], .mat-mdc-snack-bar-label, resque-banner, chat-app-banners, chat-app-announcement-banners'))
        .map((el) => (el.innerText || '').trim())
        .filter(Boolean)
        .join(' | ')
        .slice(0, 600);
      const modeAria = document.querySelector('[data-test-id="bard-mode-menu-button"]')?.getAttribute('aria-label') || '';
      const hidden = document.visibilityState === 'hidden';
      return {
        href,
        userQueries,
        pending,
        stopBtn,
        responseCount: turns.length,
        footerComplete,
        busy,
        copyBtn,
        contentLen,
        failureNotice,
        editorLen,
        bannerText,
        modeAria,
        hidden,
      };
    })()`);

    const convId = extractConversationId(snap.href);
    if (convId && snap.href !== recordedUrl) {
      recordedUrl = snap.href;
      metaState.browser.runtime.conversationId = convId;
      metaState.browser.runtime.tabUrl = snap.href;
      writeSessionMeta(slug, metaState);
      rememberConversationUrl(marker, snap.href);
      console.error(`[gemini-cdp] Conversation bound: ${snap.href}`);
    }

    if (convId || snap.userQueries > 0 || snap.pending || snap.stopBtn || snap.responseCount > 0) {
      committed = true;
    }

    if (snap.bannerText && GEMINI_THROTTLE_RE.test(snap.bannerText)) {
      recordThrottleCooldown('gemini-banner-throttle');
      const err = new Error(`Gemini rate limit / fallback banner observed: ${snap.bannerText}`);
      err.exitCode = 5;
      throw err;
    }

    // #326: Gemini's own failure notice under a completed footer ("Can't reach Gemini." beside an
    // empty reply) ends the turn the way an error banner does. Without this the driver waited out
    // its whole timeout on a turn that was already over. Either way the pre-retry probe, not this
    // driver, proves the finished turn and records it.
    let failureShown = null;
    if (snap.bannerText && GEMINI_ERROR_RE.test(snap.bannerText)) {
      failureShown = `Gemini error banner observed after generation stopped: ${snap.bannerText}`;
    } else if (snap.footerComplete && snap.failureNotice) {
      failureShown = `Gemini failure notice shown after generation stopped: ${snap.failureNotice}`;
    }
    if (
      committed &&
      !snap.pending &&
      !snap.stopBtn &&
      !snap.busy &&
      snap.contentLen === 0 &&
      failureShown
    ) {
      failureTicks += 1;
      if (failureTicks >= 2) throw new Error(failureShown);
    } else {
      failureTicks = 0;
    }

    if (!committed && Date.now() >= commitDeadline) {
      metaState.status = 'error';
      metaState.browser.runtime.tabUrl = snap.href;
      metaState.error = {
        message: 'Gemini prompt commit timed out before reaching a conversation.',
        details: {
          code: 'prompt-commit-timeout',
          runtime: { ...metaState.browser.runtime },
          commitProbe: {
            inConversation: Boolean(convId),
            hasNewTurn: snap.userQueries > 0,
            stopVisible: snap.stopBtn || snap.pending,
            assistantVisible: snap.responseCount > 0,
            editorLength: snap.editorLen,
          },
        },
      };
      writeSessionMeta(slug, metaState);
      const err = new Error(metaState.error.message);
      err.exitCode = 1;
      throw err;
    }

    const doneNow =
      snap.responseCount > 0 &&
      snap.contentLen > 0 &&
      !snap.pending &&
      !snap.stopBtn &&
      !snap.busy &&
      (snap.footerComplete || snap.copyBtn);

    if (doneNow) {
      settledStableTicks += 1;
      if (settledStableTicks >= 2 || snap.footerComplete) {
        const markdown = await cdp.evaluate(EXTRACT_MARKDOWN_EXPR);
        if (markdown && markdown.trim().length > 0) {
          return {
            markdown: markdown.trim(),
            href: snap.href,
            conversationId: convId,
            modeAria: snap.modeAria,
            tempChat,
          };
        }
      }
    } else {
      settledStableTicks = 0;
      // Under concurrent reviews, another tab can steal foreground focus and throttle
      // Angular's rAF paint loop after the server finishes streaming (stopBtn disappears
      // while message-content stays empty). Nudge the tab to front once idle to flush paint.
      if (
        committed &&
        snap.hidden &&
        !snap.pending &&
        !snap.stopBtn &&
        Date.now() - lastBringToFrontMs >= 15_000
      ) {
        lastBringToFrontMs = Date.now();
        console.error(
          '[gemini-cdp] Background tab stopped generating while hidden; calling Page.bringToFront to flush DOM paint.',
        );
        await cdp.send('Page.bringToFront').catch(() => {});
      }
    }

    const now = Date.now();
    if (now - lastHeartbeat >= 30_000) {
      const elapsed = Math.round((now - startMs) / 1000);
      console.error(
        `[gemini-cdp] generating (${elapsed}s elapsed; pending=${snap.pending}, stop=${snap.stopBtn}, responses=${snap.responseCount}, chars=${snap.contentLen})`,
      );
      lastHeartbeat = now;
    }
    await sleep(1_500);
  }

  throw new Error(`Timed out after ${timeoutSecs}s waiting for Gemini response.`);
}

async function main() {
  let opts;
  try {
    opts = parseArgs(process.argv.slice(2));
  } catch (err) {
    console.error(`gemini-cdp: ${err.message}`);
    process.exit(2);
  }

  if (opts.version) {
    process.stdout.write(`${GEMINI_CDP_VERSION}\n`);
    process.exit(0);
  }
  if (opts.help) {
    console.error(
      'usage: gemini-cdp.mjs [-m gemini-4-carbon] [--thinking high] [--authuser N] [--temp-chat] [--remote-chrome host:port] [--slug id] [--file path]... -p <prompt> --write-output <path> [--timeout 60m]',
    );
    process.exit(0);
  }

  const modelSpec = normalizeModel(opts.model);
  if (!modelSpec) {
    console.error(`gemini-cdp: unsupported Gemini model "${opts.model}" (supported: ${Object.keys(GEMINI_MODELS).join(', ')})`);
    process.exit(2);
  }
  const thinkingSpec = normalizeThinking(opts.thinking);
  if (!thinkingSpec) {
    console.error(`gemini-cdp: unsupported thinking level "${opts.thinking}" (supported: low, medium, high)`);
    process.exit(2);
  }
  const timeoutSecs = parseDurationSeconds(opts.timeoutRaw);
  if (!timeoutSecs) {
    console.error(`gemini-cdp: invalid --timeout "${opts.timeoutRaw}"`);
    process.exit(2);
  }
  const endpoint = parseHostPort(opts.remoteChrome);
  if (!endpoint) {
    console.error(`gemini-cdp: invalid --remote-chrome "${opts.remoteChrome}"`);
    process.exit(2);
  }
  const appUrl = geminiAppUrl(opts.authuser);
  const usageUrl = geminiUsageUrl(opts.authuser);
  if (!appUrl || !usageUrl) {
    console.error(`gemini-cdp: invalid --authuser "${opts.authuser}" (must be a non-negative integer)`);
    process.exit(2);
  }

  let prompt = opts.prompt;
  if (opts.promptFile) {
    prompt = fs.readFileSync(opts.promptFile, 'utf8');
  }
  if (!prompt || !prompt.trim()) {
    console.error('gemini-cdp: --prompt or --prompt-file is required');
    process.exit(2);
  }

  let filesToUpload = opts.files;
  if (opts.browserAttachments === 'never' && opts.files.length > 0) {
    const sections = opts.files.map((f) => {
      const abs = path.resolve(f);
      const body = fs.readFileSync(abs, 'utf8');
      return `\n\n--- BEGIN ATTACHED FILE: ${path.basename(abs)} ---\n${body}\n--- END ATTACHED FILE: ${path.basename(abs)} ---`;
    });
    prompt = `${prompt}${sections.join('')}`;
    filesToUpload = [];
  }

  const markerMatch = prompt.match(MARKER_RE);
  const marker = markerMatch ? markerMatch[1] : null;
  const slug = opts.slug || (marker ? `gemini-${marker.slice(-16)}` : `gemini-${Date.now()}-${process.pid}`);

  const metaState = {
    id: slug,
    status: 'running',
    provider: 'gemini',
    options: { prompt, model: modelSpec.key, thinking: thinkingSpec.key },
    browser: {
      runtime: {
        promptSubmitted: false,
        conversationId: null,
        tabUrl: null,
      },
    },
  };
  writeSessionMeta(slug, metaState);
  console.log(`Session: ${slug}`);

  const baseUrl = `http://${endpoint.host}:${endpoint.port}`;
  let target = null;
  let cdp = null;
  let submitted = false;
  let shuttingDown = false;

  const handleSignal = (sig, code) => {
    if (shuttingDown) return;
    shuttingDown = true;
    console.error(`[gemini-cdp] Received ${sig}; cleaning up (submitted=${submitted})...`);
    metaState.status = 'error';
    if (!metaState.error) {
      metaState.error = {
        message: `Interrupted by ${sig}`,
        details: { code: 'interrupted', runtime: { ...metaState.browser.runtime } },
      };
    }
    writeSessionMeta(slug, metaState);
    cdp?.close();
    const finish = () => process.exit(code);
    // Close only unsubmitted tabs so in-flight reviews remain harvestable via --harvest.
    if (!submitted && target?.id) {
      const tid = target.id;
      target = null;
      closeTab(baseUrl, tid).finally(finish);
      setTimeout(finish, 3_000).unref();
    } else {
      finish();
    }
  };
  process.on('SIGTERM', () => handleSignal('SIGTERM', 143));
  process.on('SIGINT', () => handleSignal('SIGINT', 130));

  try {
    const ver = await fetchJson(`${baseUrl}/json/version`, {}, 10_000);
    if (!ver.ok) throw new Error(`Chrome CDP not reachable at ${baseUrl} (HTTP ${ver.status})`);

    const initialUrl = opts.checkUsage ? usageUrl : appUrl;
    target = await openTab(baseUrl, initialUrl);
    cdp = new CdpSession(target.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');

    let usageRendered = null;
    if (opts.checkUsage) {
      const usage = await checkUsagePreflight(cdp, usageUrl, true, opts.authuser);
      usageRendered = usage.rendered !== false;
      if (usage.exhausted) {
        recordThrottleCooldown('gemini-usage-exhausted');
        metaState.status = 'error';
        metaState.error = {
          message: `Gemini usage limit exhausted (5h=${usage.fiveHourPct ?? '?'}%, weekly=${usage.weeklyPct ?? '?'}%)`,
          details: { code: 'usage-limit-exhausted', runtime: { ...metaState.browser.runtime } },
        };
        writeSessionMeta(slug, metaState);
        console.error(`[gemini-cdp] ${metaState.error.message}`);
        await closeTab(baseUrl, target.id);
        target = null;
        process.exit(5);
      }
      await cdp.send('Page.navigate', { url: appUrl });
    }

    try {
      await waitForComposer(cdp, Date.now() + COMPOSER_WAIT_MS, opts.authuser);
    } catch (err) {
      // #1489: two different gemini.google.com pages failed to render in one attempt. That is the
      // provider or this browser, not this review, so every queued round would fail the same way:
      // start the shared cooldown and let the engine defer instead of retrying.
      if (err?.detailCode === 'composer-timeout' && usageRendered === false) {
        err.exitCode = EXIT_GEMINI_UNAVAILABLE;
        err.detailCode = 'gemini-unavailable';
        err.message = 'Gemini pages are not rendering: neither the usage counters nor the composer appeared. Cooldown started; the queue is deferred.';
      }
      throw err;
    }
    if (opts.tempChat) {
      await enableTempChat(cdp);
    }
    await selectModelAndThinking(cdp, modelSpec, thinkingSpec);
    await attachFiles(cdp, filesToUpload, ver.value?.['File-Path-Style'] || '');

    await insertAndSubmitPrompt(cdp, prompt, () => {
      submitted = true;
      metaState.browser.runtime.promptSubmitted = true;
      writeSessionMeta(slug, metaState);
    });

    const result = await waitForCommitAndResponse(cdp, {
      timeoutSecs,
      tempChat: opts.tempChat,
      marker,
      slug,
      metaState,
    });

    if (opts.writeOutput) {
      writeAtomic(opts.writeOutput, `${result.markdown}\n`);
    } else {
      process.stdout.write(`${result.markdown}\n`);
    }

    metaState.status = 'completed';
    metaState.browser.runtime.tabUrl = result.href;
    metaState.browser.runtime.conversationId = result.conversationId;
    writeSessionMeta(slug, metaState);
    console.error(`[gemini-cdp] Completed (${result.markdown.length} chars, url=${result.href}).`);

    if (opts.closeTab || opts.tempChat) {
      await closeTab(baseUrl, target.id);
      target = null;
    }
    cdp.close();
    process.exit(0);
  } catch (err) {
    const exitCode = Number.isInteger(err?.exitCode) ? err.exitCode : 1;
    metaState.status = 'error';
    if (!metaState.error) {
      metaState.error = {
        message: err?.message || String(err),
        details: {
          ...(typeof err?.detailCode === 'string' ? { code: err.detailCode } : {}),
          ...(err?.page && typeof err.page === 'object' ? { page: err.page } : {}),
          runtime: { ...metaState.browser.runtime },
        },
      };
    }
    // #1489: a provider-wide failure before Send pauses the whole queue, not just this round.
    if (!submitted && (exitCode === EXIT_GEMINI_UNAVAILABLE || exitCode === EXIT_SIGNED_OUT)) {
      if (err.detailCode === 'unusual-traffic') recordThrottleCooldown('gemini-unusual-traffic');
      else recordThrottleCooldown(exitCode === EXIT_SIGNED_OUT ? 'gemini-signed-out' : 'gemini-unavailable');
    }
    writeSessionMeta(slug, metaState);
    console.error(`[gemini-cdp] ERROR: ${err?.message || err}`);
    cdp?.close();
    // Only close the tab automatically if Send was never dispatched (keeps in-flight runs harvestable!).
    if (!submitted && target?.id) {
      await closeTab(baseUrl, target.id);
    }
    process.exit(exitCode);
  }
}

const isEntrypoint = (() => {
  try {
    return path.resolve(process.argv[1] || '') === path.resolve(new URL(import.meta.url).pathname);
  } catch {
    return false;
  }
})();

if (isEntrypoint) {
  main();
}
