/**
 * Docker run ask floor, called by the already-registered WhatsApp guard, beside
 * the Discord and Resend ones. An ordinary container starts without a prompt.
 * This asks when `docker run` would hand the container
 * - full control of the machine: --privileged, the host's process or user
 *   namespace, a capability that amounts to root, or a raw disk;
 * - Docker itself: its socket, or --use-api-socket;
 * - a system folder, a whole drive, or a whole home folder;
 * - a hidden file or folder of a home folder (logins, shell startup files,
 *   agent settings), except the caches in HOME_CACHE and the project folders
 *   in HOME_WORK.
 * It replaced a `Bash(docker run:*)` ask rule that stopped every container.
 * Three ask rules in settings.json (--privileged, docker.sock, a mount of /)
 * stay as the net for a session whose hooks cannot run at all.
 *
 * $NAME, $(pwd), ~ and an earlier `cd` are followed when the same command (or
 * the hook's environment) sets them to plain text. When an option or a mount
 * still cannot be read, only a risky option or mount spelled out somewhere in
 * the command asks, so `-v "$SRC":/x` with SRC computed at run time passes.
 * Also outside it: a wrapper command missing from RUNNERS,
 * docker create, docker compose, docker run over ssh, --volumes-from, symlinks
 * to a system folder, and a container given a project folder, which it can
 * change as freely as the agent can. A floor for ordinary calls, not a sandbox.
 */
'use strict';

const os = require('node:os');
const path = require('node:path');
const { segments, commandShape, shellPayload, contextEnd } = require('./whatsapp-guard');
const { setDenyContext } = require('../lib/pretooluse-decision');
const { askShell } = require('../lib/bypass-ask');
const { executedPieces, hasTokenSpan } = require('../lib/heredoc-scan');
const { writeHookOutput } = require('../lib/hook-output');

// Every other long option of `docker run` and of `docker` itself takes a value
// (`docker run --help`, 29.7). The test compares both sets with the installed docker.
const RUN_FLAGS = new Set(['--detach', '--disable-content-trust', '--help', '--init', '--interactive', '--no-healthcheck',
  '--oom-kill-disable', '--privileged', '--publish-all', '--quiet', '--read-only', '--rm', '--sig-proxy', '--tty', '--use-api-socket']);
const GLOBAL_FLAGS = new Set(['--debug', '--help', '--tls', '--tlsverify', '--version']);
const SHORT_FLAGS = 'ditPqDv';
const LONG_NAMES = { v: '--volume' };

const ROOT_CAPS = new Set(['ALL', 'SYS_ADMIN', 'SYS_MODULE', 'SYS_PTRACE', 'SYS_RAWIO', 'SYS_BOOT', 'DAC_READ_SEARCH', 'BPF']);
const RAW_DISK = /^\/dev(?:$|\/(?:sd|hd|vd|xvd|nvme|dm-|md|loop|mapper|disk|block|mem|kmem|port))/;
const SOCKET = /(?:^|\/)(?:docker|containerd|podman|crio)(?:\.raw)?\.sock$/;
const SYSTEM = /^\/(?:bin|boot|dev|etc|lib|lib32|lib64|opt|proc|root|run|sbin|sys|usr|var|System|Library|private\/etc|private\/var)(?:\/|$)/;
const SCRATCH = /^\/(?:dev\/(?:shm|null)|var\/tmp|(?:private\/)?var\/folders)(?:\/|$)/;
// Public files containers are routinely shown; safe only when read-only.
const READABLE = /^\/(?:usr(?:\/|$)|etc\/(?:localtime|timezone|passwd|group|hosts|resolv\.conf|ssl\/certs|ca-certificates)(?:\/|$))/;
const HOME = /^\/(?:home|Users|mnt\/[a-z]\/Users)\/[^/]+(?:\/(.+))?$/;
const HOME_CACHE = /^\.(?:(?:cache|npm|nvm|pyenv|rustup)(?:\/|$)|(?:cargo\/(?:registry|git)|gradle\/caches|m2\/repository|local\/share\/(?:pnpm|uv\/python))(?:\/|$)|claude\/(?:jobs|deliverables)\/[^/]+\/.)/;
// Projects keep their work inside ~/.local/state/<name>/, with the name written
// out. These names hold a login, a guard's records or programs the host runs.
// ~/.local/share stays out: services, shell completions and password stores live there.
const HOME_WORK = /^\.local\/state\/([\w.-]+)\/./;
const STATE_ASKS = new Set(['dcg', 'hov-guard', 'hov-router', 'mise', 'nix', 'syncthing', 'wacli']);
// Commands that start the command named in their arguments, or after -c.
const RUNNERS = new Set(['chrt', 'flock', 'ionice', 'runuser', 'script', 'setsid', 'sg', 'su', 'systemd-run', 'taskset', 'watch', 'xargs']);
// For text the reader could not resolve, and when it throws.
const RISKY_WORD = /--privileged(?!=(?:false|0|f)\b)|--use-api-socket|--pid[= ]+["']?host|--userns[= ]+["']?host|\b(?:docker|containerd|podman|crio)\.sock\b/;
const WRITTEN_MOUNT = /(?:-v|--volume|\bsource|\bsrc)[= ]*["']?(?:(~|\$HOME|\$\{HOME\})(\/[^\s"':,]*)?|(\/[^\s"':,]*))/g;

// Marks an expansion before lexing: the shared lexer ends a command at an
// unquoted ${...} or $(...).
const OPEN = '\u0001';
const CLOSE = '\u0002';
const MARK = /\u0001([^\u0002]*)\u0002/g;
const BODY = /\u0001\?(\d+)\u0002/g;

/** What mounting `source` hands over, or null when it is an ordinary folder. */
function mountRisk(source, readOnly, home) {
  const at = path.posix.normalize(source).replace(/(.)\/+$/, '$1');
  if (at === '/') return 'the whole disk (/)';
  if (SOCKET.test(at)) return `control of Docker itself (${at})`;
  if (SCRATCH.test(at) || (readOnly && READABLE.test(at))) return null;
  if (SYSTEM.test(at)) return `a system folder (${at})`;
  if (/^\/mnt\/[a-z]\/(?:Windows|Program Files[^/]*|ProgramData)(?:\/|$)/i.test(at)) return `a system folder (${at})`;
  if (/^\/mnt(?:\/[^/]+)?$/.test(at)) return `a whole drive (${at})`;
  if (at === home || /^\/(?:home|Users|mnt\/[a-z]\/Users)$/.test(at)) return `a whole home folder (${at})`;
  const other = HOME.exec(at);
  if (!other && !at.startsWith(`${home}/`)) return null;
  const inHome = at.startsWith(`${home}/`) ? at.slice(home.length + 1) : other[1];
  if (!inHome) return `a whole home folder (${at})`;
  if (!/^(?:\.|AppData(?:\/|$))/.test(inHome) || HOME_CACHE.test(inHome)) return null;
  const work = HOME_WORK.exec(inHome);
  return work && !STATE_ASKS.has(work[1]) ? null : `a folder of logins or settings (${at})`;
}

/** The risk of one option, null when it has none, or undefined when it cannot be read. */
function optionRisk(name, value, state) {
  if (value.includes(OPEN)) return ['--volume', '--mount', '--pid', '--userns', '--cap-add', '--device'].includes(name) ? undefined : null;
  if (name === '--privileged') return /^(?:false|0|f)$/i.test(value) ? null : 'full control of the machine (--privileged)';
  if (name === '--use-api-socket') return /^(?:false|0|f)$/i.test(value) ? null : 'control of Docker itself (--use-api-socket)';
  if (name === '--pid' || name === '--userns') return value === 'host' ? `the machine's own processes or users (${name}=host)` : null;
  if (name === '--cap-add') {
    return ROOT_CAPS.has(value.toUpperCase().replace(/^CAP_/, '')) ? `full control of the machine (--cap-add ${value})` : null;
  }
  if (name === '--device') return RAW_DISK.test(value) ? `a raw disk or memory (${value.split(':')[0]})` : null;
  let source;
  let readOnly;
  if (name === '--volume') {
    const parts = value.split(':');
    if (parts.length < 2) return null; // an anonymous volume
    source = parts[0];
    readOnly = (parts[2] || '').split(',').includes('ro');
  } else if (name === '--mount') {
    const fields = new Map(value.split(',').map((field) => {
      const [key, ...rest] = field.split('=');
      return [key.trim(), rest.join('=')];
    }));
    if (fields.get('type') !== 'bind') return null;
    source = fields.get('source') ?? fields.get('src') ?? '';
    readOnly = ['readonly', 'ro'].some((key) => fields.has(key) && !/^(?:false|0)$/i.test(fields.get(key)));
  } else return null;
  if (/^~(?:\/|$)/.test(source)) source = state.home + source.slice(1);
  if (/^\.{1,2}(?:\/|$)/.test(source)) {
    if (state.cwd === null) return undefined;
    source = path.posix.resolve(state.cwd, source);
  }
  return source.startsWith('/') ? mountRisk(source, readOnly, state.home) : null; // a named volume
}

/** Walks options up to the first operand; returns its index, or args.length. */
function eachOption(args, flags, visit) {
  let index = 0;
  for (; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === '--') return index + 1;
    if (arg[0] !== '-' || arg === '-') break;
    if (arg.startsWith('--')) {
      const at = arg.indexOf('=');
      const name = at === -1 ? arg : arg.slice(0, at);
      if (at !== -1) visit(name, arg.slice(at + 1));
      else if (flags.has(name)) visit(name, '');
      else visit(name, args[(index += 1)] ?? '');
      continue;
    }
    // Short options cluster: -itv /src:/dst, -v/src:/dst.
    for (let at = 1; at < arg.length; at += 1) {
      const isFlag = SHORT_FLAGS.includes(arg[at]) && !(flags === RUN_FLAGS && arg[at] === 'v');
      if (isFlag) continue;
      const value = arg.slice(at + 1).replace(/^=/, '') || (args[(index += 1)] ?? '');
      visit(LONG_NAMES[arg[at]] || `-${arg[at]}`, value);
      break;
    }
  }
  return index;
}

/** What `docker <args>` hands a container; null for nothing, undefined when unread. */
function dockerRisk(args, state) {
  let at = eachOption(args, GLOBAL_FLAGS, () => {});
  if (args[at] === 'container') at += 1;
  if (args[at] !== 'run') return null;
  const rest = args.slice(at + 1);
  let risk = null;
  let unread = false;
  const image = eachOption(rest, RUN_FLAGS, (name, value) => {
    const found = optionRisk(name, value, state);
    if (found === undefined) unread = true;
    else risk = risk || found;
  });
  // An unread word where the image should be may expand to more options.
  if (risk === null && (unread || (rest[image] || '').includes(OPEN))) return undefined;
  return risk;
}

/**
 * Replaces what the shared lexer cannot carry with a marked word: $NAME and
 * ${NAME} by name, a $(...), `...` or ( ... ) group by its place in `bodies`,
 * so each is judged where it stands. Text inside '...' is left alone.
 */
function markExpansions(script, bodies) {
  const keep = (body) => `${OPEN}?${bodies.push(body) - 1}${CLOSE}`;
  let out = '';
  let quoted = false;
  for (let index = 0; index < script.length; index += 1) {
    const char = script[index];
    const pair = char + (script[index + 1] ?? '');
    const opener = pair === '$(' || pair === '${' || (pair === "$'" && !quoted) ? pair : char;
    if (char === '\\') {
      out += pair;
      index += 1;
    } else if (opener === "$'" || (opener === "'" && !quoted)) {
      const end = contextEnd(script, index, opener);
      out += script.slice(index, end + 1);
      index = end;
    } else if (opener === '$(' || opener === '${' || opener === '`') {
      const end = contextEnd(script, index, opener);
      const body = script.slice(index + opener.length, end);
      if (opener === '${') out += OPEN + (/^[A-Za-z_]\w*(?::?[-=?][^]*)?$/.test(body) ? body : '?') + CLOSE;
      else out += /^\s*pwd(?:\s+-[PL])?\s*$/.test(body) ? `${OPEN}PWD${CLOSE}` : keep(body);
      index = end;
    } else if (char === '(' && !quoted && script[index - 1] !== '=' && script[index + 1] !== ')') {
      const end = contextEnd(script, index - 1, '$(');
      const word = keep(script.slice(index + 1, end));
      out += /[<>]/.test(script[index - 1] ?? '') ? word : ` ${word} `;
      index = end;
    } else {
      const name = char === '$' ? /^[A-Za-z_]\w*/.exec(script.slice(index + 1, index + 129)) : null;
      if (char === '"') quoted = !quoted;
      out += name ? OPEN + name[0] + CLOSE : char;
      if (name) index += name[0].length;
    }
  }
  return out;
}

/** The first risk any `docker run` in the script carries; undefined when one cannot be read. */
function classify(script, state, depth = 0) {
  if (depth > 4) return undefined;
  const bodies = [];
  const vars = state.vars;
  const known = (name) => {
    if (name === 'PWD') return state.cwd ?? undefined;
    if (name === 'HOME') return state.home;
    return vars.has(name) ? vars.get(name) : process.env[name];
  };
  const resolve = (value) => value.replace(MARK, (mark, inner) => {
    const [, name, fallback] = /^(\w*)(?::?[-=]([^]*))?/.exec(inner);
    return (name && known(name)) || (fallback ? resolve(markExpansions(fallback, [])) : mark);
  });
  let unread = false;
  const judge = (found) => {
    if (found === undefined) unread = true;
    return found || null;
  };
  const inside = (text) => judge(classify(text, { ...state, vars: new Map(vars) }, depth + 1));
  for (const words of segments(markExpansions(script, bodies))) {
    for (const word of words) {
      for (const [, body] of word.value.matchAll(BODY)) {
        const found = inside(bodies[body]);
        if (found) return found;
      }
    }
    // An unquoted $OPTS splits into words; a quoted one stays a single word.
    const tokens = words.flatMap((word) => {
      const value = resolve(word.value);
      if (value === word.value) return [word];
      return word.quoted ? [{ ...word, value }] : value.split(/\s+/).filter(Boolean).map((part) => ({ ...word, value: part }));
    });
    const shape = commandShape(tokens);
    const executable = path.posix.basename(shape.executable);
    const declares = ['export', 'declare', 'local', 'readonly', 'typeset'].includes(executable);
    if (!executable || declares) {
      for (const word of words) {
        const set = /^([A-Za-z_]\w*)=(.*)$/s.exec(word.value);
        if (set) vars.set(set[1], resolve(set[2]));
      }
      continue;
    }
    if (tokens[0].value === 'for' && tokens[1]) vars.set(tokens[1].value, `${OPEN}?${CLOSE}`);
    if (executable === 'popd' || (executable === 'cd' && shape.args.includes('-'))) {
      [state.cwd, state.before] = [state.before ?? null, null];
      continue;
    }
    if (executable === 'cd' || executable === 'pushd') {
      const to = (shape.args.find((arg) => !arg.startsWith('-')) ?? state.home).replace(/^~(?=\/|$)/, state.home);
      state.before = state.cwd;
      state.cwd = to.includes(OPEN) || (state.cwd === null && !to.startsWith('/')) ? null : path.posix.resolve(state.cwd ?? '/', to);
      continue;
    }
    let args = executable === 'docker' ? shape.args : null;
    let nested = shellPayload(shape) ?? (executable === 'eval' ? shape.args.join(' ') : null);
    if (RUNNERS.has(executable)) {
      const at = shape.args.findIndex((arg, i) => path.posix.basename(arg) === 'docker' && !/^(?:-c|docker)$/.test(shape.args[i + 1] ?? ''));
      if (at !== -1) args = shape.args.slice(at + 1);
      if (shape.args.includes('-c')) nested = shape.args[shape.args.indexOf('-c') + 1] ?? null;
    }
    const found = (args && judge(dockerRisk(args, state))) || (nested && inside(nested));
    if (found) return found;
  }
  return unread ? undefined : null;
}

/** Whether the text spells out a risky option or mount anywhere. */
function mentionsRisk(command, home) {
  return RISKY_WORD.test(command) || [...command.matchAll(WRITTEN_MOUNT)]
    .some(([, tilde, inHome = '', absolute]) => mountRisk(tilde ? home + inHome : absolute, true, home));
}

function evaluate(event, ctx) {
  if (event.tool_name && event.tool_name !== 'Bash' && event.tool_name !== 'Monitor') return null;
  const command = event.tool_input?.command;
  if (typeof command !== 'string' || !hasTokenSpan(command, 'docker') || !hasTokenSpan(command, 'run')) return null;
  let risk;
  try {
    const pieces = ctx && ctx.getExecutedPieces ? ctx.getExecutedPieces() : executedPieces(command);
    const state = { cwd: typeof event.cwd === 'string' && event.cwd ? event.cwd : null, home: os.homedir(), vars: new Map() };
    let unread = false;
    for (const piece of pieces) {
      const found = classify(piece.text, state);
      if (found === undefined) unread = true;
      risk = risk || found;
    }
    if (!risk && !unread) return null;
  } catch {
    // Unreadable text: judged by its words below.
  }
  if (!risk && !mentionsRisk(command, os.homedir())) return null;
  return askShell(
    `This docker run would give the container ${risk || 'more of the machine than an ordinary one, as far as the command can be read'}. ` +
    'Human approval is required for the exact Bash command even under bypassPermissions. ' +
    'A container that gets only a project or scratch folder starts without a prompt.',
    event
  );
}

function run(rawInput) {
  try {
    const input = JSON.parse(rawInput);
    setDenyContext({
      guard: 'docker-run-guard', cwd: input.cwd, sessionId: input.session_id, agentId: input.agent_id,
      tool: input.tool_name || 'Bash', command: input.tool_input?.command,
    });
    return evaluate(input) || rawInput;
  } catch { return rawInput; }
}

if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { if (data.length < 1024 * 1024) data += chunk; });
  process.stdin.on('end', () => { writeHookOutput(run(data), data); process.exit(0); });
}
module.exports = { evaluate, run, RUN_FLAGS, GLOBAL_FLAGS, SHORT_FLAGS };
