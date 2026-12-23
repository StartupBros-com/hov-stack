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
const bash = (command, cwd = '/tmp/work') => ({ permission_mode: 'bypassPermissions', tool_name: 'Bash', cwd, tool_input: { command } });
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
  ],
  'own processes or users': ['docker run --pid=host alpine', 'docker run --pid host alpine', 'docker run --userns=host alpine'],
  'a raw disk or memory': ['docker run --device /dev/sda alpine', 'docker run --device=/dev/nvme0n1:/dev/x:r alpine', 'docker run --device /dev alpine'],
  'the whole disk': [
    'docker run -v /:/host alpine', 'docker run -v/:/host alpine', 'docker run -itv /:/host:ro alpine', 'docker run --volume=/:/host alpine',
    'docker run --mount type=bind,source=/,target=/host alpine', 'docker run --mount "type=bind,src=/,dst=/h,readonly" alpine',
    'R=/; docker run -v $R:/host alpine', 'R=/; docker run -v ${R}:/host alpine', 'cd / && docker run -v "$(pwd)":/host alpine',
    'cd /; docker run -v .:/host alpine', 'docker run -v /tmp/../:/host alpine', 'docker run -v //:/host alpine',
  ],
  'control of Docker itself': [
    'docker run -v /var/run/docker.sock:/var/run/docker.sock alpine', 'docker run -v /run/docker.sock:/s:ro alpine',
    'docker run --mount type=bind,source=/var/run/docker.sock,target=/s alpine', 'docker run --use-api-socket alpine',
    'S=/var/run/docker.sock\ndocker run -v "$S:$S" alpine',
  ],
  'a system folder': [
    'docker run -v /etc:/etc alpine', 'docker run -v /etc/passwd:/etc/passwd alpine', 'docker run -v /var/lib/docker:/d alpine',
    'docker run -v /root/.ssh:/s:ro alpine', 'docker run -v /usr/local/bin:/b alpine', 'docker run -v /proc:/p:ro alpine',
  ],
  'a whole drive': ['docker run -v /mnt/c:/c alpine', 'docker run -v /mnt:/m:ro alpine'],
  'a whole home folder': [
    'docker run -v ~:/h alpine', 'docker run -v "$HOME":/h alpine', 'docker run -v ${HOME}/:/h alpine', 'docker run -v /home/someone:/h alpine',
    'cd && docker run -v "$PWD":/h alpine', 'cd ~ && docker run -v $(pwd):/h alpine', 'cd ~/a && docker run -v ..:/h alpine',
  ],
  'a folder of logins or settings': [
    'docker run -v ~/.ssh:/s:ro alpine', 'docker run -v $HOME/.aws/credentials:/c:ro alpine', 'docker run -v ~/.claude:/c alpine',
    'docker run -v ~/.claude/settings.json:/c alpine', 'docker run -v ~/.config/tool:/c alpine', 'docker run -v ~/.bashrc:/c alpine',
    'docker run -v ~/.local/bin:/c alpine', 'docker run -v ~/.claude/jobs:/c alpine',
  ],
  'as far as the command can be read': [
    'ARGS=(--rm --privileged); docker run "${ARGS[@]}" alpine', 'docker run -v "$(dirname /etc/x)":/e -e S=/var/run/docker.sock alpine',
  ],
};
const PASSES = [
  'docker run hello-world', 'docker run --rm -it alpine sh', 'docker run --rm -v "$(pwd)":/w -w /w texlive/texlive pdflatex main.tex',
  'docker run --rm -v $(pwd):/w alpine ls', 'docker run --rm -v "$PWD":/w alpine', 'docker run --rm -v .:/w alpine', 'docker run -v ./out:/w alpine',
  'B=/tmp/build; docker run --rm -v "$B":/w -v $B/x:/y alpine make', 'docker run -v ~/SITES/app:/app node:24 pnpm test',
  'docker run -v ~/.claude/jobs/abc/tmp/build:/w alpine', 'docker run -v ~/.cache/huggingface:/root/.cache/huggingface img',
  'docker run -v pgdata:/var/lib/postgresql/data -e POSTGRES_PASSWORD=x -p 5432:5432 -d postgres:17', 'docker run -v /data alpine',
  'docker run --mount type=volume,source=x,target=/y alpine', 'docker run --mount type=tmpfs,target=/y alpine',
  'docker run -v /etc/localtime:/etc/localtime:ro alpine', 'docker run -v /etc/passwd:/etc/passwd:ro -u 1000:1000 alpine',
  'docker run --device /dev/kvm --group-add 992 emu', 'docker run --gpus all --ipc=host --shm-size 8g cuda', 'docker run --network host alpine',
  'docker run --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges alpine', 'docker run --privileged=false alpine',
  'docker run --tmpfs /run --tmpfs /var/run alpine', 'docker run -v /dev/shm:/dev/shm alpine', 'docker run --name privileged alpine',
  // After the image, words belong to the program inside.
  'docker run alpine sh -c "ls -v /:/x --privileged"', 'docker run alpine --privileged', 'docker run -- alpine -v /:/x',
  'docker run -v "$SRC":/x alpine', 'docker run --name "$(date +%s)" alpine', 'docker run "$IMG" --version', 'for f in a b; do docker run -v /tmp/$f:/x alpine; done',
  // Not a docker run.
  'docker ps', 'docker compose up -d', 'docker build -t run .', 'docker exec c run --privileged', 'docker logs run', 'docker rm -v x',
  "echo 'docker run --privileged alpine'", 'rg "docker run -v /:/host" docs/', 'git commit -m "docker run --privileged now asks"',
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
