// Session PR associations come from native job children or typed transcript events.
// State is a separate, disposable cache: no network work runs on the render path.
// The pass that reads those events also counts the session's compactions.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import {
  READ_MAX,
  acquire,
  atomicJson,
  fresh,
  parsePr,
  prStates,
  readJson,
  release,
  sessionCompactions,
  sessionPrs,
  statePath,
} from './pr-links-core.mjs';

export { parsePr, prStates, sessionCompactions, sessionPrs };

function stateOf(pr) {
  if (pr?.state === 'MERGED') return 'merged';
  // Reported apart: the renderer shows each state as a word, and a draft that
  // read "closed" would be a false statement on screen.
  if (pr?.state === 'CLOSED') return 'closed';
  if (pr?.isDraft === true) return 'draft';
  if (pr?.state !== 'OPEN' || pr?.isDraft !== false) return 'unknown';
  const checks = pr.commits?.nodes?.[0]?.commit?.statusCheckRollup?.state;
  if (pr.reviewDecision === 'CHANGES_REQUESTED' || pr.reviewDecision === 'REVIEW_REQUIRED') return 'waiting';
  if (['PENDING', 'FAILURE', 'ERROR', 'EXPECTED'].includes(checks)) return 'waiting';
  if (checks === 'SUCCESS' && (pr.reviewDecision === 'APPROVED' || pr.reviewDecision === null)) return 'ready';
  return 'unknown';
}

function refreshStates(session, urls, inheritedToken) {
  const file = statePath(session), lock = `${file}.lock`;
  const token = inheritedToken || acquire(lock);
  if (!token) return;
  try {
    if (!fs.existsSync(path.join(lock, token)) || fresh(readJson(file))) return;
    const prs = [...new Set(urls)].map(parsePr).filter(Boolean);
    if (!prs.length) return;
    const fields = 'state isDraft reviewDecision commits(last:1){nodes{commit{statusCheckRollup{state}}}}';
    const query = `{${prs.map((p, i) => {
      const [owner, name] = p.repo.split('/');
      return `p${i}:repository(owner:${JSON.stringify(owner)},name:${JSON.stringify(name)}){pr:pullRequest(number:${p.number}){${fields}}}`;
    }).join(' ')}}`;
    let states = {};
    try {
      let raw;
      try {
        raw = execFileSync('gh', ['api', 'graphql', '--hostname', 'github.com', '-f', `query=${query}`], {
          encoding: 'utf8', timeout: 8000, killSignal: 'SIGKILL', maxBuffer: 4 * READ_MAX,
          stdio: ['ignore', 'pipe', 'ignore'], env: { ...process.env, GH_PROMPT_DISABLED: '1' },
        });
      } catch (error) { raw = error.stdout; }
      const result = JSON.parse(raw);
      const errors = result.errors ?? [];
      if (result.data && Array.isArray(errors) && errors.every((error) => /^p[0-9]+$/.test(error?.path?.[0] ?? ''))) {
        const affected = new Set(errors.map((error) => error.path[0]));
        states = Object.fromEntries(prs.map((p, i) => [p.url, affected.has(`p${i}`) ? 'unknown' : stateOf(result.data[`p${i}`]?.pr)]));
      }
    } catch { /* offline, missing gh/auth, malformed response or timeout: unknown */ }
    // Failures also get a TTL, so an offline terminal doesn't retry every redraw.
    if (fs.existsSync(path.join(lock, token))) atomicJson(file, { at: Date.now(), states });
  } catch { /* cache may be read-only */ } finally { release(lock, token); }
}

if (process.argv[1] === fileURLToPath(import.meta.url) && process.argv[2] === '--refresh') {
  try {
    const urls = JSON.parse(process.argv[4]);
    const token = process.argv[5];
    if (Array.isArray(urls) && (!token || /^[a-f0-9-]{36}$/.test(token))) refreshStates(process.argv[3], urls, token);
  } catch { /* detached worker must stay silent */ }
}
