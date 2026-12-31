#!/usr/bin/env node
/**
 * hov-guard command layer (PreToolUse, Bash). Off unless HOV_GUARD_COMMANDS=on.
 *
 * Refuses a command that would destroy work nobody can get back, before it runs:
 * a recursive removal of a kept folder that is written out in the command, a removal
 * spelled so that hov-guard's `rm` stand-in will not see it run (sudo, a full path
 * to rm, find's own delete, rimraf, an rsync that deletes, Python or Node code),
 * moving the home folder away, writing over a disk, and the calls that delete a
 * server, a virtual machine, a storage pool, a hosted or served database, a container
 * volume, a repository or a WSL distribution, here or over ssh. It also checks specific
 * truncating redirects and literal SQL passed to a database client.
 *
 * The judgment is not made here. This file decides whether the command could be one
 * of those from its text, and only then asks the `decide` program that
 * scripts/install-hov-guard-rm.sh builds from github.com/StartupBros-com/hov-guard, which reads
 * the command with a shell parser and applies the same policy the stand-in applies
 * when a removal runs. What it covers and what it leaves out:
 * tools/hov-guard/README.md.
 *
 * The overlay can add rules of its own in guard-rules.json: commands that destroy
 * nothing here and still need the person's go. The checker applies those too; this file
 * only sees whether a command could meet one.
 *
 * The switch is read from this process's environment and, when it is not set there,
 * from the `env` file in the hov-stack overlay: a hook is not a tool shell, so the
 * overlay's exports never reach it on their own.
 */

'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { deny, setDenyContext } = require('../lib/pretooluse-decision');
const { writeHookOutput } = require('../lib/hook-output');

const SWITCH = 'HOV_GUARD_COMMANDS';
// A check takes about 0.1 s and gives up by itself after a few seconds, which only
// happens when the machine stalls. This is the limit for one that never answers. It ends
// before agy-guard.js stops waiting for this hook, at 9.8 s.
const DECIDE_TIMEOUT_MS = 9000;
// The checker ends its copies itself after 8 seconds.
const KEEP_TIMEOUT_MS = 9000;

// Spellings only this layer covers: the stand-in never sees what they remove. Kept in
// step with `uncovered` in hov-guard's cmd/hov-guard/decide.go.
const UNCOVERED = /\b(sudo|doas|busybox|toybox|find|terraform|tofu|hcloud|kubectl|helm|pulumi|aws|gcloud|gsutil|az|doctl|eksctl|flyctl|heroku|vercel|wrangler|netlify|firebase|railway|neonctl|turso|pscale|rclone|s3cmd|s5cmd|azcopy|redis-cli|mongosh|mongorestore|pg_restore|mkfs|mke2fs|mkdosfs|mkntfs|mkexfatfs|mkswap|wipefs|blkdiscard|shred|sgdisk|sfdisk|fdisk|gdisk|parted|cryptsetup|btrfs|ddrescue|nvme|sg_format|badblocks|nwipe|hdparm|mdadm|diskutil|lvreduce|lvresize|diskpart|vssadmin|wbadmin|wmic|powershell|PowerShell|pwsh|cmd\.exe|format\.com|scrub|wipe|api\.github\.com|api\.hetzner\.cloud|lvremove|vgremove|pvremove|zpool|zfs|rsync|rimraf|wsl|dd|gh|docker|podman|supabase|dropdb|pg_dropcluster|psql|mysql|mariadb|sqlite3|prisma|manage\.py|django-admin|rails|rake|artisan|doctrine|alembic|sequelize|typeorm|knex|drizzle-kit|ecto|flyway|liquibase)\b|>|\/dev\/|command\s+-\w*p|env\s+-|exec\s+-|\/rm\b|PATH=|HOV_GUARD_RM=/;

// A tool or a web API that no line below names: a word that ends something, and a thing
// that holds data (services.go has the same lists). DROPS covers names run together, as in
// GraphQL's volumeDelete.
const ENDS = /(?:^|[^a-z]|-[a-z]*X)(?:del|delete|destroy|drop|purge|rm|remove|erase|wipe|terminate|truncate|clear|empty|flush|teardown|disable)(?:[^a-z]|$)/i;
const HOLDS = /account|app|archive|backup|bucket|catalog|cluster|codespace|collection|customer|database|dataset|datastore|\bdbs?\b|disk|droplet|\benvs?\b|environment|index|indices|instance|keyspace|keyvaluemap|metastore|mongodb|mysql|namespace|\borgs?\b|organi[sz]ation|postgres|project|queue|redis|repo|schema|secret|server|service|site|snapshot|space|stage|store|stream|table|tenant|topic|vault|vhost|\bvms?\b|volume|warehouse|wiki|zone|elastic|opensearch|\.es\.|:92(00|43)|\bkamal\b/i;
const DROPS = /delete|destroy|remove|purge|terminate/i;

/**
 * Each line is a necessary condition for one family of refusals: a command that
 * meets none of them cannot be refused, so the checker is never started for it.
 * Written out one test at a time: the native build cannot compile a table that
 * mixes patterns with "no second pattern".
 */
function shapes(command, cwd) {
  // Ignore only complete descriptor copies and null sinks, never a second
  // redirect or a filename that just starts with the same characters.
  return (command.includes('>')
      && (/<|\b(cat|sort|uniq|wc|head|tail|grep|sed|awk|jq)\b|\.(git|ssh|env|netrc|pgpass)|authorized_keys/.test(command)
        || (typeof cwd === 'string' && /(?:^|\/)\.(git|ssh)(?:\/|$)/.test(cwd)))
      && command.replace(/>(?:&[012]|[ \t]*\/dev\/null)(?:$|[ \t\n;|&])/g, '').includes('>'))
    || /\b(psql|mysql|mariadb|sqlite3)\b/.test(command)
    || (/\brm\b/.test(command) && /-[a-zA-Z]*[rR]/.test(command))
    || (/\bfind\b/.test(command) && (/-delete\b/.test(command) || (/-(exec|ok)/.test(command) && /\brm\b/.test(command))))
    || (/\brsync\b/.test(command) && command.includes('--del'))
    || /\brimraf\b/.test(command)
    || (/\bdd\b/.test(command) && /\bof=/.test(command))
    || /\b(mkfs|mke2fs|mkdosfs|mkntfs|mkexfatfs|mkswap|wipefs|blkdiscard|shred|sgdisk|sfdisk|fdisk|gdisk|parted|cryptsetup)\b/.test(command)
    || (/\b(tee|cp)\b|>/.test(command) && nearDevice(command, cwd))
    || (/\bwsl(\.exe)?\b/.test(command) && /--unregister\b/.test(command))
    || (/\b(terraform|tofu)\b/.test(command) && /destroy|apply/.test(command))
    || (/\bhcloud\b/.test(command) && /\b(delete|rebuild|disable-protection)\b/.test(command))
    || (/\b(aws|gcloud|gsutil|bq|az|kubectl|oc|k3s|microk8s|helm|pulumi|cdk|cdktf|serverless|sls|eksctl|doctl|vercel|vc|fly|flyctl|heroku|wrangler|netlify|ntl|firebase|railway|neon|neonctl|turso|pscale|atlas|influx|clickhouse|clickhouse-client|cqlsh|snowsql|cockroach|terragrunt|sam|eb|amplify|copilot|sst|rclone|s3cmd|s5cmd|mc|mcli|azcopy|borg|velero|argocd|etcdctl|runpodctl|mysqladmin|mariadb-admin|redis-cli|valkey-cli|keydb-cli|mongosh|mongo|mongorestore)\b/.test(command)
      && /delet|destroy|remov|terminat|uninstall|purge|flush|drop|truncat|reset|empty|close-account|update|complete|\b(sync|rm|rb|r|d|del|unlink|un|down|dn)\b/i.test(command))
    // What drops the database can stand in the script it is given.
    || (/\bmongo(sh)?\b/.test(command) && /\.([cm]?js|mongodb|mongosh)\b|<|\s(-f|--file)\b|\bcat\b|\bload\b/i.test(command))
    // Many files moved to one name, where only the last is left.
    || (/\bfor\b/.test(command) && /\bmv\b/.test(command))
    || (/\bgh\b/.test(command) && repoThenDelete(command))
    || (/\bgh\b/.test(command) && /\bapi\b/.test(command) && /delete/i.test(command))
    || (/\b(docker|podman|nerdctl)\b/.test(command) && volumesToo(command))
    || (/\bsupabase\b/.test(command) && /\b(reset|delete|push|down|query|unset|rm|no-backup)\b/.test(command))
    || (/\b(doppler|circleci|mailchimp|mailgun|sendgrid|jenkins|apigeecli|discord(?:app)?)\b|doDelete/.test(command) && /delete/i.test(command))
    || (/\bpg_restore\b/.test(command) && /\s-[a-zA-Z]*c|--clean/.test(command))
    || (/\batmos\b/.test(command) && /\bclean\b/.test(command))
    || (/\bgitlab-backup\b/.test(command) && /\brestore\b/.test(command))
    || (/\bgh\b/.test(command) && /\b(issue|gist|release)\b/.test(command) && /\bdelete\b/.test(command))
    || (/\bgh\b/.test(command) && /visibility|\bprivate=/i.test(command))
    || (/\bgh\b/.test(command) && /\.env\b|\.netrc|\.pgpass|\.git-credentials|credentials\.json|\.npmrc|\.pypirc|\.ssh\/|\.aws\/|\/shadow\b/.test(command))
    || (/\bcurl\b/.test(command) && /DELETE/i.test(command) && /\bgithub\b/i.test(command))
    || (/\bcurl\b/.test(command) && /DELETE|rebuild/i.test(command) && /\bhetzner\b/i.test(command))
    || /\b(dropdb|pg_dropcluster)\b/.test(command)
    || (/\b(prisma|manage\.py|django-admin|rails|rake|artisan|doctrine|alembic|sequelize|sequelize-cli|typeorm|knex|drizzle-kit|ecto|flyway|liquibase)\b/.test(command)
      && /reset|push|flush|drop|purge|setup|:load|truncate|replant|fresh|refresh|wipe|downgrade|undo|rollback|clean|restore|delete|destroy|update/i.test(command))
    || /\b(lvremove|vgremove|pvremove|lvreduce|lvresize)\b/.test(command)
    || /\b(btrfs|ddrescue|nvme|sg_format|badblocks|nwipe|hdparm|mdadm|diskutil)\b/.test(command)
    || (/\b(scrub|wipe)\b/.test(command) && nearDevice(command, cwd))
    || /\b(diskpart|vssadmin|wbadmin|format\.com)\b/i.test(command)
    || (/\bwmic\b/i.test(command) && /delete/i.test(command))
    || (/\b(powershell|pwsh|cmd\.exe)\b/i.test(command) && /disk|format|partition|delete|vhd|\b(rm|ri|rd|rmdir|del|erase|remove-item)\b/i.test(command))
    || (/\b(zpool|zfs|qm|pct)\b/.test(command) && /\bdestroy\b/.test(command))
    || (/\b(mv|chmod|chown|chgrp)\b/.test(command) && wholeFolder(command, cwd))
    || (/\bfind\b/.test(command) && /\bxargs\b/.test(command) && /\brm\b/.test(command))
    || (/\b(python[\d.]*|node|nodejs|bun|tsx|ts-node|ruby|perl|php)\b/.test(command) && /\b(rmtree|remove_tree|rm_rf?|rm(?:dir)?(?:Sync)?)\b/.test(command))
    // Code that hands SQL to a database itself, typed in or in a file.
    || (/\b(python[\d.]*|node|nodejs|bun|tsx|ts-node|ruby|perl|php)\b/.test(command) && /(?<!\bmanage)\.(py|[cm]?js|[cm]?ts|rb|php|pl)\b|\s-m\s|\b(truncate|drop|delete|update)|drop_all|_all\b/i.test(command))
    || /(?:^|[\n;&|(]\s*|\buv\s+run\s+(?:-\S+\s+)*|\bsudo\s+)(?:[\w.~-]*\/)*[\w-]+(?<!\bmanage)\.(py|[cm]?js|[cm]?ts|rb|php)(?=[\s;&|)]|$)/.test(command)
    || (ENDS.test(command.replaceAll('--delete-branch', '')) && HOLDS.test(command))
    || (/\bmutation\b/.test(command) && DROPS.test(command))
    || /\b(destroy|teardown)\b/.test(command)
    || (command.includes('://') && ENDS.test(command) && /\s(-[a-zA-Z]*[rR]|--recursive)/.test(command))
    || (/\brabbitmqctl\b/.test(command) && /reset/.test(command))
    || (/\brestic\b/.test(command) && command.includes('--unsafe-allow-remove-all'))
    || (/\bgit\b/.test(command) && /\bpush\b/.test(command) && /sudo|doas|env\s+-|\/git\b/.test(command));
}

// Whether a word may name the home folder or a system folder, or all that is in it:
// written as a path that ends there, or as * or . where the command starts in one.
function wholeFolder(command, cwd) {
  return /(?:~|\$\{?HOME\}?|(?:^|[^\w.~$}-])\/(?:(?:home|Users)(?:\/[^\s\/'";&|)]+)?|[A-Za-z]+\d*)?)["']?\/?["']?(?:[.*]\/?)?["']?(?:[\s;&|)]|$)/.test(command)
    || (typeof cwd === 'string' && /^\/(?:(?:home|Users)\/[^/]+|[A-Za-z]*\d*)\/?$/.test(cwd) && /\s["']?\.?\/?[.*]\/?["']?(?:[\s;&|)]|$)/.test(command));
}

// Whether a write may land in /dev on something other than the names every script
// uses there.
function nearDevice(command, cwd) {
  return (typeof cwd === 'string' && /^\/dev(?:\/|$)/.test(cwd))
    || /(?:^|[^\w.~-])\/dev(?:\/|[\s;&|)]|$)/.test(
      command.replace(/\/dev\/(?:null|zero|full|u?random|tty|std(?:in|out|err)|fd|shm|pts|ptmx|tcp|udp)\b/g, ''));
}

function volumesToo(command) {
  return (/\bvolume\b/.test(command) && /\b(rm|remove|prune)\b/.test(command))
    || (/\bcompose\b/.test(command) && /\b(down|rm)\b/.test(command) && /\s-[a-z]*v|--volumes\b/.test(command))
    || (/\bsystem\b/.test(command) && /--volumes\b|\breset\b/.test(command));
}

/**
 * The word `repo` and, somewhere after it, the word `delete`. Looked for in two
 * steps: one pattern for both walks the rest of the command again for every `repo`
 * in it, which took seconds on a long command, switched on or not.
 */
function repoThenDelete(command) {
  const repo = /\brepo\b/.exec(command);
  return repo !== null && /\bdelete\b/.test(command.slice(repo.index + repo[0].length));
}

// Adjacent quoted and unquoted pieces make one shell word. This is only a
// reachability check: the parser always receives the original command.
function joined(command) {
  return command.replace(/\\\n|[\\'"]/g, '');
}

// The line breaks in printf 'cd x\nmake\n' | sh, as the space between two words they are.
function broken(command) {
  return command.replace(/\\[nt]/g, ' ');
}

function shaped(command, cwd) {
  return shapes(command, cwd)
    || (/[\\'"]/.test(command) && shapes(joined(command), cwd))
    || (/\\[nt]/.test(command) && shapes(broken(command), cwd));
}

function uncovered(command) {
  return UNCOVERED.test(command) || UNCOVERED.test(joined(command)) || UNCOVERED.test(broken(command));
}

function homeOf(env) {
  return env.HOME || os.homedir();
}

function overlayDir(env) {
  return env.HOV_STACK_OVERLAY || path.join(env.XDG_CONFIG_HOME || path.join(homeOf(env), '.config'), 'hov-stack');
}

/**
 * The value the overlay's env file gives the switch: its last assignment wins. The
 * file is shell that a tool shell sources, so a quoted value and a trailing comment
 * are read the way the shell reads them.
 */
function overlaySwitch(env) {
  let text;
  try {
    text = fs.readFileSync(path.join(overlayDir(env), 'env'), 'utf8');
  } catch {
    return '';
  }
  let value = '';
  const lines = text.split('\n');
  for (let i = 0; i < lines.length; i += 1) {
    const m = /^\s*(?:export\s+)?HOV_GUARD_COMMANDS=(.*)$/.exec(lines[i]);
    if (!m) continue;
    const rest = m[1].trim();
    const quote = rest.charAt(0);
    if (quote === '"' || quote === "'") {
      const end = rest.indexOf(quote, 1);
      value = end > 0 ? rest.slice(1, end) : '';
    } else {
      value = rest.split(/[\s#;]/)[0];
    }
  }
  return value;
}

function switchedOn(env = process.env) {
  const own = env[SWITCH];
  return (typeof own === 'string' && own !== '' ? own : overlaySwitch(env)) === 'on';
}

function decideProgram(env = process.env) {
  return env.HOV_GUARD_DECIDE || path.join(homeOf(env), '.local', 'lib', 'hov-guard', 'decide');
}

// Whether a program's name is in a text as a word of its own, or as the end of a path.
function names(text, program) {
  for (let at = text.indexOf(program); at >= 0; at = text.indexOf(program, at + 1)) {
    if (!/[\w-]/.test(text.charAt(at - 1)) && !/[\w-]/.test(text.charAt(at + program.length))) return true;
  }
  return false;
}

/**
 * The overlay's rules file, when this command could meet one of its rules: it has one of
 * the rule's programs and all of its words. Otherwise ''. A file that is not JSON, or has
 * a rule of the wrong shape, goes to the checker for the programs it still names, and the
 * checker says what is wrong with it.
 */
function rulesFor(command, agent, env = process.env) {
  const file = path.join(overlayDir(env), 'guard-rules.json');
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch (err) {
    if (err.code !== 'ENOENT') process.stderr.write(`[hov-guard] the rules in ${file} could not be read: ${err.code || err.message}\n`);
    return '';
  }
  const plain = joined(command);
  const has = (program) => names(command, program) || names(plain, program);
  try {
    const { rules } = JSON.parse(text);
    if (!rules.every((rule) => Array.isArray(rule.programs))) throw new Error('programs is a list');
    const met = rules.some((rule) => (!rule.agents || rule.agents.length === 0 || rule.agents.includes(agent))
      && rule.programs.some(has)
      && (rule.words || []).every((word) => command.includes(word) || plain.includes(word)));
    return met ? file : '';
  } catch {
    const named = (text.match(/"programs"\s*:\s*(\[[^\]]*|"[^"]*")/g) || []).join(' ').match(/"[^"]+"/g) || [];
    return named.some((name) => has(name.slice(1, -1))) ? file : '';
  }
}

/**
 * Ask the checker about one command. Returns its answer, or `{ failed: <why> }` when
 * it could not be asked or did not answer.
 */
function ask(command, cwd, noStandIn, rules, agent, env = process.env) {
  const program = decideProgram(env);
  const res = spawnSync(program, ['--decide'], {
    input: `${JSON.stringify({ command, cwd: typeof cwd === 'string' ? cwd : '', noStandIn, ...(rules === '' ? {} : { rules, agent }) })}\n`,
    encoding: 'utf8',
    timeout: DECIDE_TIMEOUT_MS,
    killSignal: 'SIGKILL',
    maxBuffer: 4 * 1024 * 1024,
    stdio: ['pipe', 'pipe', 'ignore'],
  });
  if (res.error) {
    const missing = res.error.code === 'ENOENT';
    return { failed: missing ? `its checker is not installed at ${program}` : `its checker did not answer (${res.error.code || res.error.message})` };
  }
  if (res.status !== 0) return { failed: `its checker stopped with status ${res.status === null ? res.signal : res.status}` };
  try {
    const answer = JSON.parse(res.stdout);
    if (answer && (answer.decision === 'allow' || answer.decision === 'deny')) return answer;
  } catch {
    // fall through
  }
  return { failed: 'its checker gave an answer that could not be read' };
}

// Ways a command can stop finding the stand-in under the name rm: changing PATH, or
// giving the name another meaning. Any mention counts here. The checker reads the command
// itself, and says with keepsRm that a mention is no more than that.
const MOVES_RM = /\b(PATH|BASH_CMDS|BASH_ALIASES|hash|alias|enable)\b|\brm\s*\(|\bfunction\s+rm\b/;

function runnable(program) {
  try {
    fs.accessSync(program, fs.constants.X_OK);
    return fs.statSync(program).isFile();
  } catch {
    return false;
  }
}

// Claude Code's own rm wrapper. A program started from one of its commands inherits it.
const isRmWrapper = (entry) => entry.includes('/rm-guard/');

/**
 * Whether an `rm` looked up on this PATH ends at the stand-in in `dir`. The wrapper runs
 * the first rm behind the last PATH entry that holds it. An entry that depends on the
 * folder the command is in could be anything.
 */
function endsAtStandIn(searched, dir) {
  const entries = searched.split(':');
  const holds = (entry) => !path.isAbsolute(entry) || runnable(path.join(entry, 'rm'));
  let found = entries.findIndex(holds);
  if (found >= 0 && isRmWrapper(entries[found])) {
    for (let i = found; i < entries.length; i += 1) {
      if (isRmWrapper(entries[i])) found = i;
    }
    const behind = entries.slice(found + 1);
    const next = behind.findIndex(holds);
    return next >= 0 && behind[next].replace(/\/$/, '') === dir;
  }
  return found >= 0 && entries[found].replace(/\/$/, '') === dir;
}

/**
 * Whether the stand-in will check an `rm` this command runs. Under Claude Code its
 * folder is not on this process's PATH: each tool shell adds it, from the env file. So
 * load that file the way the tool shell will and look at the PATH it leaves. Claude
 * Code then puts a wrapper of its own in front, which runs the first rm behind the last
 * PATH entry that holds the wrapper: with one already in there, the stand-in would be
 * passed over. agy starts a new shell for each command and hands it the PATH this
 * process has ('inherit'). A program that cannot say what its shell finds is never
 * covered ('unknown'), even when it was started from a Claude Code command and so has
 * all of Claude Code's variables.
 *
 * This starts a shell, so it is asked only when the answer decides a refusal.
 */
function standInComing(shell, env = process.env) {
  const dir = (env.HOV_GUARD_RM_DIR || path.join(homeOf(env), '.local', 'lib', 'hov-guard', 'bin')).replace(/\/$/, '');
  if (shell === 'unknown' || !path.isAbsolute(dir) || !runnable(path.join(dir, 'rm'))) return false;
  // The stand-in runs its check unless this says off.
  if (shell === 'inherit') return env.HOV_GUARD_RM !== 'off' && endsAtStandIn(env.PATH || '', dir);
  const file = env.CLAUDE_ENV_FILE;
  if (env.HOV_GUARD_RM !== 'on' || !file) return false;
  // The env file moves a tool shell into a memory scope of its own. Not this one. The
  // switch is set in the shell, which inherits the rest: the compiled hook handed over
  // an empty environment when this call built one (#1594).
  const script = 'export HOV_STACK_TOOL_RESCOPE=off; . "$1" >/dev/null 2>&1; printf %s "$PATH"';
  const res = spawnSync('bash', ['--noprofile', '--norc', '-c', script, 'hov-guard', file], {
    encoding: 'utf8',
    timeout: 2000,
    killSignal: 'SIGKILL',
    stdio: ['ignore', 'pipe', 'ignore'],
  });
  if (res.error || res.status !== 0) return false;
  const entries = res.stdout.split(':');
  return entries[0] === dir && !entries.some(isRmWrapper);
}

function unanswered(command, why, shell, rules) {
  const repair = 'Repair it with `./setup --update` from the hov-stack checkout, or tell the person you work for: in a terminal of their own, `scripts/install-hov-guard-rm.sh` does it too.';
  if (rules === '' && !uncovered(command) && !MOVES_RM.test(joined(command)) && standInComing(shell)) {
    process.stderr.write(`[hov-guard] the command was not checked before it ran: ${why}. ${repair}\n`);
    return null;
  }
  return [
    `hov-guard could not check this command before it ran, because ${why}. Nothing was run.`,
    'hov-guard cannot confirm another check will cover this command, so it is refused rather than let through unchecked.',
    repair,
  ].join('\n');
}

function run(rawInput, ctx) {
  try {
    const input = ctx ? ctx.input : JSON.parse(rawInput);
    if (!input || (input.tool_name !== 'Bash' && input.tool_name !== 'Monitor')) return rawInput;
    const command = input.tool_input && input.tool_input.command;
    if (typeof command !== 'string') return rawInput;
    // Only Codex names the turn, and only agy's adapter says its shells inherit.
    const agent = input.turn_id ? 'codex' : ctx && ctx.shell === 'inherit' ? 'agy' : 'claude';
    const rules = rulesFor(command, agent);
    if ((rules === '' && !shaped(command, input.cwd)) || !switchedOn()) return rawInput;

    setDenyContext({
      guard: 'hov-guard',
      cwd: input.cwd,
      sessionId: input.session_id,
      agentId: input.agent_id,
      tool: input.tool_name,
      // The logger retains a command excerpt. SQL and redirected values can be private.
    });

    // Codex may give a command a login shell, or a saved PATH.
    const shell = (ctx && ctx.shell) || (agent === 'codex' ? 'unknown' : '');
    let answer = ask(command, input.cwd, true, rules, agent);
    const stays = answer.keepsRm === true || !MOVES_RM.test(joined(command));
    if (answer.rule === 'unchecked' && stays && standInComing(shell)) answer = ask(command, input.cwd, false, rules, agent);
    if (answer.failed) {
      const refusal = unanswered(command, answer.failed, shell, rules);
      return refusal === null ? rawInput : deny(refusal);
    }
    if (answer.decision !== 'deny') return rawInput;
    return deny(typeof answer.message === 'string' && answer.message !== ''
      ? answer.message
      : 'hov-guard refused this command before it ran.');
  } catch (err) {
    process.stderr.write(`[hov-guard] the command was not checked before it ran: ${(err && err.message) || err}\n`);
  }
  return rawInput;
}

if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    if (data.length < 1024 * 1024) data += chunk;
  });
  process.stdin.on('end', () => {
    writeHookOutput(runAlone(data), data);
    process.exit(0);
  });
}

// The check as a hook of its own, which is how Codex starts it, compiled or not.
function runAlone(rawInput) {
  const result = run(rawInput);
  if (result === rawInput && fromCodex(rawInput)) copies(rawInput);
  return result;
}

function fromCodex(rawInput) {
  try {
    return Boolean(JSON.parse(rawInput).turn_id);
  } catch {
    return false;
  }
}

// For Codex and agy, which have one hook before a command and none after it that could tell
// them what was lost: the checker copies the files Git does not hold. In Claude Code and omp
// `decide --keep` is a hook of its own.
function copies(rawInput, env = process.env, limit = KEEP_TIMEOUT_MS) {
  if (!switchedOn(env)) return;
  spawnSync(decideProgram(env), ['--keep'], { input: rawInput, timeout: limit, killSignal: 'SIGKILL', stdio: ['pipe', 'ignore', 'ignore'] });
}

module.exports = { run, runAlone, copies, shaped, switchedOn, decideProgram, UNCOVERED };
