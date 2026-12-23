/**
 * Docker run ask floor, called by the already-registered WhatsApp guard, beside
 * the Discord and Resend ones. An ordinary container starts without a prompt.
 * This asks when `docker run` would hand the container
 * - full control of the machine: --privileged, the host's process or user
 *   namespace, a capability that amounts to root, or a raw disk;
 * - Docker itself: its socket, or --use-api-socket;
 * - a system folder, a whole drive, or the whole home folder;
 * - a folder in the home folder that holds logins, shell startup files or
 *   agent settings.
 * It replaced a `Bash(docker run:*)` ask rule that stopped every container.
 * Three ask rules in settings.json (--privileged, docker.sock, a mount of /)
 * stay as the net for a session whose hooks cannot run at all.
 *
 * $NAME, $(pwd), ~ and a leading `cd` are followed when the same command (or
 * the hook's environment) sets them to plain text. When an option or a mount
 * still cannot be read, only a risky word elsewhere in the command asks, so
 * `-v "$SRC":/x` with SRC computed at run time passes. Also outside it:
 * docker create, docker compose, docker run over ssh, --volumes-from, symlinks
 * to a system folder, and a container given a project folder, which it can
 * change as freely as the agent can. A floor for ordinary calls, not a sandbox.
 */
'use strict';

const os = require('node:os');
const path = require('node:path');
const { segments, commandShape, shellPayload } = require('./whatsapp-guard');
const { ask } = require('../lib/pretooluse-decision');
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
const PRIVATE = /^\.(?:ssh|gnupg|aws|azure|kube|docker|config|claude|codex|gemini|netrc|git-credentials|gitconfig|npmrc|pypirc|bashrc|bash_profile|profile|zshrc|zshenv|local$|local\/bin)(?:\/|$)/;
const JOB_SCRATCH = /^\.claude\/jobs\/[^/]+\/./;
// For text the reader could not resolve, and when it throws.
const RISKY_TEXT = /--privileged|--use-api-socket|--pid[= ]+["']?host|--userns[= ]+["']?host|\b(?:docker|containerd|podman)\.sock\b|(?:-v|--volume|source|src)[= ]*["']?\/(?::|,|["'\s]|(?:etc|root|boot|proc|sys|var|usr|dev)\b)/;

// Marks an expansion before lexing: the shared lexer ends a command at an
// unquoted ${...} or $(...).
const OPEN = '\u0001';
const CLOSE = '\u0002';
const MARK = /\u0001([^\u0002]*)\u0002/g;

/** What mounting `source` hands over, or null when it is an ordinary folder. */
function mountRisk(source, readOnly, home) {
  const at = path.posix.normalize(source).replace(/(.)\/+$/, '$1');
  if (at === '/') return 'the whole disk (/)';
  if (SOCKET.test(at)) return `control of Docker itself (${at})`;
  if (SCRATCH.test(at) || (readOnly && READABLE.test(at))) return null;
  if (SYSTEM.test(at)) return `a system folder (${at})`;
  if (/^\/mnt(?:\/[^/]+)?$/.test(at)) return `a whole drive (${at})`;
  if (at === home || /^\/(?:home|Users)(?:\/[^/]+)?$/.test(at)) return `a whole home folder (${at})`;
  if (!at.startsWith(`${home}/`)) return null;
  const inHome = at.slice(home.length + 1);
  return PRIVATE.test(inHome) && !JOB_SCRATCH.test(inHome) ? `a folder of logins or settings (${at})` : null;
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

function markExpansions(script, bodies) {
  let text = script
    .replace(/\$\(\s*pwd(?:\s+-[PL])?\s*\)|`pwd`/g, `${OPEN}PWD${CLOSE}`)
    .replace(/\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)/g, (_, braced, bare) => OPEN + (braced || bare) + CLOSE);
  for (let before = ''; before !== text;) {
    before = text;
    text = text.replace(/\$\(([^()]*)\)|`([^`]*)`|\$\{[^{}]*\}/g, (_, body, ticked) => {
      if (body || ticked) bodies.push(body || ticked);
      return `${OPEN}?${CLOSE}`;
    });
  }
  return text;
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
  const resolve = (value) => value.replace(MARK, (mark, name) => known(name) ?? mark);
  let unread = false;
  const judge = (found) => {
    if (found === undefined) unread = true;
    return found || null;
  };
  for (const words of segments(markExpansions(script, bodies))) {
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
    if (executable === 'cd' || executable === 'pushd') {
      const to = (shape.args.find((arg) => !arg.startsWith('-')) ?? state.home).replace(/^~(?=\/|$)/, state.home);
      state.cwd = to.includes(OPEN) || (state.cwd === null && !to.startsWith('/')) ? null : path.posix.resolve(state.cwd ?? '/', to);
      continue;
    }
    const nested = shellPayload(shape) ?? (executable === 'eval' ? shape.args.join(' ') : null);
    const found = executable === 'docker' ? judge(dockerRisk(shape.args, state))
      : nested ? judge(classify(nested, { ...state, vars: new Map(vars) }, depth + 1)) : null;
    if (found) return found;
  }
  for (const body of bodies) {
    if (!body.includes('docker')) continue;
    const found = judge(classify(body, { ...state, vars: new Map(vars) }, depth + 1));
    if (found) return found;
  }
  return unread ? undefined : null;
}

function evaluate(event, ctx) {
  if (event.tool_name && event.tool_name !== 'Bash') return null;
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
  if (!risk && !RISKY_TEXT.test(command)) return null;
  return ask(
    `This docker run would give the container ${risk || 'more of the machine than an ordinary one, as far as the command can be read'}. ` +
    'Human approval is required for the exact Bash command even under bypassPermissions. ' +
    'A container that gets only a project or scratch folder starts without a prompt.'
  );
}

function run(rawInput) {
  try { return evaluate(JSON.parse(rawInput)) || rawInput; } catch { return rawInput; }
}

if (require.main === module) {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { if (data.length < 1024 * 1024) data += chunk; });
  process.stdin.on('end', () => { writeHookOutput(run(data), data); process.exit(0); });
}
module.exports = { evaluate, run, mountRisk, RUN_FLAGS, GLOBAL_FLAGS, SHORT_FLAGS };
