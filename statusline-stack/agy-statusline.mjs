#!/usr/bin/env node
/**
 * Antigravity CLI (agy) statusLine adapter for statusline-stack/local-statusline.mjs.
 *
 * Reads agy's statusLine JSON payload from stdin, translates it into
 * local-statusline.mjs's schema (payload-only — never spawns `agy usage` and
 * disables HoV Router localhost provenance probing), and prints the rendered
 * HUD. Silent exit 0 on any failure so agy's 30-failure circuit breaker never
 * trips.
 */
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const MAX_STDIN = 1024 * 1024;
const SHORT_BUCKET_RE = /5h|hour|short|burst|session|daily/i;
const WEEKLY_BUCKET_RE = /7d|week/i;

const num = (v) => typeof v === 'number' && Number.isFinite(v);

function stripEffortSuffix(displayName, effort) {
  if (!displayName || !effort) return displayName;
  const escaped = effort.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return displayName.replace(new RegExp(`\\s*\\(${escaped}\\)$`, 'i'), '').trim();
}

function translateQuota(quota, nowMs = Date.now()) {
  if (!quota || typeof quota !== 'object' || Array.isArray(quota)) return {};
  const out = {};
  const consider = (slot, entry) => {
    if (!out[slot] || entry.used_percentage > out[slot].used_percentage) {
      out[slot] = entry;
    }
  };

  for (const [bucketId, info] of Object.entries(quota)) {
    if (!info || typeof info !== 'object' || info.disabled === true) continue;
    if (!num(info.remaining_fraction)) continue;
    const used = Math.max(0, Math.min(100, (1 - info.remaining_fraction) * 100));
    let resetsAt = null;
    if (typeof info.reset_time === 'string' && info.reset_time) {
      const parsed = Date.parse(info.reset_time);
      if (Number.isFinite(parsed)) resetsAt = Math.floor(parsed / 1000);
    } else if (num(info.reset_in_seconds) && info.reset_in_seconds > 0) {
      resetsAt = Math.floor(nowMs / 1000 + info.reset_in_seconds);
    }
    const entry = resetsAt != null ? { used_percentage: used, resets_at: resetsAt } : { used_percentage: used };

    if (SHORT_BUCKET_RE.test(bucketId)) {
      consider('five_hour', entry);
    } else if (WEEKLY_BUCKET_RE.test(bucketId)) {
      consider('seven_day', entry);
    } else if (num(info.reset_in_seconds) && info.reset_in_seconds <= 21600) {
      consider('five_hour', entry);
    } else {
      consider('seven_day', entry);
    }
  }
  return out;
}

export function translate(agy, nowMs = Date.now()) {
  if (!agy || typeof agy !== 'object' || Array.isArray(agy)) return null;

  const sessionId = typeof agy.session_id === 'string' && agy.session_id
    ? agy.session_id
    : (typeof agy.conversation_id === 'string' ? agy.conversation_id : '');
  const cwd = typeof agy.cwd === 'string' && agy.cwd
    ? agy.cwd
    : (typeof agy.workspace?.current_dir === 'string' && agy.workspace.current_dir
      ? agy.workspace.current_dir
      : (typeof agy.workspace?.project_dir === 'string' ? agy.workspace.project_dir : ''));

  const out = {
    cwd,
    session_id: sessionId,
    // Omit transcript_path: agy's transcript.jsonl uses agy step records, not
    // Claude Code assistant/pr-link/compact_boundary JSONL, so skipping it
    // avoids scanning up to 1 MiB on every 300ms refresh.
    transcript_path: '',
  };

  if (typeof agy.conversation_title === 'string' && agy.conversation_title.trim()) {
    out.session_name = agy.conversation_title;
  }
  if (agy.workspace && typeof agy.workspace === 'object' && !Array.isArray(agy.workspace)) {
    out.workspace = agy.workspace;
  }

  if (agy.model && typeof agy.model === 'object' && !Array.isArray(agy.model)) {
    const effort = typeof agy.model.effort === 'string' ? agy.model.effort.trim() : '';
    const rawDisplay = typeof agy.model.display_name === 'string' && agy.model.display_name.trim()
      ? agy.model.display_name.trim()
      : (typeof agy.model.id === 'string' ? agy.model.id.trim() : '');
    const displayName = stripEffortSuffix(rawDisplay, effort);
    out.model = {
      id: typeof agy.model.id === 'string' ? agy.model.id : displayName,
      display_name: displayName,
    };
    if (effort) out.effort = { level: effort };
  }

  if (agy.context_window && typeof agy.context_window === 'object' && !Array.isArray(agy.context_window)) {
    out.context_window = agy.context_window;
  }

  if (agy.cost && typeof agy.cost === 'object' && num(agy.cost.total_usd)) {
    out.cost = { total_cost_usd: agy.cost.total_usd };
  }

  const rateLimits = translateQuota(agy.quota, nowMs);
  if (Object.keys(rateLimits).length > 0) {
    out.rate_limits = rateLimits;
  }

  return out;
}

function render(raw) {
  let parsed;
  try { parsed = JSON.parse(raw); } catch { return ''; }
  const translated = translate(parsed);
  if (!translated) return '';

  const here = path.dirname(fileURLToPath(import.meta.url));
  const renderer = path.join(here, 'local-statusline.mjs');
  const env = {
    ...process.env,
    // Non-HTTP scheme tells local-statusline.mjs servingAccount() to return null
    // immediately without spawning curl against localhost:8788.
    ANTHROPIC_BASE_URL: 'disabled',
  };
  if (Number.isInteger(parsed.terminal_width) && parsed.terminal_width >= 40) {
    env.COLUMNS = String(parsed.terminal_width);
  }

  const res = spawnSync(process.execPath, [renderer], {
    input: JSON.stringify(translated),
    encoding: 'utf8',
    timeout: 3500,
    env,
    stdio: ['pipe', 'pipe', 'ignore'],
  });
  if (res.error || res.status !== 0) return '';
  return res.stdout || '';
}

function isMain() {
  if (!process.argv[1]) return false;
  try {
    return fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMain()) {
  let buf = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    if (buf.length < MAX_STDIN) buf += chunk.slice(0, MAX_STDIN - buf.length);
  });
  process.stdin.on('end', () => {
    try {
      const out = render(buf);
      if (out) process.stdout.write(out);
    } catch { /* silent */ }
    process.exit(0);
  });
}
