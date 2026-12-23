#!/usr/bin/env node
/**
 * Antigravity CLI (agy) dynamic terminal window/pane title formatter.
 *
 * Reads agy's title JSON payload from stdin (same schema as statusLine) and
 * writes a single plain-text line to stdout:
 *
 *   ✦ agy · <repo> · <state>[ · <model>][ · <topic>]
 *
 * Readable in any terminal emulator and parsed losslessly by
 * windows/wezterm.lua (`parse_agy_title`) to drive tab badges, compact tab
 * titles, and right-status agent counters.
 *
 * Zero external dependencies; silent exit 0 on malformed or empty input.
 */
import fs from 'node:fs';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const MAX_STDIN = 1024 * 1024;
const MAX_TOPIC_LEN = 36;
const SEP = ' · ';

function cleanSegment(value) {
  if (typeof value !== 'string') return '';
  return value
    .replace(/[\x00-\x1f\x7f]/g, ' ')
    .replace(/\u00b7/g, '-')
    .replace(/\s+/g, ' ')
    .trim();
}

function truncate(text, maxLen) {
  const chars = [...text];
  if (chars.length <= maxLen) return text;
  if (maxLen <= 1) return '…';
  return `${chars.slice(0, maxLen - 1).join('').trimEnd()}…`;
}

function stripEffortSuffix(displayName, effort) {
  if (!displayName || !effort) return displayName;
  const escaped = effort.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return displayName.replace(new RegExp(`\\s*\\(${escaped}\\)$`, 'i'), '').trim();
}

function extractRepo(payload, homeDir) {
  const rawDir =
    (typeof payload.workspace?.current_dir === 'string' && payload.workspace.current_dir) ||
    (typeof payload.workspace?.project_dir === 'string' && payload.workspace.project_dir) ||
    (typeof payload.cwd === 'string' && payload.cwd) ||
    '';

  const normalized = rawDir.replace(/\\/g, '/').replace(/\/+$/, '');
  if (!normalized) return 'agy';

  const normHome = typeof homeDir === 'string' ? homeDir.replace(/\\/g, '/').replace(/\/+$/, '') : '';
  if (normHome && normalized === normHome) return '~';

  const base = normalized.split('/').pop() || '';
  return cleanSegment(base) || 'agy';
}

function resolveState(payload) {
  const raw = typeof payload.agent_state === 'string' ? payload.agent_state.trim().toLowerCase() : '';
  const pending = payload.tool_confirmation_pending === true;
  const runningSubagent =
    Array.isArray(payload.subagents) &&
    payload.subagents.some((s) => s && typeof s === 'object' && s.status === 'running');

  if (raw === 'error') return 'error';
  if (pending || raw === 'reviewing' || raw === 'authenticating') return 'waiting';
  if (raw === 'working' || raw === 'tool_use' || raw === 'initializing' || runningSubagent) {
    return 'working';
  }
  return 'idle';
}

function formatModel(model) {
  if (!model || typeof model !== 'object' || Array.isArray(model)) return '';
  const effort = typeof model.effort === 'string' ? model.effort.trim() : '';
  const rawDisplay =
    (typeof model.display_name === 'string' && model.display_name.trim()) ||
    (typeof model.id === 'string' && model.id.trim()) ||
    '';
  return cleanSegment(stripEffortSuffix(rawDisplay, effort));
}

function formatTopic(payload) {
  const modeRaw = typeof payload.cycle_mode === 'string' ? payload.cycle_mode.trim().toLowerCase() : '';
  let mode = '';
  if (modeRaw === 'plan') mode = 'plan';
  else if (modeRaw === 'accept-edits') mode = 'edits';

  const conv = truncate(cleanSegment(payload.conversation_title || ''), MAX_TOPIC_LEN);
  if (mode && conv) return `[${mode}] ${conv}`;
  return mode || conv;
}

export function formatTitle(payload, env = process.env) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return '';
  const homeDir = (env && typeof env.HOME === 'string' && env.HOME) || os.homedir();
  const repo = extractRepo(payload, homeDir);
  const state = resolveState(payload);
  const model = formatModel(payload.model);
  const topic = formatTopic(payload);

  const parts = ['✦ agy', repo, state];
  if (model) {
    parts.push(model);
    if (topic) parts.push(topic);
  } else if (topic) {
    parts.push('-');
    parts.push(topic);
  }

  return parts.join(SEP);
}

export function renderTitle(raw) {
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return '';
  }
  return formatTitle(parsed);
}

function isMain() {
  if (process.argv[0] === 'scriptc' || !process.argv[1]) return false;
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
      const out = renderTitle(buf);
      if (out) process.stdout.write(`${out}\n`);
    } catch { /* silent */ }
    process.exit(0);
  });
}
