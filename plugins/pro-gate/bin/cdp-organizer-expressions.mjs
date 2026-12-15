// Browser-side UI actions used by cdp-salvage.mjs's marker-scoped organizer.
//
// These expressions intentionally interact with ChatGPT's rendered controls. Do not replace
// them with fetch/XHR calls: the organizer must inherit the signed-in UI's permissions and
// remain unable to mutate a conversation that its marker scan did not first prove we own.

const MARKER_SAFE_RE = /^pg-run-[A-Za-z0-9.-]+$/;
const CONVERSATION_URL_RE = /^https:\/\/chatgpt\.com\/c\//;
const MUTATION_TOKEN_RE = /^[A-Za-z0-9.-]+$/;
const LEASE_REGISTRY = '__proGateOrganizerLeases';
const REVOCATION_REGISTRY = '__proGateOrganizerRevocations';

export const ORGANIZER_MUTATION_LEASE_MS = 10_000;

// Shared by capture and the independent mutation guard. Preserve rendered reference context
// before classifying claims; priority-section numbering never establishes ownership.
export function readReviewText(document, marker) {
  const exact = (value) => [...value.matchAll(/pg-run-[A-Za-z0-9.-]+/g)].some((match) =>
    match[0] === marker && !/[A-Za-z0-9.-]/.test(value[match.index - 1] ?? ''));
  const read = (node, before = '', after = '') => {
    const text = node?.innerText ?? node?.textContent ?? '';
    // Inline fragments belong to the surrounding verdict/signature. Only a complete code
    // example on its own rendered line gets reference context, with or without a signature.
    const completeVerdictExample = node?.matches?.('code') && !before.trim() && !after.trim() &&
      text.split('\n').some((line) =>
        /^[*_# \t-]*VERDICT[*_ \t]*:[*_ \t]*(ship|fix-first|needs-discussion)([^a-z0-9_-]|$)/i.test(line));
    if (node?.matches?.('blockquote, pre') || completeVerdictExample) {
      return text.split('\n').map((line) => '> ' + line).join('\n');
    }
    let cursor = 0;
    let result = '';
    for (const child of node?.children ?? []) {
      const original = child.innerText ?? child.textContent ?? '';
      if (!original) continue;
      const at = text.indexOf(original, cursor);
      if (at < 0) continue;
      const lineBefore = (before + text.slice(0, at)).split('\n').at(-1);
      const lineAfter = (text.slice(at + original.length) + after).split('\n')[0];
      result += text.slice(cursor, at) + read(child, lineBefore, lineAfter);
      cursor = at + original.length;
    }
    return result + text.slice(cursor);
  };
  const turns = [...document.querySelectorAll('[data-message-author-role]')];
  let prompt = -1;
  for (let i = 0; i < turns.length; i++) {
    if (turns[i].getAttribute('data-message-author-role') === 'user' && exact(turns[i].innerText ?? '')) prompt = i;
  }
  if (prompt >= 0) {
    const following = turns.slice(prompt + 1);
    const text = 'run marker: ' + marker + '\n' + following.map((turn) => read(turn)).join('\n\n');
    // #271: response-scope facts for salvage's completion proof. Proven only when exactly one
    // assistant message follows the latest marked prompt, it is the page's last message, its turn
    // shows Oracle's FINISHED_ACTIONS_SELECTOR buttons, no STOP_BUTTON_SELECTORS control is
    // rendered, that turn carries none of the loading-shimmer/aria-busy markers Oracle's own
    // completion veto treats as live thinking (thinkingStatus.js), and the page names its URL.
    // Any missing DOM method or exception leaves it unproven.
    let scope = { following: -1, assistantLast: false, finished: false, generating: true, href: null };
    try {
      const finishedActions = 'button[data-testid="copy-turn-action-button"], button[data-testid="good-response-turn-action-button"], button[data-testid="bad-response-turn-action-button"], button[aria-label="Share"]';
      const stopButtons = '[data-testid="stop-button"], [data-testid="composer-stop-button"], form button[aria-label*="stop" i]:not([aria-label*="dictat" i]):not([aria-label*="voice" i]):not([aria-label*="read" i])';
      const busyIndicators = 'span.loading-shimmer, .loading-shimmer, [class*="loading-shimmer"], [aria-busy="true"]';
      const answer = following.length === 1 ? following[0] : null;
      const assistantLast = !!answer && answer.getAttribute('data-message-author-role') === 'assistant'
        && answer === turns[turns.length - 1];
      const container = assistantLast ? answer.closest?.('[data-testid^="conversation-turn"]') : null;
      const finished = !!container && (container.querySelector?.(finishedActions) ?? null) !== null;
      const generating = document.querySelector(stopButtons) !== null
        || (!!container && (container.querySelector?.(busyIndicators) ?? null) !== null);
      const href = typeof document.location?.href === 'string' ? document.location.href : null;
      scope = { following: following.length, assistantLast, finished, generating, href };
    } catch {
      // Unproven: the defaults above already fail closed.
    }
    return { text, promptAt: 0, scope };
  }
  const geminiTurns = [...document.querySelectorAll('user-query, model-response')];
  let geminiPrompt = -1;
  for (let i = 0; i < geminiTurns.length; i++) {
    if (geminiTurns[i].tagName?.toLowerCase() === 'user-query' && exact(geminiTurns[i].innerText ?? '')) {
      geminiPrompt = i;
    }
  }
  if (geminiPrompt >= 0) {
    const following = geminiTurns.slice(geminiPrompt + 1);
    const GEMINI_SKIP = new Set([
      'BUTTON', 'MAT-ICON', 'GEM-ICON', 'SVG', 'SCRIPT', 'STYLE',
      'SOURCES-LIST', 'SOURCES-CAROUSEL-INLINE', 'SOURCE-INLINE-CHIP', 'SOURCE-FOOTNOTE',
      'MODEL-RESPONSE-DISCLAIMERS', 'THINKING-OVERLAY',
    ]);
    const GEMINI_BLOCKS = new Set([
      'P', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'UL', 'OL', 'LI',
      'PRE', 'CODE-BLOCK', 'BLOCKQUOTE', 'TABLE', 'TR', 'HR',
    ]);
    const skipGemini = (el) => GEMINI_SKIP.has(el.tagName)
      || (el.tagName === 'RESPONSE-ELEMENT' && el.classList?.contains?.('no-md'))
      || Boolean(el.classList?.contains?.('hide-from-message-actions'));
    const readGeminiDom = (node) => {
      if (!node || !node.childNodes || !node.childNodes.length) return read(node);
      const inline = (n, before = '', after = '') => {
        if (!n) return '';
        if (n.nodeType === 3) return n.nodeValue || '';
        if (n.nodeType !== 1 || skipGemini(n)) return '';
        if (n.tagName === 'BR') return '\n';
        if (n.matches?.('blockquote, pre')) {
          return (n.innerText ?? n.textContent ?? '').split('\n').map((l) => '> ' + l).join('\n');
        }
        if (n.matches?.('code') && !before.trim() && !after.trim()) {
          const ct = n.innerText ?? n.textContent ?? '';
          if (ct.split('\n').some((l) =>
            /^[*_# \t-]*VERDICT[*_ \t]*:[*_ \t]*(ship|fix-first|needs-discussion)([^a-z0-9_-]|$)/i.test(l))) {
            return ct.split('\n').map((l) => '> ' + l).join('\n');
          }
        }
        const kids = [...(n.childNodes ?? [])];
        let out = '';
        for (let i = 0; i < kids.length; i++) {
          const prevTxt = out.split('\n').at(-1) ?? '';
          const nextTxt = kids.slice(i + 1).map((k) => (k.nodeType === 3 ? (k.nodeValue || '') : (skipGemini(k) ? '' : (k.textContent || '')))).join('').split('\n')[0] ?? '';
          out += inline(kids[i], before + prevTxt, nextTxt + after);
        }
        return out;
      };
      const block = (n) => {
        if (!n) return '';
        if (n.nodeType === 3) return (n.nodeValue || '').trim();
        if (n.nodeType !== 1 || skipGemini(n)) return '';
        if (n.matches?.('blockquote, pre, code-block')) {
          const pre = n.tagName === 'CODE-BLOCK' ? (n.querySelector?.('pre') ?? n) : n;
          return (pre.innerText ?? pre.textContent ?? '').split('\n').map((l) => '> ' + l).join('\n');
        }
        const hasBlockChild = [...(n.children ?? [])].some((c) => !skipGemini(c) && GEMINI_BLOCKS.has(c.tagName));
        if (hasBlockChild) {
          return [...(n.childNodes ?? [])].map(block).filter(Boolean).join('\n\n');
        }
        return inline(n).trim();
      };
      return block(node);
    };
    const readTurn = (turn) => {
      if (turn.tagName?.toLowerCase() === 'model-response') {
        const content = turn.querySelector?.('message-content .markdown-main-panel')
          ?? turn.querySelector?.('message-content')
          ?? turn;
        return readGeminiDom(content);
      }
      return read(turn);
    };
    const text = 'run marker: ' + marker + '\n' + following.map(readTurn).join('\n\n');
    let scope = { following: -1, assistantLast: false, finished: false, generating: true, href: null };
    try {
      const answer = following.length === 1 ? following[0] : null;
      const assistantLast = !!answer && answer.tagName?.toLowerCase() === 'model-response'
        && answer === geminiTurns[geminiTurns.length - 1];
      const finished = assistantLast && (
        (answer.querySelector?.('.response-footer.complete') ?? null) !== null
        || (answer.querySelector?.('button[aria-label="Copy"]') ?? null) !== null
      );
      const generating = document.querySelector('pending-response') !== null
        || document.querySelector('button[aria-label*="Stop" i]') !== null
        || (assistantLast && (answer.querySelector?.('[aria-busy="true"], [role="progressbar"]') ?? null) !== null);
      const href = typeof document.location?.href === 'string' ? document.location.href : null;
      scope = { following: following.length, assistantLast, finished, generating, href };
    } catch {
      // Unproven: defaults above fail closed.
    }
    return { text, promptAt: 0, scope };
  }
  return { text: read(document.body), promptAt: null };
}

export function reviewVerdictClaims(text, marker) {
  const claims = [];
  const lines = text.split('\n');
  // A fence that is never closed is not a code block, it is a missing ```. Suppressing to
  // EOF hid this run's own terminal VERDICT and made a complete review read as "still
  // generating" (gate #166 r3 P1). Find the opener still open at EOF and demote just that
  // line to ordinary text. Kept in lockstep with pg_capture_verdict_claims in the library.
  let dangling = -1;
  {
    let scan = null;
    for (let i = 0; i < lines.length; i += 1) {
      const d = lines[i].match(/^[ ]{0,3}(`{3,}|~{3,})(.*)$/);
      if (!d) continue;
      if (/^(?: {4}|\t| {0,3}>)/.test(lines[i])) continue;
      if (!scan) { scan = d[1]; dangling = i; }
      else if (d[1][0] === scan[0] && d[1].length >= scan.length && !d[2].trim()) { scan = null; dangling = -1; }
    }
  }
  let fence = null;
  let at = 0;
  let promptAt = -1;
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const start = at;
    at += line.length + 1;
    const delimiter = index === dangling ? null : line.match(/^[ ]{0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      if (delimiter && delimiter[1][0] === fence[0] && delimiter[1].length >= fence.length && !delimiter[2].trim()) fence = null;
      continue;
    }
    if (delimiter) { fence = delimiter[1]; continue; }
    if (/^(?: {4}|\t| {0,3}>)/.test(line)) continue;
    if (promptAt < 0 && (
      line === 'run marker: ' + marker ||
      line.startsWith('(run marker: ' + marker + ' — internal correlation id')
    )) promptAt = start;
    if (!/^[*_# \t-]*VERDICT[*_ \t]*:[*_ \t]*(ship|fix-first|needs-discussion)([^a-z0-9_-]|$)/i.test(line)) continue;
    const markers = [...line.matchAll(/\(run marker:[ \t]*(pg-run-[A-Za-z0-9.-]+)[ \t]*\)/gi)].map((match) => match[1]);
    claims.push({ line, at: start, markers });
  }
  return { claims, promptAt };
}

export function reviewTextContext(text, marker, promptAt = null) {
  const assistantScoped = promptAt === 0;
  const scanned = reviewVerdictClaims(text, marker);
  const all = scanned.claims;
  // DOM user-turn scope is authoritative. Legacy text sources retain the known prompt-line
  // shapes only; a prose marker mention cannot erase an earlier verdict.
  if (promptAt === null) promptAt = scanned.promptAt;
  const claims = all.filter((claim) => claim.at > promptAt);
  const markers = new Set(
    claims.flatMap((claim) => claim.markers.map((value) => value.toLowerCase())),
  );
  const mixed =
    markers.has(marker.toLowerCase()) &&
    [...markers].some((value) => value !== marker.toLowerCase());
  const verdict = claims.at(-1) ?? all.at(-1) ?? null;
  let review = null;
  if (verdict) {
    if (mixed) {
      const from = promptAt < 0 ? 0 : text.indexOf('\n', promptAt) + 1;
      review = text.slice(from, verdict.at + verdict.line.length).trim();
    } else if (assistantScoped && verdict.at > promptAt) {
      // #262: readReviewText has removed the marked user prompt. Preserve assistant prose
      // before P0 as well as after it, so real rationale cannot become a verdict skeleton.
      review = text.slice(text.indexOf('\n') + 1, verdict.at + verdict.line.length).trim();
    } else {
      const lines = text.split('\n');
      let at = 0;
      let start = -1;
      let end = -1;
      for (let i = 0; i < lines.length; i++) {
        if (at === verdict.at) end = i;
        if (
          at <= verdict.at &&
          (verdict.at < promptAt || at > promptAt) &&
          start < 0 &&
          /^\s*[*_>#-]*\s*(P0\s*[:\-]|P0\b|\[P[0-3]\])/i.test(lines[i].trim())
        )
          start = i;
        at += lines[i].length + 1;
      }
      if (start < 0) start = Math.max(0, end - 120);
      review = lines
        .slice(start, end + 1)
        .join('\n')
        .trim();
    }
  }
  return { claims, verdict, mixed, review, promptAt };
}

// #744: finalization compares the answer on the page with the result file the engine accepted.
// The page side is rendered text (readReviewText). The result side is what Oracle saved: rendered
// text from a build that misses the page's copy button, or the copied markdown from one that finds
// it (v0.23.1). Both sides go through this key, which removes only markup that rendering removes:
// every backtick, asterisk, underscore and tilde (so pg_status and pgstatus key alike), backslash
// escapes, link targets, table pipes, separator rows and rules, leading heading, quote, bullet and
// list-number markers, fence lines, and runs of whitespace. A fence's language becomes a line of
// its own, as the page shows it above the block, and the case of one short line (at most two
// words) just before a quoted or fenced block is ignored, so ```bash and the page's "Bash" agree.
// That deliberately widens a byte comparison and nothing more: words, digits and other
// punctuation still count, and an empty key never matches. A language the page names differently
// (sh against Bash) still refuses, which leaves the tab open as before.
// It must stay self-contained: the in-page twin embeds it with toString().
export function renderedReviewKey(value) {
  const entries = [];
  let fenced = false;
  for (const raw of String(value ?? '').replace(/\r\n?/g, '\n').split('\n')) {
    const fence = raw.match(/^\s*(?:```+|~~~+)\s*([^\s`~]*)/);
    if (fence) {
      if (!fenced && fence[1]) entries.push({ raw: fence[1], quoted: false });
      fenced = !fenced;
      continue;
    }
    // A fenced line renders inside <pre>, which readReviewText quotes line by line.
    entries.push({ raw, quoted: fenced || /^\s*>/.test(raw) });
  }
  const clean = (raw) => {
    let line = raw.replace(/\\([!-/:-@[-`{-~])/g, '$1').trim();
    for (let before = ''; before !== line;) {
      before = line;
      line = line.replace(/^(?:>\s?|#{1,6}\s+|[-+*]\s+|\d+[.)]\s+)/, '').trim();
    }
    if (/^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$/.test(line) || /^(?:[-*_]\s*){3,}$/.test(line)) return '';
    return line
      .replace(/!?\[([^\]]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/g, '$1')
      .replace(/<((?:https?|mailto):[^>\s]*)>/g, '$1')
      .replace(/[`*_~]/g, '')
      .replace(/\|/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  };
  const texts = entries.map((entry) => clean(entry.raw));
  for (let i = 0; i < entries.length; i += 1) {
    if (!entries[i].quoted || !texts[i]) continue;
    let j = i - 1;
    while (j >= 0 && !texts[j]) j -= 1;
    // Only the line before a quoted run's first line, and only when it is short and unquoted.
    if (j < 0 || entries[j].quoted) continue;
    if (texts[j].length <= 24 && /^[A-Za-z][\w+#.-]*(?: [A-Za-z][\w+#.-]*)?$/.test(texts[j])) {
      texts[j] = texts[j].toLowerCase();
    }
  }
  return texts.filter(Boolean).join(' ');
}

function targetContext(marker, conversationUrl, {
  mutationToken,
  mutationExpiresAt,
  expectedReview = null,
} = {}) {
  if (!MARKER_SAFE_RE.test(marker ?? '')) throw new TypeError('a safe run marker is required');
  if (!CONVERSATION_URL_RE.test(conversationUrl ?? '')) {
    throw new TypeError('an exact ChatGPT conversation URL is required');
  }
  if (!MUTATION_TOKEN_RE.test(mutationToken ?? '')) {
    throw new TypeError('a safe mutation token is required');
  }
  if (!Number.isSafeInteger(mutationExpiresAt) || mutationExpiresAt <= 0) {
    throw new TypeError('a mutation expiry is required');
  }
  if (expectedReview !== null && typeof expectedReview !== 'string') {
    throw new TypeError('expected review bytes must be a string');
  }
  const conversationPath = new URL(conversationUrl).pathname;
  return String.raw`
    const expectedMarker = ${JSON.stringify(marker)};
    const expectedUrl = ${JSON.stringify(conversationUrl)};
    const expectedConversationPath = ${JSON.stringify(conversationPath)};
    const expectedFinalReview = ${JSON.stringify(expectedReview)};
    const mutationToken = ${JSON.stringify(mutationToken)};
    const mutationExpiresAt = ${mutationExpiresAt};
    const leaseRegistryName = ${JSON.stringify(LEASE_REGISTRY)};
    const revocationRegistryName = ${JSON.stringify(REVOCATION_REGISTRY)};
    const leaseRegistry = globalThis[leaseRegistryName] ??= Object.create(null);
    const revocationRegistry = globalThis[revocationRegistryName] ??= Object.create(null);
    const priorMutationLease = leaseRegistry[expectedMarker];
    const revokedUntil = Number(revocationRegistry[mutationToken] ?? 0);
    const mutationRevokedBeforeStart = Date.now() < revokedUntil;
    if (revokedUntil > 0 && !mutationRevokedBeforeStart) {
      delete revocationRegistry[mutationToken];
    }
    const mutationMayArm = Date.now() < mutationExpiresAt &&
      !mutationRevokedBeforeStart &&
      !(priorMutationLease?.token !== mutationToken &&
        priorMutationLease?.revoked !== true && Date.now() < priorMutationLease?.expiresAt);
    if (mutationMayArm) {
      leaseRegistry[expectedMarker] = {
        token: mutationToken,
        expiresAt: mutationExpiresAt,
        revoked: false,
      };
    }
    const mutationLeaseActive = () => {
      const lease = globalThis[leaseRegistryName]?.[expectedMarker];
      return lease?.token === mutationToken && lease.revoked !== true &&
        Date.now() < lease.expiresAt;
    };
    const releaseMutationLease = () => {
      if (globalThis[leaseRegistryName]?.[expectedMarker]?.token === mutationToken) {
        delete globalThis[leaseRegistryName][expectedMarker];
      }
      delete globalThis[revocationRegistryName]?.[mutationToken];
    };
    const isRunMarkerChar = (char) => /[A-Za-z0-9.-]/.test(char ?? '');
    // The browser-side twins of cdp-salvage.mjs's marker helpers. This expression is evaluated
    // inside the page and cannot import, so the fold is redeclared rather than shared — keep the
    // two copies identical. ASCII-only and length-preserving on purpose (#167): every index
    // below indexes back into the ORIGINAL, unfolded page text.
    const asciiFold = (value) => String(value ?? '').replace(/[A-Z]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 32));
    const sameMarker = (a, b) => !!a && !!b && asciiFold(a) === asciiFold(b);
    const lastExactMarkerAt = (text, wanted) => {
      const haystack = asciiFold(text);
      const needle = asciiFold(wanted);
      let found = -1;
      let from = 0;
      while (from <= haystack.length - needle.length) {
        const at = haystack.indexOf(needle, from);
        if (at < 0) break;
        const before = at > 0 ? haystack[at - 1] : '';
        const after = haystack[at + needle.length] ?? '';
        if (!isRunMarkerChar(before) && !isRunMarkerChar(after)) found = at;
        from = at + 1;
      }
      return found;
    };
    const lastExactRunMarkerAt = (text) => {
      let found = -1;
      for (const match of text.matchAll(/pg-run-[A-Za-z0-9.-]+/gi)) {
        const at = match.index;
        const before = at > 0 ? text[at - 1] : '';
        const after = text[at + match[0].length] ?? '';
        if (!isRunMarkerChar(before) && !isRunMarkerChar(after)) found = at;
      }
      return found;
    };
    const normalizeReviewBytes = (value) => String(value ?? '')
      .replace(/\r\n?/g, '\n').replace(/\n$/, '');
    const stripMarkerEcho = (value) => String(value ?? '').split('\n').map((line) => {
      const token = '(run marker: ' + expectedMarker + ')';
      const at = asciiFold(line).indexOf(asciiFold(token));
      if (at < 0) return line;
      return (line.slice(0, at) + line.slice(at + token.length)).replace(/[ \t]+$/, '');
    }).join('\n');
    const readReviewText = ${readReviewText.toString()};
    const reviewVerdictClaims = ${reviewVerdictClaims.toString()};
    const reviewTextContext = ${reviewTextContext.toString()};
    const renderedReviewKey = ${renderedReviewKey.toString()};
    const validateTarget = () => {
      if (!mutationLeaseActive()) return 'mutation-lease-expired';
      if (typeof location !== 'object' || location.href !== expectedUrl) return 'target-url-drift';
      const captured = readReviewText(document, expectedMarker);
      const text = captured.text;
      const context = reviewTextContext(text, expectedMarker, captured.promptAt);
      if (context.mixed) return 'target-mixed-review';
      if (lastExactMarkerAt(text, expectedMarker) < 0) return 'target-marker-missing';
      const verdictLine = context.verdict?.line ?? '';
      const verdictAt = context.verdict?.at ?? -1;
      const ownMarkerAt = lastExactMarkerAt(text, expectedMarker);
      const promptMarkerAt = verdictAt >= 0
        ? lastExactMarkerAt(text.slice(0, verdictAt), expectedMarker)
        : -1;
      if (expectedFinalReview === null && verdictAt > ownMarkerAt) {
        const answerMarker = verdictLine.match(/\(run marker:\s*(pg-run-[A-Za-z0-9.-]+)\s*\)/i)?.[1] ?? null;
        if (!answerMarker) return 'target-answer-marker-missing';
        if (!sameMarker(answerMarker, expectedMarker)) return 'target-cross-bound';
      }
      if (expectedFinalReview !== null) {
        if (verdictAt < 0 || promptMarkerAt < 0) return 'target-answer-incomplete';
        if (lastExactRunMarkerAt(text.slice(verdictAt + verdictLine.length)) >= 0) {
          return 'target-newer-run-marker';
        }
        const answerMarker = verdictLine.match(/\(run marker:\s*(pg-run-[A-Za-z0-9.-]+)\s*\)/i)?.[1] ?? null;
        if (!answerMarker) return 'target-answer-marker-missing';
        if (!sameMarker(answerMarker, expectedMarker)) return 'target-cross-bound';
        // #744: compare rendered forms, the twin of cdp-salvage.mjs's finalizerOwnership.
        const renderedReview = context.review;
        const pageKey = renderedReview
          ? renderedReviewKey(normalizeReviewBytes(stripMarkerEcho(renderedReview)))
          : '';
        if (!pageKey || pageKey !== renderedReviewKey(expectedFinalReview)) {
          return 'target-result-mismatch';
        }
      }
      return null;
    };
  `;
}

export function buildCancelOrganizerMutationExpression(marker, mutationToken, mutationExpiresAt) {
  if (!MARKER_SAFE_RE.test(marker ?? '')) throw new TypeError('a safe run marker is required');
  if (!MUTATION_TOKEN_RE.test(mutationToken ?? '')) {
    throw new TypeError('a safe mutation token is required');
  }
  if (!Number.isSafeInteger(mutationExpiresAt) || mutationExpiresAt <= 0) {
    throw new TypeError('a mutation expiry is required');
  }
  return `/* pro-gate-organizer:cancel */\n(() => {\n  const mutationToken = ${JSON.stringify(mutationToken)};\n  const mutationExpiresAt = ${mutationExpiresAt};\n  const registry = globalThis[${JSON.stringify(LEASE_REGISTRY)}] ??= Object.create(null);\n  const revocations = globalThis[${JSON.stringify(REVOCATION_REGISTRY)}] ??= Object.create(null);\n  revocations[mutationToken] = mutationExpiresAt;\n  const current = registry[${JSON.stringify(marker)}];\n  if (current?.token === mutationToken) current.revoked = true;\n  return current?.token !== mutationToken || current.revoked === true;\n})()`;
}

const interactionHelpers = String.raw`
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const normalize = (value) => String(value ?? '').replace(/\s+/g, ' ').trim().toLowerCase();
    const isVisible = (element) => {
      if (!element || !(element instanceof HTMLElement)) return false;
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
    };
    const labelFor = (element) => normalize([
      element?.getAttribute?.('aria-label'),
      element?.getAttribute?.('title'),
      element?.textContent,
    ].filter(Boolean).join(' '));
    const guardedDispatch = (element, event) => {
      const reason = validateTarget();
      if (reason) return reason;
      element.dispatchEvent(event);
      return null;
    };
    const guardedPress = (element) => {
      const rect = element.getBoundingClientRect();
      const eventInit = {
        bubbles: true,
        cancelable: true,
        view: window,
        clientX: rect.left + rect.width / 2,
        clientY: rect.top + rect.height / 2,
        button: 0,
      };
      const events = [];
      if (typeof PointerEvent === 'function') {
        events.push(new PointerEvent('pointerdown', {
          ...eventInit,
          buttons: 1,
          pointerId: 1,
          pointerType: 'mouse',
          isPrimary: true,
        }));
      }
      events.push(new MouseEvent('mousedown', { ...eventInit, buttons: 1 }));
      if (typeof PointerEvent === 'function') {
        events.push(new PointerEvent('pointerup', {
          ...eventInit,
          buttons: 0,
          pointerId: 1,
          pointerType: 'mouse',
          isPrimary: true,
        }));
      }
      events.push(new MouseEvent('mouseup', { ...eventInit, buttons: 0 }));
      events.push(new MouseEvent('click', { ...eventInit, buttons: 0 }));
      for (const event of events) {
        const reason = guardedDispatch(element, event);
        if (reason) return reason;
      }
      return null;
    };
    const dismiss = () => guardedDispatch(document, new KeyboardEvent('keydown', {
      key: 'Escape',
      code: 'Escape',
      bubbles: true,
    }));
    const findSidebarConversationLink = () => Array.from(document.querySelectorAll('a[href]'))
      .find((element) => {
        const href = element.getAttribute('href') ?? '';
        if (!href.startsWith('/c/') && !href.startsWith('https://chatgpt.com/c/')) return false;
        try {
          return new URL(href, location.href).pathname === expectedConversationPath;
        } catch {
          return false;
        }
      }) ?? null;
    const findSidebarMenuButton = () => {
      const link = findSidebarConversationLink();
      const row = link?.closest('li') ?? link?.parentElement;
      if (!row) return null;
      return Array.from(row.querySelectorAll('button,[role="button"]'))
        .find((element) => {
          if (!(element instanceof HTMLElement) || !isVisible(element)) return false;
          const label = labelFor(element);
          return label.includes('open conversation options') ||
            /^history-item-.*-options$/.test(element.getAttribute('data-testid') ?? '');
        }) ?? null;
    };
    const findOpenSidebarButton = () => Array.from(document.querySelectorAll('button,[role="button"]'))
      .find((element) => element instanceof HTMLElement && isVisible(element) &&
        labelFor(element).includes('open sidebar')) ?? null;
    const ensureSidebarMenuButton = async () => {
      let menuButton = findSidebarMenuButton();
      if (menuButton) return menuButton;
      const openSidebar = findOpenSidebarButton();
      if (!openSidebar || guardedPress(openSidebar)) return null;
      await sleep(350);
      menuButton = findSidebarMenuButton();
      return menuButton;
    };
    const findHeaderMenuButton = () => {
      const buttons = Array.from(document.querySelectorAll('button,[role="button"]'))
        .filter((element) => element instanceof HTMLElement && isVisible(element));
      const headerCandidates = buttons
        .map((element) => ({ element, label: labelFor(element), rect: element.getBoundingClientRect() }))
        .filter(({ label, rect }) =>
          rect.top < 180 &&
          rect.right > window.innerWidth - 420 &&
          (label.includes('more') ||
            label.includes('conversation options') ||
            label.includes('open menu') ||
            label.includes('więcej') ||
            label.includes('opcje')))
        .sort((a, b) => b.rect.right - a.rect.right);
      return headerCandidates[0]?.element ?? null;
    };
    const findConversationMenuButton = ({ allowHeader = true } = {}) =>
      findSidebarMenuButton() ?? (allowHeader ? findHeaderMenuButton() : null);
    const visibleMenuRoots = () => Array.from(document.querySelectorAll(
      '[role="menu"],[data-radix-menu-content],[data-testid*="menu" i]',
    )).filter((element) =>
      element instanceof HTMLElement && isVisible(element));
    const visibleMenuCandidates = () => visibleMenuRoots().flatMap((root) => Array.from(
      root.querySelectorAll('[role="menuitem"],[role="option"],button,div[tabindex],a'),
    )).filter((element) => element instanceof HTMLElement && isVisible(element));
    const visibleDialogs = () => Array.from(document.querySelectorAll('[role="dialog"]'))
      .filter((element) => element instanceof HTMLElement && isVisible(element));
`;

export function buildRenameConversationExpression(title, {
  marker,
  conversationUrl,
  mutationToken,
  mutationExpiresAt,
  expectedReview = null,
} = {}) {
  return `/* pro-gate-organizer:rename */
(() => {
  const expected = ${JSON.stringify(title)};
  ${targetContext(marker, conversationUrl, {
    mutationToken,
    mutationExpiresAt,
    expectedReview,
  })}
  ${interactionHelpers}
  const findRenameMenuItem = () => visibleMenuCandidates().find((element) => {
    const label = labelFor(element);
    if (!label || label.includes('delete')) return false;
    return label === 'rename' || label.includes('rename conversation') || label === 'zmień nazwę';
  }) ?? null;
  const findRenameInput = () => Array.from(document.querySelectorAll(
    'input[name="title-editor"],input[aria-label="Chat title"],input[aria-label="Tytuł czatu"]',
  )).find((element) => element instanceof HTMLInputElement && isVisible(element)) ??
    visibleDialogs().flatMap((dialog) => Array.from(dialog.querySelectorAll('input')))
      .find((element) => element instanceof HTMLInputElement && isVisible(element)) ?? null;
  const findSaveButton = () => visibleDialogs().flatMap((dialog) => Array.from(
    dialog.querySelectorAll('button,[role="button"]'),
  )).filter((element) => element instanceof HTMLElement && isVisible(element)).find((element) => {
    const label = labelFor(element);
    return label === 'save' || label === 'rename' || label === 'zapisz';
  }) ?? null;
  const commitInlineRename = (input) => {
    const focusError = validateTarget();
    if (focusError) return focusError;
    input.focus();
    const downError = guardedDispatch(input, new KeyboardEvent('keydown', {
      key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true,
    }));
    if (downError) return downError;
    return guardedDispatch(input, new KeyboardEvent('keyup', {
      key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true,
    }));
  };
  const openEditor = async () => {
    const targetError = validateTarget();
    if (targetError) return { error: targetError };
    const menuButton = await ensureSidebarMenuButton();
    if (!menuButton) return { error: 'conversation-menu-not-found' };
    // This template is not String.raw, so the regex escape is doubled: a bare \s here reached the
    // page as "s" and turned every "s" in the sidebar title into a space, so a renamed title with
    // an "s" never read as already renamed and the menu opened anyway.
    const sidebarTitle = String(findSidebarConversationLink()?.textContent ?? '')
      .replace(/\\s+/g, ' ').trim();
    if (sidebarTitle === expected) return { already: true };
    const menuError = guardedPress(menuButton);
    if (menuError) return { error: menuError };
    await sleep(350);
    const renameItem = findRenameMenuItem();
    if (!renameItem) {
      dismiss();
      return { error: 'rename-menu-item-not-found' };
    }
    const renameError = guardedPress(renameItem);
    if (renameError) {
      dismiss();
      return { error: renameError };
    }
    await sleep(350);
    const input = findRenameInput();
    if (!input) {
      dismiss();
      return { error: 'rename-input-not-found' };
    }
    return { input };
  };
  return (async () => {
    const editor = await openEditor();
    if (editor.already) {
      releaseMutationLease();
      return { status: 'already' };
    }
    if (!editor.input) {
      releaseMutationLease();
      return { status: 'skipped', reason: editor.error };
    }
    if (editor.input.value === expected) {
      dismiss();
      return { status: 'already' };
    }
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    if (!setter) {
      dismiss();
      return { status: 'skipped', reason: 'native-input-setter-not-found' };
    }
    const editError = validateTarget();
    if (editError) {
      dismiss();
      return { status: 'skipped', reason: editError };
    }
    setter.call(editor.input, expected);
    const inputError = guardedDispatch(editor.input, new InputEvent('input', {
      bubbles: true, inputType: 'insertText', data: expected,
    }));
    if (inputError) {
      dismiss();
      return { status: 'skipped', reason: inputError };
    }
    const changeError = guardedDispatch(editor.input, new Event('change', { bubbles: true }));
    if (changeError) {
      dismiss();
      return { status: 'skipped', reason: changeError };
    }
    const save = findSaveButton();
    if (save) {
      const saveError = guardedPress(save);
      if (saveError) {
        dismiss();
        return { status: 'skipped', reason: saveError };
      }
    } else if (editor.input.name === 'title-editor' ||
               normalize(editor.input.getAttribute('aria-label')).includes('chat title') ||
               normalize(editor.input.getAttribute('aria-label')).includes('tytuł czatu')) {
      const commitError = validateTarget();
      if (commitError) {
        dismiss();
        return { status: 'skipped', reason: commitError };
      }
      const commitDispatchError = commitInlineRename(editor.input);
      if (commitDispatchError) {
        dismiss();
        return { status: 'skipped', reason: commitDispatchError };
      }
    } else {
      dismiss();
      return { status: 'skipped', reason: 'rename-save-not-found' };
    }
    await sleep(500);
    const verification = await openEditor();
    if (verification.already) return { status: 'renamed' };
    if (!verification.input) return { status: 'skipped', reason: 'rename-not-verifiable' };
    const exact = verification.input.value === expected;
    dismiss();
    return exact
      ? { status: 'renamed' }
      : { status: 'skipped', reason: 'rename-not-confirmed' };
  })().catch((error) => ({
    status: 'failed',
    error: error instanceof Error ? error.message : String(error),
  })).finally(releaseMutationLease);
})()`;
}

export function buildArchiveConversationExpression({
  marker,
  conversationUrl,
  mutationToken,
  mutationExpiresAt,
  expectedReview = null,
} = {}) {
  return `/* pro-gate-organizer:archive */
(() => {
  ${targetContext(marker, conversationUrl, {
    mutationToken,
    mutationExpiresAt,
    expectedReview,
  })}
  ${interactionHelpers}
  const hasUnarchiveMenuItem = () => visibleMenuCandidates().some((element) => {
    const label = labelFor(element);
    return label.includes('unarchive') || label.includes('restore') ||
      label.includes('przywróć') || label.includes('przywroc');
  });
  const findArchiveMenuItem = () => visibleMenuCandidates().find((element) => {
    const label = labelFor(element);
    if (!label || label.includes('delete') || label.includes('unarchive') || label.includes('restore')) return false;
    return label === 'archive' || label.includes('archive conversation') || label === 'archiwizuj';
  }) ?? null;
  const findArchiveConfirmationButton = () => visibleDialogs().flatMap((dialog) => Array.from(
    dialog.querySelectorAll('button,[role="button"]'),
  )).filter((element) => element instanceof HTMLElement && isVisible(element)).find((element) => {
    const label = labelFor(element);
    if (!label || label.includes('delete') || label.includes('unarchive') || label.includes('restore')) return false;
    return label === 'archive' || label === 'archiwizuj' || label.includes('archive conversation');
  }) ?? null;
  const hasArchiveToast = () => Array.from(document.querySelectorAll(
    '[role="status"],[role="alert"],[data-testid*="toast"],[class*="toast"],[class*="snackbar"]',
  )).filter((element) => element instanceof HTMLElement && isVisible(element))
    .map((element) => labelFor(element)).some((label) =>
      label.includes('archived') || label.includes('conversation archived') ||
      label.includes('chat archived') || label.includes('zarchiwizowano') || label.includes('archiwum'));
  const verifyArchivedStateFromMenu = async () => {
    if (validateTarget()) return false;
    const menuButton = findConversationMenuButton();
    if (!menuButton || guardedPress(menuButton)) return false;
    await sleep(300);
    const archived = hasUnarchiveMenuItem();
    dismiss();
    return archived;
  };
  return (async () => {
    const targetError = validateTarget();
    if (targetError) return { status: 'skipped', reason: targetError };
    const menuButton = findConversationMenuButton();
    if (!menuButton) return { status: 'skipped', reason: 'conversation-menu-not-found' };
    const menuError = guardedPress(menuButton);
    if (menuError) return { status: 'skipped', reason: menuError };
    await sleep(350);
    if (hasUnarchiveMenuItem()) {
      dismiss();
      return { status: 'already' };
    }
    const archiveItem = findArchiveMenuItem();
    if (!archiveItem) {
      dismiss();
      return { status: 'skipped', reason: 'archive-menu-item-not-found' };
    }
    const archiveError = guardedPress(archiveItem);
    if (archiveError) {
      dismiss();
      return { status: 'skipped', reason: archiveError };
    }
    await sleep(350);
    const confirm = findArchiveConfirmationButton();
    if (confirm) {
      const confirmError = guardedPress(confirm);
      if (confirmError) {
        dismiss();
        return { status: 'skipped', reason: confirmError };
      }
      await sleep(500);
    }
    const verifyDeadline = Date.now() + 3000;
    while (Date.now() < verifyDeadline) {
      if (location.href !== expectedUrl || hasArchiveToast()) return { status: 'archived' };
      await sleep(150);
    }
    return await verifyArchivedStateFromMenu()
      ? { status: 'archived' }
      : { status: 'skipped', reason: 'archive-not-confirmed' };
  })().catch((error) => ({
    status: 'failed',
    error: error instanceof Error ? error.message : String(error),
  })).finally(releaseMutationLease);
})()`;
}

// ChatGPT and Gemini account-level rate-limit copy. Deliberately NOT a generic /rate.?limit/ —
// review findings routinely discuss rate limits.
export const THROTTLE_RE = /making requests too quickly|temporarily limited access to your conversations|reached your (?:usage |daily |weekly |5-hour |five-hour )?limit|you(?:'ve| have) reached (?:the |your )?(?:usage )?limit|continue(?: your conversation)? with flash-lite/i;

// #162: the limiter's MODAL over a rendered conversation. Whole-page text shape cannot see it —
// the page is long and carries the run marker, so the interstitial guard (short, marker-less)
// never matches and the probe reads "generating" for hours. Detect the dialog ELEMENT instead:
// a visible modal container whose own text carries the throttle copy. Conversation text lives
// outside any dialog, so a review that merely QUOTES the phrase never matches, and a dialog
// that renders a run marker is a conversation surface, not the limiter. Evaluates to the
// dialog text (already bounded by the admission cap below, and returned whole so the caller's
// own THROTTLE_RE recheck sees the same bytes the in-page test matched), or null.
export function buildThrottleModalExpression() {
  return String.raw`(() => {
    /* pro-gate:throttle-modal */
    const pattern = new RegExp(${JSON.stringify(THROTTLE_RE.source)}, 'i');
    const markerPattern = /pg-run-[A-Za-z0-9.-]+/;
    const text = (node) => (node?.innerText || node?.textContent || '').trim();
    const visible = (node) => {
      try { return node.getClientRects().length > 0; } catch { return true; }
    };
    const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"], [role="alert"], resque-banner, chat-app-banners'));
    for (const dialog of dialogs) {
      const value = text(dialog);
      if (!value || value.length > 2000) continue;
      if (markerPattern.test(value)) continue;
      if (!pattern.test(value)) continue;
      if (!visible(dialog)) continue;
      return value;
    }
    return null;
  })()`;
}
