'use strict';
// git-guard.js and lib/ are exact copies from the hov-stack harness. What differs
// for someone who installs only this plugin is decided here.

// Claude Code signs commits by default. Refusing that is the harness's own policy;
// set ALLOW_AI_TRAILER=0 to have it here too.
if (process.env.ALLOW_AI_TRAILER === undefined) process.env.ALLOW_AI_TRAILER = '1';

const { run } = require('./git-guard');

let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { raw += chunk; });
process.stdin.on('end', () => {
  const answer = run(raw);
  if (answer === raw) return;
  // An override answers "allow", which would also skip the user's permission prompt
  // for everything else on the line. Only a refusal is passed on.
  if (JSON.parse(answer).hookSpecificOutput.permissionDecision !== 'allow') process.stdout.write(answer);
});
