'use strict';
/**
 * The Bash guards read a command with small scanners where they used to run one large pattern
 * from every place a command can start. A pattern like that can take minutes on a short command
 * (`git -C "$d" -C "$d" ...`, 22 times, took over 2 s), and a hook that runs out of time gives the
 * wrong answer: a refusal, or before Claude Code 2.1.295 no check at all.
 *
 * Each scanner must give the answer of the pattern it replaced. The patterns stay here as the
 * definition: random short strings are given to both. SCAN_CASES and SCAN_SEED ask for more.
 * shell-guard-growth.test.js checks the time.
 */

const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
require('./lib/harness'); // sandboxes HOME: a denial writes a papercut record

const CASES = Number(process.env.SCAN_CASES) || 12000;
const SEED = Number(process.env.SCAN_SEED) || 20261225;
const GUARDS = path.resolve(__dirname, '../PreToolUse');

/** Names a guard does not export, from its own source. */
function inside(file, names) {
  const script = path.join(GUARDS, file);
  const m = new Module(script);
  m.filename = script;
  m.paths = Module._nodeModulePaths(GUARDS);
  m._compile(`${fs.readFileSync(script, 'utf8')}\nmodule.exports = { ${names} };`, script);
  return m.exports;
}
const git = inside('git-guard.js', 'parseGit, gitSub, dashC, dropHeredocs, aiAttributionTrailer, writesGhText, bodyCommands, assignsFirst');
const runner = inside('runner-guard.js', 'runnerCtl, groupKillTarget');
const whatsapp = inside('whatsapp-guard.js', 'hasSynthesizedWacliExecutable, withoutSingleQuotedLiterals, runsSubstitutedWacli, hasDiscordWrite');
const discord = inside('discord-write-guard.js', 'synthesizedRests, substitutedNames, writesThroughAlias');

// The patterns, as they stood before the scanners.

const QUOTED = String.raw`(?:"[^"]+"|'[^']+'|\S+)`;
const GIT_OPT = String.raw`(?:-[Cc]\s+${QUOTED}|-c\S+|--(?:git-dir|work-tree|namespace|exec-path|config-env|super-prefix)(?:=\S+|\s+${QUOTED})|--(?:no-pager|paginate|no-optional-locks|literal-pathspecs|glob-pathspecs|noglob-pathspecs|icase-pathspecs|no-replace-objects|no-lazy-fetch|no-advice|bare)|-[pP])`;
const DASH_C = new RegExp(String.raw`^git\s+(?:${GIT_OPT}\s+)*?-C\s+("[^"]*"|'[^']*'|\S+)`);
const HEREDOC = /<<-?\s*\\?(['"]?)([A-Za-z_]\w*)\1([^\n]*)(?:\n[\s\S]*?)?\n[ \t]*\2\b/g;
const VENDORS = String.raw`(?:@(?:anthropic\.com|openai\.com|cursor\.(?:com|sh)|factory\.ai|cognition\.ai|aider\.chat|happy\.engineering)|kiro@amazon\.com)`;
const AI_TRAILER = new RegExp(
  String.raw`(?:^|[\n"'])\s*(?:Co-Authored-By\s*[:=]\s*(?:Claude|Anthropic|Codex|Cursor|(?:GitHub\s+)?Copilot|Gemini|ChatGPT|GPT-?\d|OpenAI|Droid|Factory|aider)\b[^\n"'<]{0,60}` +
    String.raw`|Co-Authored-By\s*[:=]\s*[^\n"'<]{0,60}<[^>\n]*${VENDORS}>|(?:🤖\s*)?Generated with \[?Claude Code)`,
  'i'
);
const SEG_START = String.raw`(?:^|&&|\|\||;|\||&|\n)\s*`;
const RUNNER = String.raw`(?:env|sudo|time|command|exec|builtin|nohup|setsid|nice|ionice|stdbuf|timeout)\s`;
const LEAD =
  String.raw`(?:[({!]\s*|(?:if|then|elif|else|while|until|do)(?:\s+|$)|[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|'[^']*'|[^\s"'])*\s+|` +
  String.raw`${RUNNER}\s*(?:-\S+\s+(?:(?!-|\S*git\s|[A-Za-z_]\w*=|${RUNNER})\S+\s+)?)*(?:[0-9][0-9.]*[smhd]?\s+)?)`;
const BODY_START =
  String.raw`(?:(?:\bcase\s+\S+\s+in\b|;;&?|;&)\s*(?:\(\s*)?[^\s()|;]+(?:\s*\|\s*[^\s()|;]+)*\s*\)\s*|` +
  String.raw`(?:^|[;&|\n({]|\b(?:then|do|else)\s)[ \t]*(?:function\s+[\w.:-]+(?:\s*\(\s*\))?|[\w.:-]+\s*\(\s*\))\s*(?=[({]))`;
const BODY_GIT = new RegExp(String.raw`${BODY_START}${LEAD}*(?:[^\s;&|()]*\/)?(git\s(?:[^;&|\n]|[<>]&|&>)*)`, 'g');
const escape = (name) => new RegExp(
  String.raw`${SEG_START}(?:export\s+)?${LEAD}*${name}=1(?:\s|$)|${BODY_START}${LEAD}*${name}=1\s+${LEAD}*\S*git\s`
);
const GH_BODY = new RegExp(
  String.raw`${SEG_START}(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*gh\s+(?:pr\s+(?:create|comment|edit|merge|review)|issue\s+(?:create|comment|edit)|api\b[^\n]*(?:-f|-F|--field|--raw-field)\s+["']?body=)`
);
const KILL_FLAG = String.raw`(?:-[snq]|--signal|--queue)\s+\S+|-\d+|-[A-Za-z][\w+-]*|--signal=\S+|--queue=\S+`;
const GROUP_KILL = new RegExp(String.raw`\b(?:\/\S*\/)?kill\s+(?:(?:${KILL_FLAG})\s+)*(?:(?:${KILL_FLAG})|--)\s+(-\d+)\b`);
const CTL = new RegExp(
  String.raw`\bsystemctl\s+(?:--?[\w-]+(?:=\S*)?\s+)*(restart|try-restart|reload-or-restart|try-reload-or-restart|condrestart|stop|kill|start)\s+` +
    String.raw`([^;&|\n]*?)((?:actions\.runner\S*|(?<![\w.-])(?:buildkite-agent|gitlab-runner)(?:@\d+)?(?:\.service)?(?![\w.-])))`
);
const spans = (name, inner) =>
  String.raw`\$\([^${inner})]*${name}[^${inner})]*\)|\$\{[^}${inner}]*${name}[^}${inner}]*\}|` + '`[^`' + inner + ']*' + name + '[^`' + inner + ']*`';
const WACLI = String.raw`\bwacli\b`;
const WACLI_ASSIGNED = new RegExp(String.raw`(?:^|[;&|\n]\s*|\s)(?:alias\s+)?[A-Za-z_][A-Za-z0-9_]*=\s*"?(?:${spans(WACLI, '')})`, 'm');
const WACLI_EVALUATED = new RegExp(String.raw`(?:^|[;&|\n]\s*)eval\s+[^;&|\n]*(?:${spans(WACLI, '')})`, 'm');
const ASSIGNED_FIRST = String.raw`(?:^|[;&|\n]\s*)(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S+)\s+)*`;
const WACLI_RUN = new RegExp(String.raw`${ASSIGNED_FIRST}(?:${spans(WACLI, '\\n')})(?=\s|$)`);
const CLI = String.raw`(?:discord-cli|discord_cli\.py)`;
const DISCORD_RUN = new RegExp(String.raw`${ASSIGNED_FIRST}(?:${spans(CLI, '\\n')})([^\n;&|]*)`, 'g');
const DISCORD_ASSIGNED = new RegExp(
  String.raw`(?:^|[\s;&|(])([A-Za-z_][A-Za-z0-9_]*)=["']?(?:\$\([^\n)]*${CLI}[^\n)]*\)` + '|`[^`\\n]*' + CLI + '[^`\\n]*`)', 'g');
const DISCORD_TAIL =
  String.raw`(?:\s+(?:--j(?:s(?:on?)?)?|--t(?:i(?:m(?:e(?:o(?:ut?)?)?)?)?)?(?:=|\s+)\S+))*\s+["']?(?:send|edit|delete|api(?![\w-]|["']?\s+["']?GET["']?(?:[\s;&|)]|$))|\$|` + '`)';
const DISCORD_WRITE = new RegExp(String.raw`\b${CLI}['"]?${DISCORD_TAIL}`);

// Pattern and scanner on the same random strings.

let state = SEED >>> 0 || 1;
const below = (n) => {
  state ^= state << 13;
  state >>>= 0;
  state ^= state >>> 17;
  state ^= state << 5;
  state >>>= 0;
  return state % n;
};
const words = (text) => text.split(' ');
const BLANKS = [' ', ' ', ' ', '\n', '\t', '  ', '\n\n', ' \n ', '\u00a0', ''];
const MARKS = [';', '&', '|', '&&', '||', '\n', '(', ')', '{', '}', '"', "'", '`', '$', '\\', '#', '=', '<', '>', '-', ';;', '\u2028', '\r'];

/** Runs both on strings made of the vocabulary. `reached` is the share that must have an answer. */
function agree(name, vocabulary, expected, actual, reached, head = '', longest = 12) {
  let answers = 0;
  for (let i = 0; i < CASES; i++) {
    let text = head;
    for (let k = 1 + below(longest); k > 0; k--) {
      text += vocabulary[below(vocabulary.length)] + (below(3) ? BLANKS[below(BLANKS.length)] : '');
    }
    const want = expected(text);
    assert.deepStrictEqual(actual(text), want, `${name}, seed ${SEED}, string ${i}: ${JSON.stringify(text)}`);
    if (want !== null && want !== false && want !== '' && !(Array.isArray(want) && !want.length)) answers++;
  }
  assert.ok(answers >= CASES * reached, `${name}: only ${answers} of ${CASES} strings had an answer to compare`);
}

const OPTIONS = ['-C', '-c', '-C "a b"', "-C 'a b'", '-C "a"', '-C a', '-c a=b', '-c "a b"', '"', "'", '--git-dir', '--git-dir=a', '--git-dir "x y"', '--work-tree', '--no-pager', '-p', '--bare', '-ca', '"a', 'b"'];

test('git: the subcommand and the -C folder after any global options', () => {
  const bodies = [String.raw`add(?:\s|$)`, String.raw`push\b`, String.raw`(commit|push)\b`, String.raw`(checkout|switch)(?:\s|$)`, String.raw`checkout\s+(?:--(?:\s|$)|\.(?:\s|$))`, String.raw`rm(?=[\s)<>]|$)`];
  const vocabulary = [...OPTIONS, ...OPTIONS, 'add', 'push', 'commit', 'checkout', 'checkout .', 'rm', 'x', ...MARKS];
  for (const body of bodies) {
    const pattern = new RegExp(String.raw`^git\s+(?:${GIT_OPT}\s+)*${body}`);
    agree(body, vocabulary, (text) => {
      const m = pattern.exec(text);
      return m && [m[0], m[1]];
    }, (text) => {
      const m = git.gitSub(git.parseGit(text), body);
      return m && [text.slice(0, m.index + m[0].length), m[1]];
    }, 0.01, 'git ', 8);
  }
  agree('-C', vocabulary, (text) => {
    const m = DASH_C.exec(text);
    return m && m[1];
  }, (text) => {
    const m = git.dashC(git.parseGit(text));
    return m && m[1];
  }, 0.1, 'git ', 8);
});

const LEADS = [...words('sudo env time timeout nice -n -u - 5 10m 0.5s if then do else while export ALLOW_X=1 ALLOW_X=1 ALLOW_X=1 ALLOW_X=10 A= A=1 A="b A=\'b _a= a git git git /usr/bin/git x/git agit git/ status x case in a) b|c) ;;a) ;;&a) ;&(a) f() f(){ function () ( ! 2>&1 &>'), 'case x in a)', 'function f {'];

test('git: an ALLOW_* escape in command position', () => {
  const pattern = escape('ALLOW_X');
  const vocabulary = [...LEADS, ...MARKS];
  agree('escape', vocabulary, (text) => pattern.test(text), (text) => git.assignsFirst(text, 'ALLOW_X'), 0.05);
  agree('escape in a body', vocabulary, (text) => pattern.test(text), (text) => git.assignsFirst(text, 'ALLOW_X'), 0.03, 'x a;;b)');
});

test('git: the first command of a case arm or a function body', () => {
  const vocabulary = [...LEADS, ...MARKS];
  const all = (text) => Array.from(text.matchAll(BODY_GIT), (m) => m[1]);
  agree('body', vocabulary, all, git.bodyCommands, 0.01);
  agree('body after an arm', vocabulary, all, git.bodyCommands, 0.05, 'x a;;b)');
});

test('git: heredoc bodies are dropped', () => {
  const vocabulary = ['<<', '<<-', '<<', '<<<', '\\', '"', "'", 'A', 'AB', 'ABC', 'A1', '_', 'x', 'é', '1', '\n', '\n', '\n', '\n\t', '\nA', '\nAB', '\n A', '\nABC', '<<A', '<<AB', "<<'AB'", '<<"A"', ' ', '-', ';'];
  agree('heredoc', vocabulary, (text) => text.replace(HEREDOC, (_, quote, name, rest) => ' ' + rest), git.dropHeredocs, 0.5, '', 16);
});

test('git: an AI attribution trailer', () => {
  const vocabulary = ['Co-Authored-By:', 'co-authored-by =', 'Co-Authored-By: ', 'Claude', 'Copilot', 'GitHub Copilot', 'GPT-4', 'Jo', '<', '>', '<', '<a', '<kiro', '<kiro', '<kiro', '@amazon.com>', '@amazon.com>', '@amazon.com>', '@anthropic.com>', '@anthropic.com', '@openai.com>', '@example.org>', '🤖 ', 'Generated with ', '[Claude Code', 'Claude Code', '"', "'", '\n', '\n', '\n\n', 'x'.repeat(30), 'commit -m', ...MARKS];
  agree('trailer', vocabulary, (text) => {
    const m = AI_TRAILER.exec(text);
    return m && m[0].split('<')[0].trim().slice(0, 80);
  }, git.aiAttributionTrailer, 0.01);
});

test('git: a gh command that writes text', () => {
  const vocabulary = [...words('gh gh gh pr issue api create comment edit view -f -F --field body= "body= body=x title= A=1 A= a.b=1 xgh api-x --raw-field'), 'gh pr create', 'gh api', '-f body=', ...MARKS];
  agree('gh', vocabulary, (text) => GH_BODY.test(text), git.writesGhText, 0.03);
});

test('runner: a kill that reaches a process group', () => {
  const vocabulary = words("kill kill kill /bin/kill pkill x/kill -s -s -n -q --signal --queue --signal=9 --queue= -9 -9 -1 -12 -12a -12_ -HUP -s9 -- -- - KILL 1234 -1234' -5; -5. sudo ; |");
  agree('kill', vocabulary, (text) => {
    const m = GROUP_KILL.exec(text);
    return m ? m[1] : '';
  }, runner.groupKillTarget, 0.02);
});

test('runner: a systemctl call on a CI agent', () => {
  const units = words("actions.runner.a.b actions.runner buildkite-agent buildkite-agent@1.service buildkite-agent@12 buildkite-agent-x gitlab-runner gitlab-runner.service gitlab-runner; xgitlab-runner gitlab-runner' gitlab-runner@1x");
  const vocabulary = [...units, ...units, ...words('systemctl systemctl systemctl systemctl /bin/systemctl -systemctl --x=systemctl xsystemctl --user --user -H --a= -- - --a=b=c -a.b restart restart restart stop kill start try-restart reload-or-restart condrestart status restarted ; | & x')];
  agree('systemctl', vocabulary, (text) => {
    const m = CTL.exec(text);
    return m ? [m[1], m[3]] : [];
  }, runner.runnerCtl, 0.01);
});

test('whatsapp: a substitution that stands for the CLI', () => {
  const vocabulary = [...words('wacli wacli wacli `wacli` $(wacli) ${wacli} $( ${ ) } ` ` a= a= a=1 b=$( w=" alias eval eval echo xwacli wacli-x x a=$(wacli) a="`wacli a=${wacli'), 'eval $(wacli)', 'eval x `wacli', 'alias a=$(x wacli', ...MARKS];
  agree('assigned or evaluated', vocabulary,
    (text) => WACLI_ASSIGNED.test(whatsapp.withoutSingleQuotedLiterals(text)) || WACLI_EVALUATED.test(text),
    whatsapp.hasSynthesizedWacliExecutable, 0.05);
  agree('run', vocabulary, (text) => WACLI_RUN.test(text), whatsapp.runsSubstitutedWacli, 0.05);
});

test('discord: a write through the CLI, a substitution or an alias', () => {
  const vocabulary = [...words('discord-cli discord-cli discord_cli.py discord-cli" xdiscord-cli `discord-cli` $(discord-cli) ${discord-cli} $( ${ ) } ` ` a= b= a=1 a=$( a="$( a=` $a ${a} "$a" $b ${b $ab --json --j --t --t --timeout=5 --t=5 5 send edit api api GET "GET" list $x --json=1 a=$(discord-cli) ab=`discord-cli` b="$(discord-cli a=\'`x'), 'discord-cli send', '$a send', ...MARKS];
  agree('named', vocabulary, (text) => DISCORD_WRITE.test(text), whatsapp.hasDiscordWrite, 0.02);
  agree('synthesized', vocabulary, (text) => Array.from(text.matchAll(DISCORD_RUN), (m) => m[1]), discord.synthesizedRests, 0.03);
  agree('assigned', vocabulary, (text) => Array.from(text.matchAll(DISCORD_ASSIGNED), (m) => m[1]), discord.substitutedNames, 0.02);
  const aliases = new Map([['a', []], ['ab', []]]);
  const patterns = [...aliases.keys()].map((name) => new RegExp(String.raw`"?\$\{?${name}\}?"?` + DISCORD_TAIL));
  agree('alias', vocabulary, (text) => patterns.some((pattern) => pattern.test(text)), (text) => discord.writesThroughAlias(text, aliases), 0.02);
});

// Strings on which a draft of a scanner gave another answer than its pattern.
test('the inputs that caught earlier drafts', () => {
  for (const text of [
    '<<AB\nAB<<-<<-"\nAB.\n\n x\nAB', 'cat <<A\nA\n A\nx\\', 'x <<-ABC\nAB\n\tAB<<-', 'x <<-ABC\nA x" \n-a1B <<-\nA \n', '<<ABx\nA-<<\nA<<<\n\\\\"B',
    "ABCABC<<<_\t'ABC\n_<<<<<\n\n_<<<< 1-<<;", ';ABC;<<-AB;-\nA"A"1\n Aé_', '_\t1A B<<AB"\nA<<\nA <<A',
  ]) assert.strictEqual(git.dropHeredocs(text), text.replace(HEREDOC, (_, quote, name, rest) => ' ' + rest), JSON.stringify(text));
  assert.strictEqual(git.assignsFirst('|ALLOW_X=1 git x', 'ALLOW_X'), true);
  assert.strictEqual(runner.groupKillTarget('kill -s -q -- -1 -2'), '-1');
  assert.strictEqual(runner.groupKillTarget('kill -s -s -s -- -1 -2'), '-2');
  for (const text of [';&b=|;${wacli}  ${&}waclib=-wacli', '`wacli`)$-$(${{;a=("${|${wacli} ${a', ';a=&`wacli`\f`wacli`{a=a=', '`_;a=wacli b=|$(wacli) $(wacli)a==']) {
    assert.strictEqual(whatsapp.runsSubstitutedWacli(text), WACLI_RUN.test(text), JSON.stringify(text));
  }
  for (const text of ['&a=|`discord-cli`${  `', ';a=discord-cli)${discord-cli}&${discord-cli}($({``discord-cli`{\n\n ${a=;a=', '-;a="b=a-$(discord-cli)}$(discord-cli)|`b=discord-cli `_']) {
    assert.deepStrictEqual(discord.synthesizedRests(text), Array.from(text.matchAll(DISCORD_RUN), (m) => m[1]), JSON.stringify(text));
  }
});
