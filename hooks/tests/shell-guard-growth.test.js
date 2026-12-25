'use strict';
/**
 * No Bash guard's time may grow faster than the command it reads. When the hook runs out of
 * time, Claude Code refuses the command whatever it is (`onFailure: block`), and before 2.1.295
 * it ran the command unchecked. Each shape below once grew far faster than its length, in the
 * old guards or in a draft of the new ones, some to seconds at under 200 characters (#405).
 * shell-guard-scanners.test.js checks the answers.
 */

const { test } = require('node:test');
const assert = require('node:assert');
const vm = require('node:vm');
require('./lib/harness'); // sandboxes HOME: a denial writes a papercut record
const { assertPerfScaling } = require('./lib/perf-guard');
const { measureCpu } = require('./lib/timing');

for (const name of Object.keys(process.env)) if (/^(?:ALLOW_|GIT_|HOOK_)/.test(name)) delete process.env[name];

const LIMIT_MS = 10000; // a third of the hook's timeout

// What is repeated, between what, and how long the smaller of the two commands is.
const SHAPES = {
  'git-guard': [
    ['quoted global options', 'git ', '-C "$d" ', 'reset --hard', 4000],
    ['git lines', '', 'git status -s\n', '', 16000],
    ['cd and git lines', '', 'cd /tmp/a && git status\n', '', 4000],
    ['a cd chain', '', 'cd a;', 'git status', 30000],
    ['case arms', 'case $x in\n', ' a) git status;;\n', 'esac\n', 16000],
    ['case arms that lead to no git', 'git status', ';;a)sudo -', '', 8000],
    ['case arms that assign', 'git status\n', ';;a) x=', '', 8000],
    ['blank lines', 'git status', '\n', 'x', 30000],
    ['spaces', 'git', ' ', 'x', 30000],
    ['runners with options', 'git status; export ', 'sudo\n-R d\n', '', 8000],
    ['separators in one value', 'ALLOW_X=1; git status', ';x=', '', 30000],
    ['gh api calls', 'git status; y', '|gh\napi=l', '\n', 30000],
    ['a long cluster of flags', 'git branch -', 'dl', '0', 30000],
    ['heredocs nothing closes', 'git status ', '<<A\n0', '', 8000],
    ['values in function bodies', 'git x; ', 'f(){x={', '', 16000],
    ['cd between git commands', '', 'cd a;git s;', '', 16000],
    ['cd and back between commands that ask for the folder', '', 'cd a;cd ..;git show h:x >y;', '', 30000],
    ['cd and back in a folder with a long name', `cd /${'a'.repeat(16000)};`, 'cd a;cd ..;git show h:x >y;', '', 4000],
    ['pushes to main before an escape', 'cd $x; ', 'git push origin main;', 'ALLOW_MAIN_COMMIT=1 true', 30000],
    ['trailers with no vendor', 'git commit -m x ', "'CO-AUTHORED-BY:<Z' ", '', 8000],
  ],
  'runner-guard': [
    ['systemctl flags', 'systemctl ', '--user ', 'restart x', 30000],
    ['kill -s', 'kill ', '-s ', 'x', 30000],
    ['kill -s before a target', 'kill ', '-s ', '-- -1a -2', 30000],
    ['kill inside a path', 'n', '/kill -n k', '', 30000],
    ['a long path', '', '/usr/bin/', 'kill x -1', 30000],
    ['systemctl restart', '', 'systemctl restart ', '', 30000],
    ['systemctl as a flag', 'systemctl ', '-systemctl ', '', 30000],
  ],
  'whatsapp-guard': [
    ['wacli assignments', 'wacli; c', '\nw=c', '', 4000],
    ['wacli substitutions', 'wacli (', '\na=${', '}', 8000],
    ['wacli separators', 'wacli\n', '&c=&', '', 4000],
    ['wacli eval', 'wacli; ', 'eval $( ', '', 12000],
    ['discord-cli flags', '`', 'discord-cli --t .', '', 30000],
  ],
};

// The shapes that one repeated piece cannot make: how each is built, and its smaller length.
const BUILT = {
  'git-guard': [
    ['heredocs with names of their own', (size) => {
      let command = 'git status\n';
      for (let i = 0; command.length < size; i++) command += `<<A${i}\nA${i}\n`;
      return command;
    }, 30000],
    ['spaces after values in function bodies', (size) => `git x; ${'f(){x={'.repeat(size / 14)}${' '.repeat(size / 2)}x`, 30000],
  ],
};

for (const [guard, repeated] of Object.entries(SHAPES)) {
  const shapes = repeated.map(([name, before, unit, after, length]) => {
    const build = (size) => before + unit.repeat(Math.ceil(size / unit.length)) + after;
    return [name, build, length];
  });
  const { run } = require(`../PreToolUse/${guard}.js`);
  // A script's timeout also stops a pattern that is backtracking, so a guard that would
  // never finish fails here instead of hanging the suite.
  let input = '';
  globalThis.__runGuard = () => run(input);
  const script = new vm.Script('__runGuard()');
  const answer = (command) => {
    input = JSON.stringify({ session_id: 's', cwd: '/tmp', tool_name: 'Bash', hook_event_name: 'PreToolUse', tool_input: { command } });
    globalThis.__runGuard = () => run(input);
    return script.runInThisContext({ timeout: LIMIT_MS });
  };
  for (const [name, build, length] of shapes.concat(BUILT[guard] || [])) {
    test(`${guard}: time grows with the command, not faster: ${name}`, () => {
      const commands = new Map([length, 4 * length].map((size) => [size, build(size)]));
      for (const command of commands.values()) assert.ok(command.length < 131072, 'Linux runs no longer command');
      answer(commands.get(length));
      assertPerfScaling({
        n: length,
        scale: 4,
        maxRatio: 8, // the same work per character reads about 4, a restart at every place 16
        sanityMs: LIMIT_MS,
        label: `${guard}, ${name}`,
        // The quickest of three: on a busy machine one reading can be twice the next.
        measure: (size) => Math.min(...[0, 1, 2].map(() => measureCpu(() => answer(commands.get(size)), { cpuClock: true }).elapsedMs)),
      });
    });
  }
}

test('the command that showed it: 22 quoted -C options before a hard reset, refused at once', () => {
  const { run } = require('../PreToolUse/git-guard.js');
  const command = `git ${'-C "$d" '.repeat(22)}reset --hard`;
  assert.ok(command.length < 200);
  const { result, elapsedMs } = measureCpu(() => run(JSON.stringify({ tool_name: 'Bash', tool_input: { command } })));
  assert.match(result, /"permissionDecision":"deny"/);
  assert.ok(elapsedMs < 250, `took ${elapsedMs.toFixed(0)} CPU ms; a fresh process once took 5500`);
});
