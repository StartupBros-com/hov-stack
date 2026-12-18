// Browser-side readers shared by cdp-salvage.mjs and gemini-cdp's tests: the review-text reader
// for a Gemini conversation, the verdict-claim and rendered-text helpers, and the throttle
// detectors. Read-only: nothing here clicks or mutates a conversation. The ChatGPT sidebar
// rename/archive actions went with the ChatGPT provider (#1490).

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
    // #326: when Gemini cannot answer, it leaves the reply body empty and renders its own failure
    // notice ("Can't reach Gemini.") in a <response-failure-notice> beside message-content, never
    // inside it. That notice is the turn's text: read as an empty answer, a finished failed turn
    // looked like one still generating until the salvage budget ran out.
    const noticeTurns = new Set();
    const readTurn = (turn) => {
      if (turn.tagName?.toLowerCase() === 'model-response') {
        const content = turn.querySelector?.('message-content .markdown-main-panel')
          ?? turn.querySelector?.('message-content')
          ?? turn;
        const body = readGeminiDom(content);
        if (body.trim()) return body;
        const notice = turn.querySelector?.('response-failure-notice');
        if (!notice || notice.closest?.('message-content')) return body;
        const noticeText = readGeminiDom(notice.querySelector?.('.failure-message') ?? notice)
          .replace(/\s+/g, ' ').trim();
        if (!noticeText) return body;
        noticeTurns.add(turn);
        return noticeText;
      }
      return read(turn);
    };
    const text = 'run marker: ' + marker + '\n' + following.map(readTurn).join('\n\n');
    let scope = { following: -1, assistantLast: false, finished: false, generating: true, href: null };
    try {
      const answer = following.length === 1 ? following[0] : null;
      const assistantLast = !!answer && answer.tagName?.toLowerCase() === 'model-response'
        && answer === geminiTurns[geminiTurns.length - 1];
      const footerComplete = assistantLast
        && (answer.querySelector?.('.response-footer.complete') ?? null) !== null;
      const finished = assistantLast && (
        footerComplete
        || (answer.querySelector?.('button[aria-label="Copy"]') ?? null) !== null
      );
      const generating = document.querySelector('pending-response') !== null
        || document.querySelector('button[aria-label*="Stop" i]') !== null
        || (assistantLast && (answer.querySelector?.('[aria-busy="true"], [role="progressbar"]') ?? null) !== null);
      const href = typeof document.location?.href === 'string' ? document.location.href : null;
      const failureNotice = assistantLast && noticeTurns.has(answer);
      scope = { following: following.length, assistantLast, finished, footerComplete, generating, href, failureNotice };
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

// Account-level rate-limit copy. Deliberately NOT a generic /rate.?limit/ — review findings
// routinely discuss rate limits. The first two phrases are the retired ChatGPT provider's
// interstitial (#1490); they stay because a missed phrase fails open and they cost nothing.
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
