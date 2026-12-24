'use strict';
const { test } = require('node:test');
const assert = require('node:assert');
const os = require('node:os');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { runHook, assertQuietPassThrough } = require('./lib/harness');
const { evaluate, RUN_FLAGS, GLOBAL_FLAGS, SHORT_FLAGS } = require('../PreToolUse/docker-run-guard');
const HOOK = 'PreToolUse/docker-run-guard.js';
const INTEGRATED = 'PreToolUse/whatsapp-guard.js';
const HOME = os.homedir();
// Classification is read in default mode; bypass-ask.test.js covers bypass mode.
const bash = (command, cwd = '/tmp/work') => ({ permission_mode: 'default', tool_name: 'Bash', cwd, tool_input: { command } });
const reason = (command, cwd) => {
  const out = evaluate(bash(command, cwd));
  if (out === null) return null;
  const { permissionDecision, permissionDecisionReason } = JSON.parse(out).hookSpecificOutput;
  assert.strictEqual(permissionDecision, 'ask', command);
  return permissionDecisionReason;
};

const ASKS = {
  'full control of the machine': [
    'docker run --privileged alpine', 'docker run --rm -it --privileged=true alpine sh', 'docker run --cap-add ALL alpine',
    'docker run --cap-add=SYS_ADMIN alpine', 'docker run --cap-add cap_sys_module alpine',
    'docker container run --privileged alpine', 'docker -H tcp://h:1 --debug run --privileged alpine',
    'sudo docker run --privileged alpine', 'timeout 60 docker run --privileged alpine', '/usr/bin/docker run --privileged alpine',
    'X=1 docker run --privileged alpine', 'ls && docker run --privileged alpine', 'bash -c "docker run --privileged alpine"',
    'id=$(docker run -d --privileged alpine)', 'docker run --name "$N" --privileged alpine', 'OPTS="--rm --privileged"; docker run $OPTS alpine',
    "eval 'docker run --privileged alpine'", "bash <<'EOF'\ndocker run --privileged alpine\nEOF", 'docker run \\\n  --rm \\\n  --privileged alpine',
    'docker run -e "X=$(date -d "(1 day)")" --privileged alpine', '(cd /tmp && docker run --privileged alpine) | tee log',
    'D=docker; (true; $D run --privileged alpine)', 'x=`docker run --privileged alpine`', 'diff <(docker run --privileged alpine) f',
    'flock /tmp/l docker run --privileged alpine', 'setsid docker run --privileged alpine', 'ionice -c3 docker run --privileged alpine',
    'ionice -c 3 docker run --privileged alpine', 'systemd-run --user --scope docker run --privileged alpine',
    'xargs -n1 docker run --privileged alpine', 'sg docker -c "docker run --privileged alpine"', 'taskset -c 0 docker run --privileged alpine',
  ],
  'own processes or users': ['docker run --pid=host alpine', 'docker run --pid host alpine', 'docker run --userns=host alpine'],
  'a raw disk or memory': ['docker run --device /dev/sda alpine', 'docker run --device=/dev/nvme0n1:/dev/x:r alpine', 'docker run --device /dev alpine'],
  'the whole disk': [
    'docker run -v /:/host alpine', 'docker run -v/:/host alpine', 'docker run -itv /:/host:ro alpine', 'docker run --volume=/:/host alpine',
    'docker run --mount type=bind,source=/,target=/host alpine', 'docker run --mount "type=bind,src=/,dst=/h,readonly" alpine',
    'R=/; docker run -v $R:/host alpine', 'R=/; docker run -v ${R}:/host alpine', 'cd / && docker run -v "$(pwd)":/host alpine',
    'cd /; docker run -v .:/host alpine', 'cd /; (docker run -v .:/host alpine)', 'export R=/; docker run -v $R:/host alpine',
    'docker run -v ${NOT_SET_ANYWHERE:-/}:/host alpine', 'docker run -e PORT=$((PORT+1)) -v /:/h alpine', 'docker run -v /tmp/../:/host alpine', 'docker run -v //:/host alpine',
  ],
  'control of Docker itself': [
    'docker run -v /var/run/docker.sock:/var/run/docker.sock alpine', 'docker run -v /run/docker.sock:/s:ro alpine',
    'docker run --mount type=bind,source=/var/run/docker.sock,target=/s alpine', 'docker run --use-api-socket alpine',
    'S=/var/run/docker.sock\ndocker run -v "$S:$S" alpine',
  ],
  'a system folder': [
    'docker run -v /etc:/etc alpine', 'docker run -v /etc/passwd:/etc/passwd alpine', 'docker run -v /var/lib/docker:/d alpine',
    'docker run -v /root/.ssh:/s:ro alpine', 'docker run -v /usr/local/bin:/b alpine', 'docker run -v /proc:/p:ro alpine',
    'docker run --rm -p $((8000+1)):80 -v /etc:/etc nginx', 'pushd /etc; docker run -v .:/w alpine', 'docker run -v /mnt/c/Windows:/w alpine',
    'docker run -v "/mnt/c/Program Files/x":/w alpine', 'docker run --mount type=bind,src=/etc/hosts,dst=/etc/hosts alpine',
    'docker run --mount type=bind,src=/etc/hosts,dst=/etc/hosts,readonly=false alpine',
    ...['bin', 'boot', 'dev', 'lib', 'lib64', 'opt', 'root', 'run', 'sbin', 'sys', 'usr', 'var', 'System', 'Library', 'private/etc'].map((d) => `docker run -v /${d}:/x alpine`),
  ],
  'a whole drive': ['docker run -v /mnt/c:/c alpine', 'docker run -v /mnt:/m:ro alpine'],
  'a whole home folder': [
    'docker run -v ~:/h alpine', 'docker run -v "$HOME":/h alpine', 'docker run -v ${HOME}/:/h alpine', 'docker run -v /home/someone:/h alpine',
    'docker run -v /home:/h alpine', 'docker run -v /mnt/c/Users:/h alpine', 'docker run -v /mnt/c/Users/bob:/h alpine', 'docker run -v "${NOT_SET_ANYWHERE:-$HOME}":/h alpine',
    'cd && docker run -v "$PWD":/h alpine', 'cd ~ && docker run -v $(pwd):/h alpine', 'cd ~/a && docker run -v ..:/h alpine',
  ],
  'a folder of logins or settings': [
    'docker run -v ~/.ssh:/s:ro alpine', 'docker run -v $HOME/.aws/credentials:/c:ro alpine', 'docker run -v ~/.claude:/c alpine',
    'docker run -v ~/.claude/settings.json:/c alpine', 'docker run -v ~/.config/tool:/c alpine', 'docker run -v ~/.bashrc:/c alpine',
    'docker run -v ~/.local/bin:/c alpine', 'docker run -v ~/.claude/jobs:/c alpine',
    'docker run -v ~/.claude/jobs/abc:/c alpine', 'docker run -v ~/.cargo:/c alpine', 'docker run -v ~/.local/share:/c alpine',
    'docker run -v ~/.local/state/a-project:/c alpine', 'docker run -v ~/.claude/deliverables:/c alpine',
    'docker run -v ~/.local/state/a-project/../wacli/store:/c alpine',
    'docker run -v ~/.local/share/systemd/user:/c alpine', 'docker run -v ~/.local/share/a-tool/auth.json:/c:ro alpine',
    'docker run -v ~/.local/share/uv/credentials:/c:ro alpine',
    ...['dcg', 'hov-guard', 'hov-router', 'mise', 'nix', 'syncthing', 'wacli'].map((d) => `docker run -v ~/.local/state/${d}/x:/c alpine`),
    'docker run -v /home/someone/.ssh:/s alpine', 'docker run -v /mnt/c/Users/bob/AppData/Roaming:/s alpine',
    ...['.gnupg', '.kube', '.secrets', '.claude.json', '.zprofile', '.a-tool-made-tomorrow'].map((d) => `docker run -v ~/${d}:/x:ro alpine`),
  ],
  'as far as the command can be read': [
    'for n in wacli; do docker run -v ~/.local/state/$n/store:/s alpine; done',
    'ARGS=(--rm --privileged); docker run "${ARGS[@]}" alpine', 'docker run -v "$(dirname /etc/x)":/e -e S=/var/run/docker.sock alpine',
    'V=(-v ~/.ssh:/s); docker run "${V[@]}" alpine', 'V=(--mount type=bind,src=$HOME,dst=/h); docker run "${V[@]}" alpine',
  ],
};
const PASSES = [
  'docker run hello-world', 'docker run --rm -it alpine sh', 'docker run --rm -v "$(pwd)":/w -w /w texlive/texlive pdflatex main.tex',
  'docker run --rm -v $(pwd):/w alpine ls', 'docker run --rm -v "$PWD":/w alpine', 'docker run --rm -v .:/w alpine', 'docker run -v ./out:/w alpine',
  'B=/tmp/build; docker run --rm -v "$B":/w -v $B/x:/y alpine make', 'docker run -v ~/SITES/app:/app node:24 pnpm test',
  'docker run -v ~/.claude/jobs/abc/tmp/build:/w alpine', 'docker run -v ~/.claude/deliverables/lab/paper:/w alpine',
  'P=$HOME/.local/state/a-project/packets/1; docker run --rm -v "$P:/in:ro" alpine', 'docker run -v ~/.local/state/a-project/$RUN:/w alpine', 'docker run -v ~/.local/share/uv/python:/p:ro alpine', 'docker run -v ~/.cache/huggingface:/root/.cache/huggingface img',
  'docker run -v pgdata:/var/lib/postgresql/data -e POSTGRES_PASSWORD=x -p 5432:5432 -d postgres:17', 'docker run -v /data alpine',
  'docker run --mount type=volume,source=x,target=/y alpine', 'docker run --mount type=tmpfs,target=/y alpine',
  'docker run -v /etc/localtime:/etc/localtime:ro alpine', 'docker run -v /etc/passwd:/etc/passwd:ro -u 1000:1000 alpine',
  'docker run --device /dev/kvm --group-add 992 emu', 'docker run --gpus all --ipc=host --shm-size 8g cuda', 'docker run --network host alpine',
  'docker run --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges alpine', 'docker run --privileged=false alpine',
  'docker run --tmpfs /run --tmpfs /var/run alpine', 'docker run -v /dev/shm:/dev/shm alpine', 'docker run --name privileged alpine',
  // An unread mount beside harmless ones, and folders a group or popd left again.
  'docker run -v "$(mktemp -d)":/w -v /etc/localtime:/etc/localtime:ro -v /dev/shm:/dev/shm -v /var/tmp/c:/c -v /usr/share/fonts:/f:ro alpine',
  '(cd ~ && ls); docker run --rm -v "$PWD":/w alpine', 'pushd /etc; cat hosts; popd; docker run --rm -v .:/w alpine',
  'cd /etc; cd -; docker run -v "$PWD":/w alpine', 'cd -; docker run -v .:/w alpine', 'docker run --rm -p $((8000+1)):80 -v /tmp/x:/x nginx',
  'docker run --mount type=bind,src=/etc/hosts,dst=/etc/hosts,readonly alpine', 'docker run -v ~/.cargo/registry:/r alpine',
  'docker run -v "${OUT:-/tmp/out}":/o alpine', 'flock /tmp/docker.lock docker run --rm alpine', 'xargs -n1 docker run --rm alpine < names',
  'docker run -v /mnt/data/set:/d alpine', 'docker run -v /home/someone/project:/p alpine',
  // After the image, words belong to the program inside.
  'docker run alpine sh -c "ls -v /:/x --privileged"', 'docker run alpine --privileged', 'docker run -- alpine -v /:/x',
  'docker run -v "$SRC":/x alpine', 'docker run --name "$(date +%s)" alpine', 'docker run "$IMG" --version', 'for f in a b; do docker run -v /tmp/$f:/x alpine; done',
  // Not a docker run.
  'docker ps', 'docker compose up -d', 'docker build -t run .', 'docker exec c run --privileged', 'docker logs run', 'docker rm -v x',
  "echo 'docker run --privileged alpine'", 'rg "docker run -v /:/host" docs/', 'git commit -m "docker run --privileged now asks"',
  "git commit -m 'guard: `docker run --privileged` now asks'", "gh pr create --title x --body 'now `docker run -v /:/h` asks, $(docker run --privileged a) too'",
  "# don't docker run --privileged here\ndocker ps", "gh pr create --body \"$(cat <<'EOF'\nit's (docker run --privileged)\nEOF\n)\"",
  "cat > n.md <<'EOF'\ndocker run --privileged alpine\nEOF", 'grep -c privileged f; docker images | grep run',
];

test('a container that would get the machine, Docker, a system folder or logins asks, and the prompt says which', () => {
  for (const [says, commands] of Object.entries(ASKS)) {
    for (const command of commands) assert.ok(reason(command)?.includes(says), `${command}\n  got: ${reason(command)}`);
  }
});

test('ordinary containers, words after the image, and mentions pass', () => {
  for (const command of PASSES) assert.strictEqual(reason(command), null, command);
  assert.match(reason('docker run -v .:/w alpine', HOME), /a whole home folder/);
  assert.match(reason('docker run -v "$(pwd)":/w alpine', '/etc/nginx'), /a system folder/);
});

test('every root-like capability, socket and disk is on its list', () => {
  for (const cap of ['ALL', 'SYS_ADMIN', 'SYS_MODULE', 'SYS_PTRACE', 'SYS_RAWIO', 'SYS_BOOT', 'DAC_READ_SEARCH', 'BPF']) {
    assert.match(reason(`docker run --cap-add ${cap} alpine`) ?? '', /full control of the machine/, cap);
  }
  for (const socket of ['/run/containerd/containerd.sock', '/run/user/1000/podman/podman.sock', '/run/crio/crio.sock', '/tmp/x/docker.raw.sock']) {
    assert.match(reason(`docker run -v ${socket}:/s alpine`) ?? '', /control of Docker itself/, socket);
  }
  for (const disk of ['sda1', 'hda', 'vda', 'xvda', 'nvme0n1', 'dm-0', 'md0', 'loop0', 'mapper/x', 'disk/by-id/x', 'block', 'mem', 'kmem', 'port']) {
    assert.match(reason(`docker run --device /dev/${disk} alpine`) ?? '', /a raw disk or memory/, disk);
  }
});

test('text the guard cannot read asks only when it spells out a risk, and hostile nesting stays quick', () => {
  const broken = { getExecutedPieces() { throw new Error('fixture'); } };
  assert.match(evaluate(bash('docker run --privileged alpine'), broken) ?? '', /"ask"/);
  assert.match(evaluate(bash('docker run -v ~/.ssh:/s alpine'), broken) ?? '', /"ask"/);
  assert.strictEqual(evaluate(bash('docker run --rm --privileged=false -v /tmp/x:/x alpine'), broken), null);
  const deep = (inner) => '$('.repeat(9) + inner + ')'.repeat(9);
  assert.match(reason(`echo ${deep('docker run --privileged alpine')}`) ?? '', /as far as the command can be read/);
  assert.strictEqual(reason(`echo ${deep('docker run alpine')}`), null);
  process.env.DOCKER_GUARD_TEST_DIR = '/etc';
  try { assert.match(reason('docker run -v $DOCKER_GUARD_TEST_DIR:/e alpine') ?? '', /a system folder/); } finally { delete process.env.DOCKER_GUARD_TEST_DIR; }
  for (const unit of ['$(', '${A:-', '(', '"$(', '`', '$((']) {
    const started = process.hrtime.bigint();
    reason(`docker run ${unit.repeat(8000)} alpine`);
    const ms = Number(process.hrtime.bigint() - started) / 1e6;
    assert.ok(ms < 2500, `${unit} took ${Math.round(ms)} ms`);
  }
});

test('the registered hook asks for the risky form, stays quiet for the ordinary one, and settings no longer ask for every run', async () => {
  for (const hook of [HOOK, INTEGRATED]) {
    const risky = await runHook(hook, bash('docker run --rm -v /:/host alpine'));
    assert.strictEqual(JSON.parse(risky.stdout).hookSpecificOutput.permissionDecision, 'ask');
    assertQuietPassThrough(await runHook(hook, bash('docker run --rm -v "$(pwd)":/w alpine ls')));
  }
  for (const input of [{ tool_name: 'Read', tool_input: { command: 'docker run --privileged x' } }, { tool_name: 'Bash', tool_input: {} }, 'not-json']) {
    assertQuietPassThrough(await runHook(HOOK, input));
  }
  const { permissions } = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../../settings.json'), 'utf8'));
  const rules = (list) => permissions[list].filter((rule) => /docker (?:container )?run/.test(rule));
  assert.deepStrictEqual(rules('allow'), []);
  assert.deepStrictEqual(rules('ask'), ['Bash(docker run *--privileged*)', 'Bash(docker run *docker.sock*)', 'Bash(docker run * /:/*)']);
});

test('any docker run asks while this guard cannot load', () => {
  const wrapper = path.resolve(__dirname, '../PreToolUse/whatsapp-guard.js');
  const run = (command) => {
    const source = `const Module = require('node:module'); const load = Module._load; Module._load = function (request, ...rest) { if (request === './docker-run-guard') throw new Error('fixture'); return load.call(this, request, ...rest); }; process.stdout.write(require(${JSON.stringify(wrapper)}).run(${JSON.stringify(JSON.stringify(bash(command)))}));`;
    return spawnSync(process.execPath, ['-e', source], { encoding: 'utf8' }).stdout;
  };
  assert.match(run('docker run --rm alpine true'), /"permissionDecision":"ask"/);
  assert.match(run('docker \\\n  run --cap-add SYS_ADMIN alpine'), /"permissionDecision":"ask"/);
  assert.doesNotMatch(run('docker ps'), /permissionDecision/);
});

// A valueless option read as taking a value would swallow the word after it.
const help = (args) => {
  const out = spawnSync('docker', [...args, '--help'], { encoding: 'utf8', timeout: 20000 });
  return out.status === 0 ? out.stdout : '';
};
test('the valueless options match the installed docker', { skip: !help(['run']) && 'docker is not installed' }, () => {
  for (const [args, flags, short] of [[['run'], RUN_FLAGS, 'ditPq'], [[], GLOBAL_FLAGS, 'Dv']]) {
    const lines = help(args).split('\n').map((line) => /^\s+(?:-(\w), )?(--[\w-]+)(?: (\S+))?(?:\s{2,}|\s*$)/.exec(line)).filter(Boolean);
    assert.ok(lines.length > 5, 'options parsed');
    const own = args.length ? lines : lines.filter((line) => line.index === 0);
    assert.deepStrictEqual(own.filter((m) => !m[3] && !flags.has(m[2])).map((m) => m[2]), [], 'a valueless option is missing');
    assert.deepStrictEqual(own.filter((m) => m[3] && flags.has(m[2])).map((m) => m[2]), [], 'an option that takes a value is listed as valueless');
    for (const m of own) if (m[1] && !m[3]) assert.ok(short.includes(m[1]) && SHORT_FLAGS.includes(m[1]), m[1]);
  }
});

test('a Monitor command is judged like the same Bash command', async () => {
  for (const hook of [HOOK, INTEGRATED]) {
    const res = await runHook(hook, { ...bash('docker run --privileged alpine'), tool_name: 'Monitor' });
    assert.strictEqual(JSON.parse(res.stdout || '{}').hookSpecificOutput?.permissionDecision, 'ask', hook);
  }
});
