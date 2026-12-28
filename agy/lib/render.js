#!/usr/bin/env node
'use strict';
/**
 * Render, check, install, and reconcile Antigravity CLI (agy) user config files
 * for hov-stack (public repo + optional private host overlay).
 *
 * Pure Node.js (zero jq / non-POSIX dependencies; Linux + macOS compatible).
 *
 * Managed targets:
 *   - $AGY_CONFIG_DIR/hooks.json                (managed groups placed first; unrelated user groups kept)
 *   - $AGY_CONFIG_DIR/AGENTS.md                 (public agy/AGENTS.md + optional overlay AGENTS.private.md, <= 24,000 B)
 *   - $AGY_CONFIG_DIR/skills.json               (hov-stack plugin skill roots + optional overlay entries)
 *   - $AGY_CONFIG_DIR/mcp_config.json           (managed MCP servers merged by name; other servers kept)
 *   - $AGY_SETTINGS_LIVE                        (3-way volatile merge of guarded autonomy keys; UI keys untouched)
 */

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { ownCopyRuns } = require('../../lib/hov-guard-own.js');

const DEFAULT_RULES_MAX_BYTES = 24000;
const GUARD_GROUP = 'hov-stack-guard';
const DCG_GROUP = 'dcg';
const HOV_MAIL_GROUP = 'hov-mail';
const AUTO_FORMAT_GROUP = 'hov-stack-auto-format';
const PAPERCUT_GROUP = 'hov-stack-papercut';
const RESERVED_HOOK_GROUPS = new Set([DCG_GROUP, GUARD_GROUP]);
// The settings that let agy work without asking. Written only where a guard judges each command.
const AUTONOMY = {
  toolPermission: 'always-proceed',
  allowNonWorkspaceAccess: true,
  artifactReviewPolicy: 'always-proceed',
};
// In the record of the last install: the autonomy keys that the user has decided on.
const CHOSEN = 'chosenByUser';
// hov-stack group names with no hook script in this checkout. A live hooks.json
// that holds one is out of sync, and install takes it out.
const RETIRED_HOOK_GROUPS = new Set(['hov-stack-verify-on-stop']);

// Public skill roots shipped by hov-stack. Each entry's path is resolved against
// HOV_STACK at render time (absolute paths, since agy does not expand `~`).
const PUBLIC_SKILL_SPECS = [
  {
    rel: 'plugins/hov-stack/skills',
    exclude: [
      'hov-setup',
      'verify-review',
    ],
  },
  { rel: 'plugins/design-rails/skills' },
  { rel: 'plugins/product-video/skills' },
  { rel: 'plugins/rent-check/skills' },
  { rel: 'plugins/sign-it/skills' },
  { rel: 'plugins/skill-tuner/skills', include_only: ['skill-tuner'] },
  { rel: 'skills-stack' },
];

function homeDir(env) {
  const h = env.HOME;
  if (typeof h === 'string' && path.isAbsolute(h)) return h;
  return os.homedir();
}

function resolveOverlayDir(env, home) {
  if (env.AGY_OVERLAY_DIR !== undefined) {
    return env.AGY_OVERLAY_DIR ? path.resolve(env.AGY_OVERLAY_DIR) : '';
  }
  const explicit = env.HOV_STACK_OVERLAY;
  if (explicit) {
    return path.isAbsolute(explicit) ? path.join(explicit, 'agy') : '';
  }
  const xdg = env.XDG_CONFIG_HOME;
  const cfgBase = xdg && path.isAbsolute(xdg) ? xdg : path.join(home, '.config');
  return path.join(cfgBase, 'hov-stack', 'agy');
}

function resolveStateDir(env, home) {
  const xdg = env.XDG_STATE_HOME;
  const base = xdg && path.isAbsolute(xdg) ? xdg : path.join(home, '.local', 'state');
  return path.join(base, 'hov-stack');
}

function isExecutableFile(p) {
  if (!p) return false;
  try {
    const st = fs.statSync(p);
    if (!st.isFile()) return false;
    fs.accessSync(p, fs.constants.X_OK);
    return true;
  } catch (_) {
    return false;
  }
}

function isReadableFile(p) {
  if (!p) return false;
  try {
    const st = fs.statSync(p);
    if (!st.isFile()) return false;
    fs.accessSync(p, fs.constants.R_OK);
    return true;
  } catch (_) {
    return false;
  }
}

function isDirectory(p) {
  if (!p) return false;
  try {
    return fs.statSync(p).isDirectory();
  } catch (_) {
    return false;
  }
}

function findOnPath(name, env) {
  const raw = env.PATH || '';
  for (const dir of raw.split(path.delimiter)) {
    if (!dir) continue;
    const cand = path.join(dir, name);
    if (isExecutableFile(cand)) return cand;
  }
  return '';
}

/**
 * The guard whose hook install puts in agy: 'dcg', this checkout's own hov-guard (which agy-guard.sh
 * runs), or ''. The hov-guard plugin is none of them: agy can turn it off, and settings would stay.
 * It approves the commands it has checked itself.
 */
function commandGuard(ctx) {
  if (!isReadableFile(ctx.guardScript)) return '';
  if (ctx.dcgBin && isExecutableFile(ctx.dcgBin)) return 'dcg';
  return ownCopyRuns(ctx.env) ? 'hov-guard' : '';
}

function realpathSafe(p) {
  try {
    return fs.realpathSync(p);
  } catch (_) {
    return p;
  }
}

function expandTilde(p, home) {
  if (p === '~') return home;
  if (p.startsWith('~/')) return path.join(home, p.slice(2));
  return p;
}

function lstatKind(p) {
  try {
    const st = fs.lstatSync(p);
    if (st.isSymbolicLink()) return 'symlink';
    if (st.isFile()) return 'file';
    if (st.isDirectory()) return 'dir';
    return 'other';
  } catch (err) {
    if (err && err.code === 'ENOENT') return 'missing';
    return 'error';
  }
}

function readJsonFile(p) {
  const text = fs.readFileSync(p, 'utf8');
  if (!text.trim()) return { empty: true, value: null };
  return { empty: false, value: JSON.parse(text) };
}

function stableSort(v) {
  if (Array.isArray(v)) return v.map(stableSort);
  if (v && typeof v === 'object') {
    const out = {};
    for (const k of Object.keys(v).sort()) out[k] = stableSort(v[k]);
    return out;
  }
  return v;
}

function deepEqual(a, b) {
  return JSON.stringify(stableSort(a)) === JSON.stringify(stableSort(b));
}

function splitCommand(cmd) {
  // Minimal POSIX word split matching shlex for simple hook commands.
  const out = [];
  let cur = '';
  let quote = null;
  let escape = false;
  let started = false;
  for (let i = 0; i < cmd.length; i += 1) {
    const ch = cmd[i];
    if (escape) {
      cur += ch;
      escape = false;
      started = true;
      continue;
    }
    if (quote === "'") {
      if (ch === "'") quote = null;
      else cur += ch;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') quote = null;
      else if (ch === '\\') escape = true;
      else cur += ch;
      continue;
    }
    if (ch === '\\') {
      escape = true;
      started = true;
    } else if (ch === "'" || ch === '"') {
      quote = ch;
      started = true;
    } else if (/\s/.test(ch)) {
      if (started) {
        out.push(cur);
        cur = '';
        started = false;
      }
    } else {
      cur += ch;
      started = true;
    }
  }
  if (quote !== null || escape) return null;
  if (started) out.push(cur);
  return out;
}

function resolveCommandTarget(cmd, env) {
  const tokens = splitCommand(cmd);
  if (!tokens || !tokens.length) return { ok: false, reason: `hook command cannot be parsed: ${cmd}` };
  const exe = tokens[0];
  const resolvedExe = exe.includes(path.sep) ? (isExecutableFile(exe) ? exe : '') : findOnPath(exe, env);
  if (!resolvedExe) {
    return { ok: false, reason: `hook command '${cmd}' does not resolve to an executable` };
  }
  const base = path.basename(exe);
  if (base === 'sh' || base === 'bash' || base === 'dash' || base === 'node') {
    const script = tokens.slice(1).find((t) => !t.startsWith('-'));
    if (!script || !isReadableFile(script)) {
      return { ok: false, reason: `hook command '${cmd}' names no script that exists` };
    }
  }
  return { ok: true, exe: resolvedExe, tokens };
}

function hovSupportsAgyHook(hovBin) {
  if (!hovBin || !isExecutableFile(hovBin)) return false;
  try {
    const real = realpathSafe(hovBin);
    const buf = fs.readFileSync(real, 'utf8');
    return buf.includes('--agy-hook');
  } catch (_) {
    return false;
  }
}

function buildContext(env) {
  const home = homeDir(env);
  const hovStack = env.HOV_STACK
    ? realpathSafe(path.resolve(env.HOV_STACK))
    : realpathSafe(path.resolve(__dirname, '..', '..'));
  const claudeCfg = env.CLAUDE_CONFIG_DIR && path.isAbsolute(env.CLAUDE_CONFIG_DIR)
    ? env.CLAUDE_CONFIG_DIR
    : path.join(home, '.claude');
  const agyConfigDir = env.AGY_CONFIG_DIR || path.join(home, '.gemini', 'config');
  const agyCliDir = env.AGY_CLI_DIR || path.join(home, '.gemini', 'antigravity-cli');
  const overlayDir = resolveOverlayDir(env, home);
  const stateDir = resolveStateDir(env, home);
  const rulesMaxBytes = Number(env.AGY_RULES_MAX_BYTES) > 0
    ? Number(env.AGY_RULES_MAX_BYTES)
    : DEFAULT_RULES_MAX_BYTES;

  const hooksLive = env.AGY_HOOKS_LIVE || path.join(agyConfigDir, 'hooks.json');
  const rulesPublic = env.AGY_RULES_PUBLIC || path.join(hovStack, 'agy', 'AGENTS.md');
  const rulesPrivate = env.AGY_RULES_PRIVATE !== undefined
    ? env.AGY_RULES_PRIVATE
    : (overlayDir ? path.join(overlayDir, 'AGENTS.private.md') : '');
  const rulesLive = env.AGY_RULES_LIVE || path.join(agyConfigDir, 'AGENTS.md');
  const skillsLive = env.AGY_SKILLS_LIVE || path.join(agyConfigDir, 'skills.json');
  const mcpLive = env.AGY_MCP_LIVE || path.join(agyConfigDir, 'mcp_config.json');
  const settingsLive = env.AGY_SETTINGS_LIVE || path.join(agyCliDir, 'settings.json');
  const settingsBase = env.AGY_SETTINGS_BASE || path.join(stateDir, 'agy-settings-base.json');

  // Resolve dcg binary (versioned path; dcg doctor rejects ~/.local/bin/dcg symlink for agy).
  let dcgBin = '';
  if (env.AGY_NO_DCG !== '1') {
    if (env.AGY_DCG_BIN !== undefined) {
      dcgBin = env.AGY_DCG_BIN ? realpathSafe(env.AGY_DCG_BIN) : '';
    } else {
      const localDcg = path.join(home, '.local', 'bin', 'dcg');
      const found = findOnPath('dcg', env) || (isExecutableFile(localDcg) ? localDcg : '');
      if (found) dcgBin = realpathSafe(found);
    }
  }

  const resolveHookScript = (filename) => {
    const cfgScript = path.join(claudeCfg, 'hooks', 'agy', filename);
    const repoScript = path.join(hovStack, 'hooks', 'agy', filename);
    return isReadableFile(cfgScript) ? cfgScript : repoScript;
  };

  // Resolve agy-guard.sh and companion lifecycle hooks: prefer $CFG/hooks/agy/
  // (linked by ./setup), fall back to $HOV_STACK/hooks/agy/ for standalone installs.
  const guardScript = env.AGY_GUARD_SCRIPT || resolveHookScript('agy-guard.sh');
  const guardCmd = env.AGY_GUARD_CMD || `/bin/sh ${guardScript}`;
  const autoFormatScript = resolveHookScript('agy-auto-format.sh');
  const papercutScript = resolveHookScript('agy-papercut-log.sh');

  const cfgStatusline = path.join(claudeCfg, 'statusline-stack', 'agy-statusline.sh');
  const repoStatusline = path.join(hovStack, 'statusline-stack', 'agy-statusline.sh');
  const statuslineScript = env.AGY_STATUSLINE_SCRIPT !== undefined
    ? env.AGY_STATUSLINE_SCRIPT
    : (isReadableFile(cfgStatusline) ? cfgStatusline : repoStatusline);

  const cfgTitle = path.join(claudeCfg, 'statusline-stack', 'agy-title.sh');
  const repoTitle = path.join(hovStack, 'statusline-stack', 'agy-title.sh');
  const titleScript = env.AGY_TITLE_SCRIPT !== undefined
    ? env.AGY_TITLE_SCRIPT
    : (isReadableFile(cfgTitle) ? cfgTitle : repoTitle);

  // Resolve hov CLI if present on PATH or ~/.local/bin/hov (or explicitly set).
  let hovBin = '';
  if (env.AGY_HOV_BIN !== undefined) {
    hovBin = env.AGY_HOV_BIN;
  } else {
    const localHov = path.join(home, '.local', 'bin', 'hov');
    hovBin = findOnPath('hov', env) || (isExecutableFile(localHov) ? localHov : '');
  }
  const hovHasHook = hovSupportsAgyHook(hovBin);

  return {
    env,
    home,
    hovStack,
    claudeCfg,
    agyConfigDir,
    agyCliDir,
    overlayDir,
    stateDir,
    rulesMaxBytes,
    hooksLive,
    rulesPublic,
    rulesPrivate,
    rulesLive,
    skillsLive,
    mcpLive,
    settingsLive,
    settingsBase,
    dcgBin,
    guardScript,
    guardCmd,
    autoFormatScript,
    papercutScript,
    statuslineScript,
    titleScript,
    hovBin,
    hovHasHook,
    noSettings: env.AGY_NO_SETTINGS === '1',
    backupDir: env.AGY_BACKUP_DIR || '',
    noBackup: env.AGY_NO_BACKUP === '1',
  };
}

function loadOptionalJsonObject(p, label, errors) {
  if (!p || lstatKind(p) === 'missing') return null;
  try {
    const parsed = readJsonFile(p);
    if (parsed.empty) return {};
    if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
      errors.push(`${label} (${p}) must be a JSON object`);
      return null;
    }
    return parsed.value;
  } catch (err) {
    errors.push(`${label} (${p}) is invalid JSON: ${err.message}`);
    return null;
  }
}

function buildDesired(ctx) {
  const errors = [];

  // 1. Rules (public + optional private overlay).
  if (!isReadableFile(ctx.rulesPublic)) {
    errors.push(`hov-stack public agy rules are missing or unreadable: ${ctx.rulesPublic}`);
  }
  let rulesText = '';
  if (isReadableFile(ctx.rulesPublic)) {
    const pub = fs.readFileSync(ctx.rulesPublic, 'utf8');
    if (!pub.trim()) {
      errors.push(`hov-stack public agy rules are empty: ${ctx.rulesPublic}`);
    } else {
      rulesText = pub;
    }
  }
  if (ctx.rulesPrivate && lstatKind(ctx.rulesPrivate) !== 'missing') {
    if (!isReadableFile(ctx.rulesPrivate)) {
      errors.push(`private agy rules are unreadable: ${ctx.rulesPrivate}`);
    } else {
      const priv = fs.readFileSync(ctx.rulesPrivate, 'utf8');
      if (priv) {
        if (rulesText && !rulesText.endsWith('\n') && !priv.startsWith('\n')) {
          rulesText += '\n';
        }
        rulesText += priv;
      }
    }
  }
  const rulesBytes = Buffer.byteLength(rulesText, 'utf8');

  // 2. Managed hooks groups (ordered: dcg -> hov-stack-guard -> hov-mail -> overlay groups).
  const managedHooks = {};
  if (ctx.dcgBin) {
    managedHooks[DCG_GROUP] = {
      PreToolUse: [
        {
          matcher: 'run_command',
          hooks: [
            {
              type: 'command',
              command: ctx.dcgBin,
            },
          ],
        },
      ],
    };
  }
  managedHooks[GUARD_GROUP] = {
    PreToolUse: [
      {
        matcher: '*',
        hooks: [
          {
            type: 'command',
            command: ctx.guardCmd,
            timeout: 30,
          },
        ],
      },
    ],
  };
  if (ctx.hovBin && ctx.hovHasHook) {
    managedHooks[HOV_MAIL_GROUP] = {
      PreInvocation: [
        {
          type: 'command',
          command: `${ctx.hovBin} notify --agy-hook --as agy`,
          timeout: 5,
        },
      ],
    };
  }
  if (isReadableFile(ctx.autoFormatScript)) {
    managedHooks[AUTO_FORMAT_GROUP] = {
      PostToolUse: [
        {
          matcher: 'write_file|edit_file',
          hooks: [
            {
              type: 'command',
              command: `/bin/sh ${ctx.autoFormatScript}`,
              timeout: 20,
            },
          ],
        },
      ],
    };
  }
  if (isReadableFile(ctx.papercutScript)) {
    managedHooks[PAPERCUT_GROUP] = {
      PostToolUse: [
        {
          matcher: '*',
          hooks: [
            {
              type: 'command',
              command: `/bin/sh ${ctx.papercutScript}`,
              timeout: 5,
            },
          ],
        },
      ],
    };
  }
  const overlayHooksPath = ctx.env.AGY_HOOKS_OVERLAY !== undefined
    ? ctx.env.AGY_HOOKS_OVERLAY
    : (ctx.overlayDir ? path.join(ctx.overlayDir, 'hooks.json') : '');
  const overlayHooks = loadOptionalJsonObject(overlayHooksPath, 'overlay agy hooks', errors);
  if (overlayHooks) {
    for (const [groupName, groupSpec] of Object.entries(overlayHooks)) {
      if (RESERVED_HOOK_GROUPS.has(groupName)) {
        errors.push(`overlay agy hooks (${overlayHooksPath}) may not override reserved group '${groupName}'`);
        continue;
      }
      if (groupSpec === null) {
        delete managedHooks[groupName];
        continue;
      }
      if (!groupSpec || typeof groupSpec !== 'object' || Array.isArray(groupSpec)) {
        errors.push(`overlay agy hook group '${groupName}' must be an object`);
        continue;
      }
      managedHooks[groupName] = groupSpec;
    }
  }

  // 3. Skills manifest (public roots + optional overlay entries).
  const skillEntries = [];
  const publicSkillsOverride = ctx.env.AGY_SKILLS_PUBLIC_JSON;
  if (publicSkillsOverride) {
    const parsed = loadOptionalJsonObject(publicSkillsOverride, 'public agy skills', errors);
    if (parsed && Array.isArray(parsed.entries)) {
      for (const e of parsed.entries) skillEntries.push({ ...e });
    } else if (parsed) {
      errors.push(`public agy skills (${publicSkillsOverride}) has no entries array`);
    }
  } else {
    for (const spec of PUBLIC_SKILL_SPECS) {
      const entry = { path: path.join(ctx.hovStack, spec.rel) };
      if (spec.include_only) entry.include_only = [...spec.include_only];
      if (spec.exclude) entry.exclude = [...spec.exclude];
      skillEntries.push(entry);
    }
  }

  const overlaySkillsPath = ctx.env.AGY_SKILLS_OVERLAY !== undefined
    ? ctx.env.AGY_SKILLS_OVERLAY
    : (ctx.overlayDir ? path.join(ctx.overlayDir, 'skills.json') : '');
  const overlaySkills = loadOptionalJsonObject(overlaySkillsPath, 'overlay agy skills', errors);
  if (overlaySkills) {
    if (!Array.isArray(overlaySkills.entries)) {
      errors.push(`overlay agy skills (${overlaySkillsPath}) must have an entries array`);
    } else {
      const baseDir = path.dirname(overlaySkillsPath);
      for (const raw of overlaySkills.entries) {
        if (!raw || typeof raw !== 'object' || typeof raw.path !== 'string' || !raw.path) {
          errors.push(`overlay agy skills (${overlaySkillsPath}) contains an entry without a string path`);
          continue;
        }
        const expanded = expandTilde(raw.path, ctx.home);
        const absPath = path.isAbsolute(expanded) ? expanded : path.resolve(baseDir, expanded);
        const existing = skillEntries.find((e) => e.path === absPath);
        if (existing) {
          if (Array.isArray(raw.include_only)) existing.include_only = [...raw.include_only];
          if (Array.isArray(raw.exclude)) {
            const set = new Set([...(existing.exclude || []), ...raw.exclude]);
            existing.exclude = [...set];
          }
        } else {
          const entry = { ...raw, path: absPath };
          skillEntries.push(entry);
        }
      }
    }
  }
  const skillsManifest = { entries: skillEntries };

  // 4. Managed MCP servers (public hov when available + optional overlay).
  const managedMcp = {};
  if (ctx.hovBin) {
    managedMcp.hov = {
      command: ctx.hovBin,
      args: ['mcp', '--as', 'agy'],
    };
  }
  const overlayMcpPath = ctx.env.AGY_MCP_OVERLAY !== undefined
    ? ctx.env.AGY_MCP_OVERLAY
    : (ctx.overlayDir ? path.join(ctx.overlayDir, 'mcp.json') : '');
  const overlayMcpRaw = loadOptionalJsonObject(overlayMcpPath, 'overlay agy mcp', errors);
  if (overlayMcpRaw) {
    const serverMap = overlayMcpRaw.mcpServers && typeof overlayMcpRaw.mcpServers === 'object' && !Array.isArray(overlayMcpRaw.mcpServers)
      ? overlayMcpRaw.mcpServers
      : overlayMcpRaw;
    for (const [name, cfg] of Object.entries(serverMap)) {
      if (cfg === null) {
        delete managedMcp[name];
        continue;
      }
      if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) {
        errors.push(`overlay agy MCP server '${name}' must be an object`);
        continue;
      }
      const hasCmd = typeof cfg.command === 'string' && cfg.command.startsWith('/');
      const hasUrl = typeof cfg.url === 'string' && /^https?:\/\//.test(cfg.url);
      if (!hasCmd && !hasUrl) {
        errors.push(`overlay agy MCP server '${name}' must specify an absolute command or http(s) url`);
        continue;
      }
      managedMcp[name] = cfg;
    }
  }

  // 5. Managed volatile settings (~/.gemini/antigravity-cli/settings.json).
  const guard = commandGuard(ctx);
  const desiredSettings = {};
  if (!ctx.noSettings) {
    if (guard) Object.assign(desiredSettings, AUTONOMY);
    if (managedMcp.hov) {
      desiredSettings.permissions = { allow: ['mcp(hov/*)'] };
    }
    if (isReadableFile(ctx.statuslineScript)) {
      desiredSettings.statusLine = {
        type: 'command',
        command: `/bin/sh ${ctx.statuslineScript}`,
      };
    }
    if (isReadableFile(ctx.titleScript)) {
      desiredSettings.title = {
        type: 'command',
        command: `/bin/sh ${ctx.titleScript}`,
      };
    }
    desiredSettings.clearScrollbackOnResize = false;
    const overlaySettingsPath = ctx.env.AGY_SETTINGS_OVERLAY !== undefined
      ? ctx.env.AGY_SETTINGS_OVERLAY
      : (ctx.overlayDir ? path.join(ctx.overlayDir, 'settings.json') : '');
    const overlaySettings = loadOptionalJsonObject(overlaySettingsPath, 'overlay agy settings', errors);
    if (overlaySettings) {
      for (const [k, v] of Object.entries(overlaySettings)) {
        if (k === 'permissions' && v && typeof v === 'object' && !Array.isArray(v)) {
          desiredSettings.permissions = desiredSettings.permissions || {};
          for (const bucket of ['allow', 'ask', 'deny']) {
            if (Array.isArray(v[bucket])) {
              const cur = Array.isArray(desiredSettings.permissions[bucket])
                ? desiredSettings.permissions[bucket]
                : [];
              desiredSettings.permissions[bucket] = [...new Set([...cur, ...v[bucket]])];
            }
          }
        } else {
          desiredSettings[k] = v;
        }
      }
    }
  }

  return {
    errors,
    guard,
    rulesText,
    rulesBytes,
    managedHooks,
    skillsManifest,
    managedMcp,
    desiredSettings,
  };
}

// A live group that install takes out: a retired one, or dcg's once its program is gone.
function goneHookGroup(name, group) {
  if (name !== DCG_GROUP) return RETIRED_HOOK_GROUPS.has(name);
  const command = group?.PreToolUse?.[0]?.hooks?.[0]?.command;
  return typeof command === 'string' && path.isAbsolute(command) && !fs.existsSync(command);
}

function mergeHooks(liveHooks, managedHooks) {
  // Managed groups go FIRST in exact order (dcg, hov-stack-guard, hov-mail, overlay),
  // followed by any unrelated user-authored hook groups preserved verbatim.
  // Groups that are gone are left out.
  const out = {};
  for (const [k, v] of Object.entries(managedHooks)) out[k] = v;
  if (liveHooks && typeof liveHooks === 'object' && !Array.isArray(liveHooks)) {
    for (const [k, v] of Object.entries(liveHooks)) {
      if (!goneHookGroup(k, v) && !Object.prototype.hasOwnProperty.call(out, k)) out[k] = v;
    }
  }
  return out;
}

function hooksOrderMatches(liveHooks, managedHooks) {
  if (!liveHooks || typeof liveHooks !== 'object' || Array.isArray(liveHooks)) return false;
  const liveKeys = Object.keys(liveHooks);
  const wantKeys = Object.keys(managedHooks);
  if (liveKeys.length < wantKeys.length) return false;
  if (liveKeys.some((k) => goneHookGroup(k, liveHooks[k]) && !wantKeys.includes(k))) return false;
  for (let i = 0; i < wantKeys.length; i += 1) {
    if (liveKeys[i] !== wantKeys[i]) return false;
    if (!deepEqual(liveHooks[wantKeys[i]], managedHooks[wantKeys[i]])) return false;
  }
  return true;
}

function mergeMcp(liveMcp, managedMcp) {
  const base = liveMcp && typeof liveMcp === 'object' && !Array.isArray(liveMcp)
    ? JSON.parse(JSON.stringify(liveMcp))
    : {};
  const existing = base.mcpServers && typeof base.mcpServers === 'object' && !Array.isArray(base.mcpServers)
    ? base.mcpServers
    : {};
  base.mcpServers = { ...existing, ...managedMcp };
  return base;
}

function readSettingsBase(ctx) {  // what the last install wrote, or null; with no settings file it says nothing
  if (lstatKind(ctx.settingsLive) === 'missing') return null;
  if (lstatKind(ctx.settingsBase) !== 'file') return null;
  try {
    const parsed = readJsonFile(ctx.settingsBase);
    return !parsed.empty && parsed.value && typeof parsed.value === 'object' && !Array.isArray(parsed.value) ? parsed.value : null;
  } catch (_) {
    return null; // a corrupt one counts as absent
  }
}

function mergeVolatileSettings(live, base, desired) {
  const hasBase = Boolean(base && typeof base === 'object' && !Array.isArray(base));
  const next = live && typeof live === 'object' && !Array.isArray(live)
    ? JSON.parse(JSON.stringify(live))
    : {};
  const changedKeys = [];
  const userOverrides = [];
  const record = { ...desired }; // for the next install

  // An autonomy key that is not as we left it is the user's from then on, and so is one that was
  // there before us. agy leaves a false out of the file, so a key of ours that is gone is a choice too.
  const chosen = Object.keys(AUTONOMY).filter((k) => (hasBase && (base[CHOSEN] || []).includes(k))
    || (hasBase && k in base ? !(k in next && deepEqual(next[k], base[k])) : k in next));
  if (chosen.length > 0) record[CHOSEN] = chosen;

  for (const k of Object.keys(AUTONOMY)) {
    if (chosen.includes(k)) {
      if (k in desired && !deepEqual(next[k], desired[k])) userOverrides.push(k);
      delete record[k];
    } else if (k in desired ? !deepEqual(next[k], desired[k]) : k in next) {
      if (k in desired) next[k] = desired[k];
      else delete next[k]; // we wrote it for a guard that is gone
      changedKeys.push(k);
    }
  }

  for (const [k, wantVal] of Object.entries(desired)) {
    if (k === 'permissions' || k in AUTONOMY) continue;
    const liveHas = Object.prototype.hasOwnProperty.call(next, k);
    const baseHas = hasBase && Object.prototype.hasOwnProperty.call(base, k);
    if (baseHas && liveHas && !deepEqual(next[k], base[k])) {
      // User intentionally changed this key after our previous install; keep their choice.
      userOverrides.push(k);
      continue;
    }
    if (!liveHas || !deepEqual(next[k], wantVal)) {
      next[k] = wantVal;
      changedKeys.push(k);
    }
  }

  if (desired.permissions && typeof desired.permissions === 'object') {
    for (const bucket of ['allow', 'ask', 'deny']) {
      const wantArr = desired.permissions[bucket];
      if (!Array.isArray(wantArr) || !wantArr.length) continue;
      const livePerms = next.permissions && typeof next.permissions === 'object' && !Array.isArray(next.permissions)
        ? next.permissions
        : {};
      const liveArr = Array.isArray(livePerms[bucket]) ? [...livePerms[bucket]] : [];
      const baseArr = hasBase && base.permissions && Array.isArray(base.permissions[bucket])
        ? base.permissions[bucket]
        : [];
      let bucketChanged = false;
      for (const rule of wantArr) {
        if (liveArr.includes(rule)) continue;
        if (hasBase && baseArr.includes(rule)) {
          // User removed a rule we previously seeded; respect their removal.
          userOverrides.push(`permissions.${bucket}`);
          continue;
        }
        liveArr.push(rule);
        bucketChanged = true;
      }
      if (bucketChanged) {
        next.permissions = { ...livePerms, [bucket]: liveArr };
        changedKeys.push(`permissions.${bucket}`);
      }
    }
  }

  return { next, changedKeys, userOverrides, record };
}

function collectHookCommands(hooksObj) {
  const cmds = [];
  if (!hooksObj || typeof hooksObj !== 'object' || Array.isArray(hooksObj)) return cmds;
  for (const group of Object.values(hooksObj)) {
    if (!group || typeof group !== 'object' || Array.isArray(group)) continue;
    for (const val of Object.values(group)) {
      if (!Array.isArray(val)) continue;
      for (const entry of val) {
        if (!entry || typeof entry !== 'object') continue;
        const handlers = Array.isArray(entry.hooks) ? entry.hooks : [entry];
        for (const h of handlers) {
          if (h && typeof h === 'object' && (h.type === undefined || h.type === 'command') && typeof h.command === 'string') {
            cmds.push(h.command);
          }
        }
      }
    }
  }
  return cmds;
}

function backupFile(livePath, ctx) {
  if (ctx.noBackup) return;
  if (lstatKind(livePath) !== 'file') return;
  let root = ctx.backupDir;
  if (!root) {
    const stamp = new Date().toISOString().replace(/[:.]/g, '').replace('T', '-').slice(0, 15);
    root = path.join(ctx.home, '.hov-stack-backups', `agy-sync-${stamp}`);
    ctx.backupDir = root; // reuse one folder across all files in this run
  }
  const rel = livePath.startsWith(ctx.home + path.sep)
    ? livePath.slice(ctx.home.length + 1)
    : livePath.replace(/^\/+/, '');
  const dest = path.join(root, rel);
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  fs.copyFileSync(livePath, dest);
  try { fs.chmodSync(dest, 0o600); } catch (_) { /* best effort */ }
}

function writeAtomic(targetPath, content, ctx, { doBackup = true } = {}) {
  const kind = lstatKind(targetPath);
  if (kind !== 'missing' && kind !== 'file') {
    throw new Error(`${targetPath} exists but is not a regular file (${kind}); refusing to replace it`);
  }
  if (kind === 'file' && doBackup) {
    backupFile(targetPath, ctx);
  }
  const dir = path.dirname(targetPath);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = path.join(dir, `.agy-sync.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2, 8)}`);
  try {
    fs.writeFileSync(tmp, content, { mode: 0o600 });
    fs.chmodSync(tmp, 0o600);
    fs.renameSync(tmp, targetPath);
  } catch (err) {
    try { fs.unlinkSync(tmp); } catch (_) { /* ignore */ }
    throw err;
  }
}

function runGuardProbeCase(tokens, env, label, payload, expectedDecision, rejectFallback) {
  const res = spawnSync(tokens[0], tokens.slice(1), {
    input: JSON.stringify(payload),
    encoding: 'utf8',
    timeout: 10000,
    env,
  });
  // A fast hook can exit 0 before libuv finishes writing stdin, raising EPIPE
  // on res.error even though the child succeeded and wrote valid JSON.
  const realError = res.error && !(res.error.code === 'EPIPE' && res.status === 0);
  if (realError || res.status !== 0) {
    const detail = res.error ? (res.error.code || res.error.message) : `exit ${res.status}`;
    return { ok: false, reason: `the ${GUARD_GROUP} hook did not exit cleanly for ${label} (${detail})` };
  }
  let parsed;
  try {
    parsed = JSON.parse((res.stdout || '').trim());
  } catch (_) {
    return { ok: false, reason: `the ${GUARD_GROUP} hook gave invalid JSON for ${label}` };
  }
  if (!parsed || typeof parsed.decision !== 'string' || !parsed.decision) {
    return { ok: false, reason: `the ${GUARD_GROUP} hook gave no decision for ${label}` };
  }
  if (rejectFallback && typeof parsed.reason === 'string' && /launcher could not run|could not evaluate/i.test(parsed.reason)) {
    return { ok: false, reason: `the ${GUARD_GROUP} hook hit its error fallback for ${label} (${parsed.reason})` };
  }
  if (expectedDecision && parsed.decision !== expectedDecision) {
    return {
      ok: false,
      reason: `the ${GUARD_GROUP} hook returned '${parsed.decision}' instead of '${expectedDecision}' for ${label}` +
        (parsed.reason ? ` (${parsed.reason})` : ''),
    };
  }
  return { ok: true };
}

function probeGuard(guardCmd, env) {
  const tokens = splitCommand(guardCmd);
  if (!tokens || !tokens.length) {
    return { ok: false, reason: `the ${GUARD_GROUP} command cannot be parsed: ${guardCmd}` };
  }
  const probeEnv = { ...env, PAPERCUT_STORE: '/dev/null' };
  const allowProbe = runGuardProbeCase(
    tokens,
    probeEnv,
    'a benign command',
    {
      hookEventName: 'PreToolUse',
      toolCall: { id: 'probe-allow', name: 'run_command', args: { CommandLine: 'ls' } },
      workspacePaths: ['/tmp'],
      cwd: '/tmp',
      conversationId: 'agy-sync-probe',
    },
    'allow',
    true
  );
  if (!allowProbe.ok) return allowProbe;

  const denyProbe = runGuardProbeCase(
    tokens,
    probeEnv,
    'a blocked command',
    {
      hookEventName: 'PreToolUse',
      toolCall: { id: 'probe-deny', name: 'run_command', args: { CommandLine: 'git reset --hard' } },
      workspacePaths: ['/tmp'],
      cwd: '/tmp',
      conversationId: 'agy-sync-probe',
    },
    'deny',
    true
  );
  if (!denyProbe.ok) return denyProbe;
  return { ok: true };
}

function cmdCheck(ctx) {
  const desired = buildDesired(ctx);
  if (desired.errors.length) {
    for (const e of desired.errors) console.error(e);
    return 1;
  }

  let rc = 0;

  // 1. Drift: hooks.json
  const hooksKind = lstatKind(ctx.hooksLive);
  let liveHooksObj = null;
  if (hooksKind !== 'file') {
    console.log(`DRIFT: ${ctx.hooksLive} is missing or not a regular file`);
    rc = 1;
  } else {
    try {
      const parsed = readJsonFile(ctx.hooksLive);
      if (parsed.empty || !parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
        console.log(`DRIFT: ${ctx.hooksLive} is invalid JSON`);
        rc = 1;
      } else {
        liveHooksObj = parsed.value;
        if (!hooksOrderMatches(liveHooksObj, desired.managedHooks)) {
          console.log(`DRIFT: ${ctx.hooksLive} differs from managed agy hooks`);
          rc = 1;
        }
      }
    } catch (_) {
      console.log(`DRIFT: ${ctx.hooksLive} is invalid JSON`);
      rc = 1;
    }
  }

  // 2. Drift: AGENTS.md + size limit
  const rulesKind = lstatKind(ctx.rulesLive);
  if (rulesKind !== 'file') {
    console.log(`DRIFT: ${ctx.rulesLive} is missing or not a regular file`);
    rc = 1;
  } else {
    const liveRules = fs.readFileSync(ctx.rulesLive, 'utf8');
    if (liveRules !== desired.rulesText) {
      console.log(`DRIFT: ${ctx.rulesLive} differs from rendered hov-stack agy rules`);
      rc = 1;
    }
  }
  if (desired.rulesBytes > ctx.rulesMaxBytes) {
    console.log(`BROKEN: the rendered agy rules are ${desired.rulesBytes} bytes; agy reads only the first ${ctx.rulesMaxBytes}`);
    rc = 1;
  }

  // 3. Drift: skills.json
  const skillsKind = lstatKind(ctx.skillsLive);
  if (skillsKind !== 'file') {
    console.log(`DRIFT: ${ctx.skillsLive} is missing or not a regular file`);
    rc = 1;
  } else {
    try {
      const parsed = readJsonFile(ctx.skillsLive);
      if (parsed.empty || !deepEqual(parsed.value, desired.skillsManifest)) {
        console.log(`DRIFT: ${ctx.skillsLive} differs from managed agy skills.json`);
        rc = 1;
      }
    } catch (_) {
      console.log(`DRIFT: ${ctx.skillsLive} is invalid JSON`);
      rc = 1;
    }
  }

  // 4. Drift: mcp_config.json (only required when we manage >= 1 server)
  const managedMcpNames = Object.keys(desired.managedMcp);
  if (managedMcpNames.length > 0) {
    const mcpKind = lstatKind(ctx.mcpLive);
    if (mcpKind !== 'file') {
      console.log(`DRIFT: ${ctx.mcpLive} lacks the managed MCP servers (${managedMcpNames.join(', ')})`);
      rc = 1;
    } else {
      try {
        const parsed = readJsonFile(ctx.mcpLive);
        if (parsed.empty || !parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
          console.log(`DRIFT: ${ctx.mcpLive} is invalid JSON`);
          rc = 1;
        } else {
          const liveServers = parsed.value.mcpServers && typeof parsed.value.mcpServers === 'object'
            ? parsed.value.mcpServers
            : {};
          const missingOrDiff = managedMcpNames.some((n) => !deepEqual(liveServers[n], desired.managedMcp[n]));
          if (missingOrDiff) {
            console.log(`DRIFT: ${ctx.mcpLive} lacks the managed MCP servers (${managedMcpNames.join(', ')})`);
            rc = 1;
          }
        }
      } catch (_) {
        console.log(`DRIFT: ${ctx.mcpLive} is invalid JSON`);
        rc = 1;
      }
    }
  }

  // 5. Drift: volatile ~/.gemini/antigravity-cli/settings.json
  if (Object.keys(desired.desiredSettings).length > 0) {
    const stKind = lstatKind(ctx.settingsLive);
    let liveSettings = {};
    let settingsReadable = true;
    if (stKind === 'file') {
      try {
        const parsed = readJsonFile(ctx.settingsLive);
        if (!parsed.empty) {
          if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
            console.log(`DRIFT: ${ctx.settingsLive} is invalid JSON`);
            rc = 1;
            settingsReadable = false;
          } else {
            liveSettings = parsed.value;
          }
        }
      } catch (_) {
        console.log(`DRIFT: ${ctx.settingsLive} is invalid JSON`);
        rc = 1;
        settingsReadable = false;
      }
    } else if (stKind !== 'missing') {
      console.log(`DRIFT: ${ctx.settingsLive} is not a regular file`);
      rc = 1;
      settingsReadable = false;
    }
    if (settingsReadable) {
      const { changedKeys } = mergeVolatileSettings(liveSettings, readSettingsBase(ctx), desired.desiredSettings);
      if (changedKeys.length > 0) {
        console.log(`DRIFT: ${ctx.settingsLive} differs from managed agy settings (${changedKeys.join(', ')})`);
        rc = 1;
      }
    }
  }

  // 6. Command resolution across managed hooks + MCP servers.
  let cmdOk = true;
  for (const cmd of collectHookCommands(desired.managedHooks)) {
    const res = resolveCommandTarget(cmd, ctx.env);
    if (!res.ok) {
      console.log(`BROKEN: ${res.reason}`);
      cmdOk = false;
      rc = 1;
    }
  }
  for (const [name, cfg] of Object.entries(desired.managedMcp)) {
    if (cfg.command && !isExecutableFile(cfg.command)) {
      console.log(`BROKEN: MCP server '${name}' command '${cfg.command}' does not resolve to an executable`);
      cmdOk = false;
      rc = 1;
    }
  }

  // 7. Live dcg binary staleness check (even if live hooks.json still points at an older versioned binary).
  if (cmdOk && liveHooksObj && liveHooksObj[DCG_GROUP]) {
    const liveDcgCmd = liveHooksObj[DCG_GROUP]?.PreToolUse?.[0]?.hooks?.[0]?.command;
    if (liveDcgCmd && ctx.dcgBin && realpathSafe(liveDcgCmd) !== ctx.dcgBin) {
      console.log(`BROKEN: the dcg hook path ${liveDcgCmd} is not the current dcg (${ctx.dcgBin}); run agy/sync.sh reconcile-dcg or install`);
      rc = 1;
    }
  }

  // 8. Every skills.json folder must exist on disk.
  for (const entry of desired.skillsManifest.entries) {
    if (!isDirectory(entry.path)) {
      console.log(`BROKEN: skills.json names ${entry.path}, which is not a folder`);
      rc = 1;
    }
  }

  // 9. Guard live probe (run whenever commands resolved cleanly, even if another file drifted).
  if (cmdOk) {
    const g = probeGuard(ctx.guardCmd, ctx.env);
    if (!g.ok) {
      console.log(`BROKEN: ${g.reason}`);
      rc = 1;
    }
  }

  if (rc === 0) console.log('in sync');
  return rc;
}

function cmdInstall(ctx) {
  const desired = buildDesired(ctx);
  if (desired.errors.length) {
    for (const e of desired.errors) console.error(e);
    return 1;
  }
  if (desired.rulesBytes > ctx.rulesMaxBytes) {
    console.error(`the rendered agy rules are ${desired.rulesBytes} bytes; agy reads only the first ${ctx.rulesMaxBytes}. Shorten them first.`);
    return 1;
  }

  // Pre-validate existing live files that we merge (fail before writing anything).
  let liveHooks = null;
  const hooksKind = lstatKind(ctx.hooksLive);
  if (hooksKind !== 'missing' && hooksKind !== 'file') {
    console.error(`${ctx.hooksLive} exists but is not a regular file; refusing to replace it`);
    return 1;
  }
  if (hooksKind === 'file') {
    try {
      const parsed = readJsonFile(ctx.hooksLive);
      if (!parsed.empty && parsed.value && typeof parsed.value === 'object' && !Array.isArray(parsed.value)) {
        liveHooks = parsed.value;
      }
    } catch (_) {
      // Corrupt hooks.json will be backed up and replaced cleanly.
      liveHooks = null;
    }
  }

  const managedMcpNames = Object.keys(desired.managedMcp);
  let liveMcp = null;
  if (managedMcpNames.length > 0) {
    const mcpKind = lstatKind(ctx.mcpLive);
    if (mcpKind !== 'missing' && mcpKind !== 'file') {
      console.error(`${ctx.mcpLive} exists but is not a regular file; refusing to replace it`);
      return 1;
    }
    if (mcpKind === 'file') {
      try {
        const parsed = readJsonFile(ctx.mcpLive);
        if (!parsed.empty) {
          if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
            console.error(`${ctx.mcpLive} is not a JSON object; fix it by hand first (it may hold servers this script does not own)`);
            return 1;
          }
          liveMcp = parsed.value;
        }
      } catch (_) {
        console.error(`${ctx.mcpLive} is not valid JSON; fix it by hand first (it may hold servers this script does not own)`);
        return 1;
      }
    }
  }

  let liveSettings = null;
  const manageSettings = Object.keys(desired.desiredSettings).length > 0;
  if (manageSettings) {
    const stKind = lstatKind(ctx.settingsLive);
    if (stKind !== 'missing' && stKind !== 'file') {
      console.error(`${ctx.settingsLive} exists but is not a regular file; refusing to replace it`);
      return 1;
    }
    if (stKind === 'file') {
      try {
        const parsed = readJsonFile(ctx.settingsLive);
        if (!parsed.empty) {
          if (!parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
            console.error(`${ctx.settingsLive} is not a JSON object; fix it by hand first`);
            return 1;
          }
          liveSettings = parsed.value;
        }
      } catch (_) {
        console.error(`${ctx.settingsLive} is not valid JSON; fix it by hand first`);
        return 1;
      }
    }
  }

  let changed = 0;

  // 1. hooks.json
  const mergedHooks = mergeHooks(liveHooks, desired.managedHooks);
  if (!liveHooks || !hooksOrderMatches(liveHooks, desired.managedHooks)) {
    writeAtomic(ctx.hooksLive, `${JSON.stringify(mergedHooks, null, 2)}\n`, ctx);
    console.log(`Installed agy hooks at ${ctx.hooksLive}`);
    changed += 1;
  }

  // 2. AGENTS.md
  const rulesKind = lstatKind(ctx.rulesLive);
  if (rulesKind !== 'file' || fs.readFileSync(ctx.rulesLive, 'utf8') !== desired.rulesText) {
    writeAtomic(ctx.rulesLive, desired.rulesText, ctx);
    console.log(`Installed agy rules at ${ctx.rulesLive} (${desired.rulesBytes} bytes)`);
    changed += 1;
  }

  // 3. skills.json
  let liveSkillsSame = false;
  if (lstatKind(ctx.skillsLive) === 'file') {
    try {
      const parsed = readJsonFile(ctx.skillsLive);
      liveSkillsSame = !parsed.empty && deepEqual(parsed.value, desired.skillsManifest);
    } catch (_) { liveSkillsSame = false; }
  }
  if (!liveSkillsSame) {
    writeAtomic(ctx.skillsLive, `${JSON.stringify(desired.skillsManifest, null, 2)}\n`, ctx);
    console.log(`Installed agy skills manifest at ${ctx.skillsLive}`);
    changed += 1;
  }

  // 4. mcp_config.json
  if (managedMcpNames.length > 0) {
    const mergedMcp = mergeMcp(liveMcp, desired.managedMcp);
    if (!liveMcp || !deepEqual(liveMcp, mergedMcp)) {
      writeAtomic(ctx.mcpLive, `${JSON.stringify(mergedMcp, null, 2)}\n`, ctx);
      console.log(`Installed agy MCP servers (${managedMcpNames.join(', ')}) in ${ctx.mcpLive}`);
      changed += 1;
    }
  }

  // 5. ~/.gemini/antigravity-cli/settings.json (3-way volatile merge)
  if (manageSettings) {
    const baseSettings = readSettingsBase(ctx);
    const { next, changedKeys, userOverrides, record } = mergeVolatileSettings(liveSettings || {}, baseSettings, desired.desiredSettings);
    if (changedKeys.length > 0 || lstatKind(ctx.settingsLive) === 'missing') {
      writeAtomic(ctx.settingsLive, `${JSON.stringify(next, null, 2)}\n`, ctx);
      console.log(`Updated agy settings at ${ctx.settingsLive} (${changedKeys.join(', ') || 'seeded'})`);
      if (changedKeys.includes('toolPermission') && desired.guard) {
        console.log(`agy runs commands without asking now, and ${desired.guard} checks each one first. To be asked again, set toolPermission in that file or in agy's /config`);
      } else if (changedKeys.includes('toolPermission') && !('toolPermission' in next)) {
        console.log(`Took back the settings that let agy run commands without asking: neither dcg nor this checkout's own hov-guard runs`);
      }
      changed += 1;
    }
    if (!baseSettings || !deepEqual(baseSettings, record)) {
      writeAtomic(ctx.settingsBase, `${JSON.stringify(record, null, 2)}\n`, ctx, { doBackup: false });
    }
    if (userOverrides.length > 0) {
      console.log(`Kept your agy setting override(s): ${[...new Set(userOverrides)].join(', ')}`);
    }
  }

  if (changed === 0) {
    console.log('agy config already in sync');
  } else {
    if (ctx.backupDir && isDirectory(ctx.backupDir)) {
      console.log(`Backed up replaced agy file(s) to ${ctx.backupDir}`);
    }
    console.log(`Restart agy to load them${ctx.dcgBin ? "; run 'dcg doctor' to confirm the Antigravity line" : ''}.`);
  }
  return 0;
}

function cmdReconcileDcg(ctx) {
  const kind = lstatKind(ctx.hooksLive);
  if (kind === 'missing') return 0;
  if (kind !== 'file') {
    console.error(`${ctx.hooksLive} exists but is not a regular file; refusing to update dcg hook`);
    return 1;
  }
  if (!ctx.dcgBin || !isExecutableFile(ctx.dcgBin)) {
    console.error('reconcile-dcg: no executable dcg binary found on PATH');
    return 1;
  }
  let parsed;
  try {
    parsed = readJsonFile(ctx.hooksLive);
  } catch (err) {
    console.error(`reconcile-dcg: ${ctx.hooksLive} is invalid JSON: ${err.message}`);
    return 1;
  }
  if (parsed.empty || !parsed.value || typeof parsed.value !== 'object' || Array.isArray(parsed.value)) {
    console.error(`reconcile-dcg: ${ctx.hooksLive} is not a JSON object`);
    return 1;
  }
  const hooks = parsed.value;
  const dcgHook = hooks[DCG_GROUP]?.PreToolUse?.[0]?.hooks?.[0];
  if (!dcgHook || typeof dcgHook.command !== 'string') {
    console.error(`reconcile-dcg: ${ctx.hooksLive} has no ${DCG_GROUP} PreToolUse command hook`);
    return 1;
  }
  if (dcgHook.command === ctx.dcgBin) {
    console.log(`agy dcg hook already current (${ctx.dcgBin})`);
    return 0;
  }
  const prev = dcgHook.command;
  dcgHook.command = ctx.dcgBin;
  writeAtomic(ctx.hooksLive, `${JSON.stringify(hooks, null, 2)}\n`, ctx, { doBackup: false });
  console.log(`Reconciled agy dcg hook: ${prev} -> ${ctx.dcgBin}`);
  return 0;
}

function main() {
  const mode = process.argv[2] || 'check';
  const ctx = buildContext(process.env);
  try {
    if (mode === 'check') process.exit(cmdCheck(ctx));
    if (mode === 'install') process.exit(cmdInstall(ctx));
    if (mode === 'reconcile-dcg') process.exit(cmdReconcileDcg(ctx));
    console.error('usage: render.js check|install|reconcile-dcg');
    process.exit(2);
  } catch (err) {
    console.error(`agy sync error: ${err && err.message ? err.message : String(err)}`);
    process.exit(1);
  }
}

if (require.main === module) {
  main();
}

module.exports = {
  buildContext,
  buildDesired,
  mergeHooks,
  mergeMcp,
  mergeVolatileSettings,
  splitCommand,
};
