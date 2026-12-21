import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  GEMINI_CDP_VERSION,
  GEMINI_CONVERSATION_URL_RE,
  expectedPickerAriaMatches,
  extractConversationId,
  extractUsageWindow,
  geminiAppUrl,
  geminiUsageUrl,
  normalizeModel,
  normalizeThinking,
  parseArgs,
  parseDurationSeconds,
  parseUsageText,
  resolvedModelLabel,
  toBrowserFilePath,
} from '../bin/gemini-cdp.mjs';
import { readReviewText, renderedReviewKey, THROTTLE_RE } from '../bin/cdp-organizer-expressions.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..');
const GEMINI_BIN = path.join(ROOT, 'bin', 'gemini-cdp.mjs');
const SALVAGE_BIN = path.join(ROOT, 'bin', 'cdp-salvage.mjs');
const DOCTOR_BIN = path.join(ROOT, 'bin', 'pro-gate-doctor.sh');
const INSTALL_BIN = path.join(ROOT, 'install.sh');
const LIB_SH = path.join(ROOT, 'lib', 'pro-gate-lib.sh');
const WS_MAGIC = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

function wsTextFrame(payload) {
  const data = Buffer.from(payload, 'utf8');
  if (data.length < 126) return Buffer.concat([Buffer.from([0x81, data.length]), data]);
  const head = Buffer.alloc(4);
  head[0] = 0x81;
  head[1] = 126;
  head.writeUInt16BE(data.length, 2);
  return Buffer.concat([head, data]);
}

function wsClientDecoder(onText) {
  let buf = Buffer.alloc(0);
  return (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    for (;;) {
      if (buf.length < 2) return;
      const opcode = buf[0] & 0x0f;
      const masked = (buf[1] & 0x80) !== 0;
      let len = buf[1] & 0x7f;
      let off = 2;
      if (len === 126) {
        if (buf.length < 4) return;
        len = buf.readUInt16BE(2);
        off = 4;
      } else if (len === 127) {
        if (buf.length < 10) return;
        len = Number(buf.readBigUInt64BE(2));
        off = 10;
      }
      const maskBytes = masked ? 4 : 0;
      if (buf.length < off + maskBytes + len) return;
      const mask = masked ? buf.subarray(off, off + 4) : null;
      off += maskBytes;
      const payload = Buffer.from(buf.subarray(off, off + len));
      buf = buf.subarray(off + len);
      if (mask) for (let i = 0; i < payload.length; i += 1) payload[i] ^= mask[i % 4];
      if (opcode === 1) onText(payload.toString('utf8'));
      if (opcode === 8) return;
    }
  };
}

// Start a lightweight mock Chrome CDP server driving stateful Gemini UI simulation.
async function startMockGeminiCdp(scenario = {}) {
  const tabs = new Map();
  const sockets = new Set();
  let nextTabId = 1;
  const log = {
    openedUrls: [],
    closedIds: [],
    navigatedUrls: [],
    fileUploads: [],
    insertedTexts: [],
    sentPrompts: 0,
    bringToFrontCount: 0,
  };

  for (const seed of scenario.seedTabs || []) {
    const id = seed.id || `seed-${nextTabId++}`;
    tabs.set(id, {
      id,
      url: seed.url,
      type: 'page',
      state: { ...seed },
    });
  }

  let port = 0;
  const server = createServer((req, res) => {
    const reqUrl = new URL(req.url, `http://127.0.0.1:${port}`);
    if (reqUrl.pathname === '/json/version') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ Browser: 'MockChrome/130' }));
      return;
    }
    if (reqUrl.pathname === '/json') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      const list = [...tabs.values()].map((t) => ({
        id: t.id,
        type: t.type,
        url: t.url,
        webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/page/${t.id}`,
      }));
      res.end(JSON.stringify(list));
      return;
    }
    if (reqUrl.pathname === '/json/new') {
      const targetUrl = decodeURIComponent(reqUrl.search.slice(1) || 'about:blank');
      const id = `tab-${nextTabId++}`;
      log.openedUrls.push(targetUrl);
      const tab = {
        id,
        type: 'page',
        url: targetUrl,
        state: {
          modeLabel: scenario.initialModeLabel || 'Open mode picker, currently Neon',
          menuOpen: false,
          thinkingOpen: false,
          tempChat: false,
          attachedFiles: [],
          promptText: '',
          submitted: false,
          pollTicks: 0,
          doneAfterTicks: scenario.doneAfterTicks ?? 2,
          forceAriaAfterSelect: scenario.forceAriaAfterSelect ?? null,
          usageText: scenario.usageText ?? 'Usage limits\nULTRA\nCurrent usage\n1% used\nResets at 2:22 AM\nWeekly limit\nResets Dec 15 at 4:22 AM\n0% used\nUsage settings\nExtra usage\nOff',
          bannerText: scenario.bannerText ?? '',
          failureNotice: scenario.failureNotice ?? '',
          noticeFooter: scenario.noticeFooter ?? true,
          responseText: scenario.responseText ?? '[P0] None\n\nVERDICT: SHIP — clean diff',
          conversationId: scenario.conversationId ?? 'eaf61820f84cb158',
          signedOut: scenario.signedOut ?? false,
          hidden: scenario.hidden ?? false,
        },
      };
      tabs.set(id, tab);
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        id,
        type: 'page',
        url: targetUrl,
        webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/page/${id}`,
      }));
      return;
    }
    if (reqUrl.pathname.startsWith('/json/close/')) {
      const id = decodeURIComponent(reqUrl.pathname.slice('/json/close/'.length));
      log.closedIds.push(id);
      tabs.delete(id);
      res.writeHead(200, { 'Content-Type': 'text/plain' });
      res.end('Target is closing');
      return;
    }
    res.writeHead(404);
    res.end();
  });

  server.on('upgrade', (req, socket) => {
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
    socket.on('error', () => {}); // a driver that exits mid-connection resets its socket
    const tabId = decodeURIComponent(req.url.split('/').pop() || '');
    const key = req.headers['sec-websocket-key'];
    const accept = createHash('sha1').update(key + WS_MAGIC).digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n' +
      'Upgrade: websocket\r\n' +
      'Connection: Upgrade\r\n' +
      `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );

    const handleCommand = (msg) => {
      const tab = tabs.get(tabId);
      const reply = (result) => socket.write(wsTextFrame(JSON.stringify({ id: msg.id, result })));
      if (!tab) return reply({});
      const s = tab.state;

      if (msg.method === 'Page.enable' || msg.method === 'Runtime.enable' || msg.method === 'DOM.enable') {
        return reply({});
      }
      if (msg.method === 'Page.bringToFront') {
        s.hidden = false;
        log.bringToFrontCount += 1;
        return reply({});
      }
      if (msg.method === 'Page.navigate') {
        tab.url = msg.params.url;
        log.navigatedUrls.push(tab.url);
        return reply({ frameId: 'main' });
      }
      if (msg.method === 'DOM.getDocument') {
        return reply({ root: { nodeId: 1 } });
      }
      if (msg.method === 'DOM.querySelectorAll') {
        return reply({ nodeIds: [10, 11] });
      }
      if (msg.method === 'DOM.getAttributes') {
        if (msg.params.nodeId === 10) return reply({ attributes: ['class', 'hidden-file-input', 'accept', 'image/*,video/*'] });
        return reply({ attributes: ['class', 'hidden-file-input', 'accept', '.txt,.diff,.patch,.md,.ts'] });
      }
      if (msg.method === 'DOM.setFileInputFiles') {
        log.fileUploads.push({ nodeId: msg.params.nodeId, files: msg.params.files });
        s.attachedFiles = msg.params.files.map((f) => path.basename(f));
        return reply({});
      }
      if (msg.method === 'Input.insertText') {
        log.insertedTexts.push(msg.params.text);
        s.promptText += msg.params.text;
        return reply({});
      }
      if (msg.method === 'Input.dispatchKeyEvent') {
        if (msg.params.type === 'keyDown' && msg.params.key === 'Enter') {
          s.submitted = true;
          log.sentPrompts += 1;
          if (!s.tempChat && tab.url.endsWith('/app')) {
            tab.url = `${tab.url}/${s.conversationId}`;
          }
        }
        return reply({});
      }
      if (msg.method === 'Runtime.evaluate') {
        const expr = String(msg.params.expression || '');
        if (typeof scenario.customEval === 'function') {
          const custom = scenario.customEval(tab, expr);
          if (custom !== undefined) return reply({ result: { value: custom } });
        }
        if (expr.includes('current usage|weekly limit') || (tab.url.includes('/usage') && expr.includes('signedOut'))) {
          return reply({ result: { value: { href: tab.url, text: s.usageText, signedOut: s.signedOut } } });
        }
        if (expr.includes('hasSNlM0e') && expr.includes('modeAria')) {
          return reply({
            result: {
              value: {
                href: tab.url,
                ready: !s.signedOut,
                signedOut: s.signedOut,
                hasSNlM0e: !s.signedOut,
                modeAria: s.modeLabel,
              },
            },
          });
        }
        if (expr.includes('Turn on temporary chat')) {
          s.tempChat = true;
          return reply({ result: { value: 'clicked' } });
        }
        if (expr.includes('Turn off temporary chat')) {
          return reply({ result: { value: s.tempChat } });
        }
        if (expr.includes('btn.click()') && expr.includes('bard-mode-menu-button')) {
          s.menuOpen = true;
          return reply({ result: { value: true } });
        }
        if (expr.includes("Boolean(document.querySelector('[data-test-id=\"gem-mode-menu\"]'))")) {
          return reply({ result: { value: s.menuOpen } });
        }
        if (expr.includes('bard-mode-option-')) {
          s.menuOpen = false;
          if (expr.includes('95a4c0abcba24364')) s.modeLabel = 'Open mode picker, currently Carbon';
          else if (expr.includes('797f3d0293f288ad')) s.modeLabel = 'Open mode picker, currently Neon';
          else if (expr.includes('56fdd199312815e2')) s.modeLabel = 'Open mode picker, currently Hydrogen';
          else s.modeLabel = 'Open mode picker, currently Auto';
          return reply({ result: { value: { ok: true, alreadyChecked: false, text: s.modeLabel } } });
        }
        if (expr.includes('thinking-trigger-not-found')) {
          s.thinkingOpen = true;
          return reply({ result: { value: { ok: true } } });
        }
        if (expr.includes('thinking-option-disabled')) {
          s.thinkingOpen = false;
          s.menuOpen = false;
          if (s.forceAriaAfterSelect !== null) {
            s.modeLabel = s.forceAriaAfterSelect;
          } else if (expr.includes('^High')) {
            s.modeLabel = `${s.modeLabel.replace(/\s+(Medium|High)$/i, '')} High`;
          } else if (expr.includes('^Medium')) {
            s.modeLabel = `${s.modeLabel.replace(/\s+(Medium|High)$/i, '')} Medium`;
          }
          return reply({ result: { value: { ok: true, text: 'High Extra thorough' } } });
        }
        if (expr.startsWith(`document.querySelector('[data-test-id="bard-mode-menu-button"]')`)) {
          return reply({ result: { value: s.modeLabel } });
        }
        if (expr.includes('attachment-chip')) {
          return reply({
            result: {
              value: {
                previews: s.attachedFiles.length,
                matched: s.attachedFiles.length,
                spinners: 0,
                errText: '',
              },
            },
          });
        }
        if (expr.includes('editor.focus()')) {
          s.promptText = '';
          return reply({ result: { value: true } });
        }
        if (expr.includes('button.send-button:not([disabled])')) {
          s.submitted = true;
          log.sentPrompts += 1;
          if (!s.tempChat && tab.url.endsWith('/app')) {
            tab.url = `${tab.url}/${s.conversationId}`;
          }
          return reply({ result: { value: 'clicked' } });
        }
        if (expr.includes('editor?.innerText') && !expr.includes('userQueries')) {
          return reply({ result: { value: s.promptText.trim().length } });
        }
        if (expr.includes('userQueries') && expr.includes('footerComplete')) {
          s.pollTicks += 1;
          const streamDone = s.submitted && s.pollTicks >= s.doneAfterTicks;
          const painted = streamDone && !s.hidden;
          // #326: a failed turn keeps an empty reply body and shows Gemini's failure notice.
          const notice = streamDone && s.failureNotice ? s.failureNotice : '';
          return reply({
            result: {
              value: {
                href: tab.url,
                userQueries: s.submitted ? 1 : 0,
                pending: s.submitted && !streamDone,
                stopBtn: s.submitted && !streamDone,
                responseCount: s.submitted ? 1 : 0,
                footerComplete: notice ? s.noticeFooter : painted,
                busy: false,
                copyBtn: notice ? false : painted,
                contentLen: notice ? 0 : (painted ? s.responseText.length : 0),
                failureNotice: notice,
                editorLen: 0,
                bannerText: s.bannerText,
                modeAria: s.modeLabel,
                hidden: s.hidden,
              },
            },
          });
        }
        if (expr.includes('SKIP_TAGS')) {
          const m = s.promptText.match(/\b(pg-run-[A-Za-z0-9.-]+)\b/);
          const body = m ? s.responseText.replaceAll('{{MARKER}}', m[1]) : s.responseText;
          return reply({ result: { value: body } });
        }
        return reply({ result: { value: null } });
      }
      return reply({});
    };

    socket.on('data', wsClientDecoder((raw) => {
      try { handleCommand(JSON.parse(raw)); } catch {}
    }));
  });

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  port = server.address().port;
  return {
    port,
    tabs,
    log,
    close: () => new Promise((resolve) => {
      for (const s of sockets) s.destroy();
      server.closeAllConnections?.();
      server.close(resolve);
    }),
  };
}

function runProcess(cmd, args, env = {}) {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, { env: { ...process.env, ...env } });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (d) => { stdout += d.toString(); });
    child.stderr.on('data', (d) => { stderr += d.toString(); });
    child.on('close', (code) => resolve({ code, stdout, stderr }));
  });
}

test('unit: model, thinking, URL, usage, and fail-closed aria verification helpers', () => {
  assert.equal(normalizeModel('gemini-4-carbon')?.key, 'gemini-4-carbon');
  assert.equal(normalizeModel('Carbon')?.key, 'gemini-4-carbon');
  assert.equal(normalizeModel('neon')?.key, 'gemini-4-neon');
  assert.equal(normalizeModel('gpt-6-pro'), null);

  assert.equal(normalizeThinking('HIGH')?.key, 'high');
  assert.equal(normalizeThinking('ultra'), null);

  assert.equal(parseDurationSeconds('60m'), 3600);
  assert.equal(parseDurationSeconds('90s'), 90);
  assert.equal(parseDurationSeconds('0'), null);

  assert.equal(geminiAppUrl('1'), 'https://gemini.google.com/u/1/app');
  assert.equal(geminiAppUrl(''), 'https://gemini.google.com/app');
  assert.equal(geminiAppUrl('abc'), null);
  assert.equal(geminiUsageUrl('1'), 'https://gemini.google.com/u/1/usage');

  // Critical reset-to-Low trap: "currently Carbon" MUST NOT satisfy Carbon High!
  const carbon = normalizeModel('gemini-4-carbon');
  const high = normalizeThinking('high');
  const low = normalizeThinking('low');
  assert.equal(expectedPickerAriaMatches('Open mode picker, currently Carbon', carbon, high), false);
  assert.equal(expectedPickerAriaMatches('Open mode picker, currently Carbon Medium', carbon, high), false);
  assert.equal(expectedPickerAriaMatches('Open mode picker, currently Carbon High', carbon, high), true);
  assert.equal(expectedPickerAriaMatches('Open mode picker, currently Carbon', carbon, low), true);
  assert.equal(expectedPickerAriaMatches('Open mode picker, currently Carbon High', carbon, low), false);
  assert.equal(resolvedModelLabel(carbon, high), 'Gemini 4 Carbon (High)');

  // Conversation URL regex accepts persistent Gemini chats and rejects root / usage pages.
  assert.equal(GEMINI_CONVERSATION_URL_RE.test('https://gemini.google.com/u/1/app/eaf61820f84cb158'), true);
  assert.equal(GEMINI_CONVERSATION_URL_RE.test('https://gemini.google.com/app/eaf61820f84cb158'), true);
  assert.equal(GEMINI_CONVERSATION_URL_RE.test('https://gemini.google.com/u/1/app'), false);
  assert.equal(GEMINI_CONVERSATION_URL_RE.test('https://gemini.google.com/u/1/usage'), false);
  assert.equal(extractConversationId('https://gemini.google.com/u/1/app/eaf61820f84cb158'), 'eaf61820f84cb158');

  const okUsage = parseUsageText('Usage limits\nULTRA\nCurrent usage\n1% used\nResets at 2:22 AM\nWeekly limit\nResets Dec 15 at 4:22 AM\n0% used\nUsage settings\nExtra usage\nOff');
  assert.deepEqual(okUsage, {
    fiveHourPct: 1,
    fiveHourReset: 'at 2:22 AM',
    weeklyPct: 0,
    weeklyReset: 'Dec 15 at 4:22 AM',
    extraUsage: 'off',
    exhausted: false,
  });

  // Live /u/1/usage includes an "info" icon line, can follow >5,000 chars of sidebar history,
  // and may repeat "Current usage" in trailing explanatory copy — extractUsageWindow must keep
  // the real meters intact instead of jumping past them.
  const longSidebar = 'Recent chat title entry\n'.repeat(250);
  const fullLiveBody = `${longSidebar}Usage limits\nULTRA\nCurrent usage\ninfo\n1% used\nResets at 5:22 PM\nWeekly limit\nResets Dec 22 at 4:22 AM\n0% used\nUsage settings\nExtra usage\nOff\nLearn more about Current usage policies.`;
  const windowed = extractUsageWindow(fullLiveBody);
  assert.match(windowed, /Usage limits/);
  assert.deepEqual(parseUsageText(windowed), {
    fiveHourPct: 1,
    fiveHourReset: 'at 5:22 PM',
    weeklyPct: 0,
    weeklyReset: 'Dec 22 at 4:22 AM',
    extraUsage: 'off',
    exhausted: false,
  });

  const fullUsage = parseUsageText('Current usage\n100% used\nResets at 5:00 AM\nWeekly limit\n20% used');
  assert.equal(fullUsage.exhausted, true);

  assert.equal(THROTTLE_RE.test("You've reached your usage limit for Gemini."), true);
  assert.equal(THROTTLE_RE.test('Continue your conversation with Flash-Lite'), true);

  const parsed = parseArgs(['-e', 'browser', '-m', 'gemini-4-carbon', '--browser-attachments', 'never', '--chatgpt-url', 'https://chatgpt.com/g/foo', '-p', 'hi'], {});
  assert.equal(parsed.browserAttachments, 'never');
  assert.equal(toBrowserFilePath('/tmp/sample.diff', 'posix'), '/tmp/sample.diff');
  if (process.platform === 'linux' && fs.existsSync('/usr/bin/wslpath')) {
    assert.match(toBrowserFilePath('/tmp', 'windows'), /^\\\\wsl/i);
  }
});

test('unit: readReviewText extracts Gemini user-query + model-response turns and completion scope', () => {
  const marker = 'pg-run-StartupBros-com-hov-stack-1419-1797300000-42';
  const makeNode = (tag, attrs = {}, text = '', children = []) => ({
    tagName: tag.toUpperCase(),
    innerText: text,
    textContent: text,
    children,
    getAttribute: (k) => attrs[k] ?? null,
    matches: (sel) => sel.split(',').some((s) => s.trim().toUpperCase() === tag.toUpperCase()),
    querySelector: (sel) => {
      const parts = sel.split(',').map((s) => s.trim());
      const walk = (nodes) => {
        for (const n of nodes) {
          if (parts.some((p) =>
            (p === '.response-footer.complete' && (n.attrs?.class || '').includes('response-footer') && (n.attrs?.class || '').includes('complete'))
            || (p === 'button[aria-label="Copy"]' && n.tagName === 'BUTTON' && n.attrs?.['aria-label'] === 'Copy')
            || (p === 'message-content .markdown-main-panel' && (n.attrs?.class || '').includes('markdown-main-panel'))
            || (p === 'message-content' && n.tagName === 'MESSAGE-CONTENT')
            || (p === '[aria-busy="true"]' && n.attrs?.['aria-busy'] === 'true')
            || (p === '[role="progressbar"]' && n.attrs?.role === 'progressbar')
          )) return n;
          const sub = walk(n.children || []);
          if (sub) return sub;
        }
        return null;
      };
      return walk(children);
    },
    attrs,
  });

  const panel = makeNode('div', { class: 'markdown-main-panel', 'aria-busy': 'false' }, `[P1] foo.js:10 bug\n\nVERDICT: FIX-FIRST — fix bug (run marker: ${marker})`);
  const msgContent = makeNode('message-content', {}, panel.innerText, [panel]);
  const footer = makeNode('div', { class: 'response-footer gap complete' }, '');
  const copyBtn = makeNode('button', { 'aria-label': 'Copy' }, '');
  const userTurn = makeNode('user-query', {}, `Review this PR.\n(run marker: ${marker})`);
  const modelTurn = makeNode('model-response', {}, panel.innerText, [msgContent, footer, copyBtn]);

  const doc = {
    location: { href: 'https://gemini.google.com/u/1/app/eaf61820f84cb158' },
    body: makeNode('body', {}, ''),
    querySelectorAll: (sel) => (sel.includes('user-query') ? [userTurn, modelTurn] : []),
    querySelector: () => null,
  };

  const result = readReviewText(doc, marker);
  assert.equal(result.promptAt, 0);
  assert.match(result.text, /VERDICT: FIX-FIRST/);
  assert.deepEqual(result.scope, {
    following: 1,
    assistantLast: true,
    finished: true,
    footerComplete: true,
    generating: false,
    href: 'https://gemini.google.com/u/1/app/eaf61820f84cb158',
    failureNotice: false,
  });

  // Live regression: Gemini injects <response-element class="no-md"><source-footnote> and
  // <sources-carousel-inline><source-inline-chip>lib.diff</...></sources-carousel-inline> inside <p>.
  // readReviewText must omit both so finalizer renderedReviewKey matches EXTRACT_MARKDOWN_EXPR output.
  const mkText = (v) => ({ nodeType: 3, nodeValue: v, textContent: v });
  const mkEl = (tag, cls = '', childNodes = []) => {
    const classes = cls.split(/\s+/).filter(Boolean);
    const children = childNodes.filter((c) => c.nodeType === 1);
    const txt = childNodes.map((c) => c.textContent || c.nodeValue || '').join('');
    return {
      nodeType: 1,
      tagName: tag.toUpperCase(),
      classList: { contains: (c) => classes.includes(c) },
      childNodes,
      children,
      innerText: txt,
      textContent: txt,
      matches: (sel) => sel.split(',').some((s) => s.trim().toUpperCase() === tag.toUpperCase()),
      querySelector: () => null,
    };
  };
  const citedP = mkEl('p', '', [
    mkEl('span', '', [mkText('Reviewed '), mkEl('code', '', [mkText('lib/pro-gate-lib.sh')])]),
    mkEl('span', '', [mkEl('response-element', 'no-md', [mkEl('source-footnote', '', [])])]),
    mkEl('span', '', [mkText('. Verified Bash 3.2.')]),
    mkEl('sources-carousel-inline', '', [
      mkText('   '),
      mkEl('source-inline-chip', '', [mkEl('button', '', [mkText('lib.diff')])]),
    ]),
  ]);
  const verdictP = mkEl('p', '', [mkText(`VERDICT: SHIP — clean (run marker: ${marker})`)]);
  const panelWithCitations = mkEl('div', 'markdown-main-panel', [citedP, verdictP]);
  panelWithCitations.attrs = { class: 'markdown-main-panel', 'aria-busy': 'false' };
  const citedModel = makeNode('model-response', {}, '', [
    makeNode('message-content', {}, '', [panelWithCitations]),
    footer,
    copyBtn,
  ]);
  const citedDoc = {
    location: { href: 'https://gemini.google.com/u/1/app/350eabf96b007c29' },
    body: makeNode('body', {}, ''),
    querySelectorAll: (sel) => (sel.includes('user-query') ? [userTurn, citedModel] : []),
    querySelector: () => null,
  };
  const citedRes = readReviewText(citedDoc, marker);
  assert.doesNotMatch(citedRes.text, /lib\.diff/);
  const strippedPage = citedRes.text
    .replace(/^run marker: [^\n]+\n/, '')
    .replace(` (run marker: ${marker})`, '');
  const expectedSaved = 'Reviewed `lib/pro-gate-lib.sh`. Verified Bash 3.2.\n\nVERDICT: SHIP — clean';
  assert.equal(renderedReviewKey(strippedPage), renderedReviewKey(expectedSaved));
});

test('e2e mock-CDP: gemini-cdp happy path selects Carbon High, uploads diff to code input, writes memo & meta', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-test-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const diffPath = path.join(tmp, 'pr.diff');
  const outPath = path.join(tmp, 'review.md');
  fs.writeFileSync(diffPath, 'diff --git a/a.js b/a.js\n+console.log(1);\n');

  const marker = 'pg-run-StartupBros-com-hov-stack-1419-1797310000-77';
  const expectedReview = `[P1] a.js:1 stray debug log\n\nVERDICT: FIX-FIRST — remove debug log (run marker: ${marker})`;
  const cdp = await startMockGeminiCdp({ responseText: expectedReview, doneAfterTicks: 2 });

  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '-e', 'browser',
      '--remote-chrome', `127.0.0.1:${cdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--authuser', '1',
      '--slug', 'gemini-test-slug',
      '--file', diffPath,
      '-p', `Review this PR.\n(run marker: ${marker})`,
      '--write-output', outPath,
      '--timeout', '60s',
    ], {
      PRO_GATE_HOME: pgHome,
      ORACLE_HOME_DIR: oracleHome,
    });

    assert.equal(res.code, 0, `stderr=${res.stderr}`);
    assert.match(res.stdout, /Session: gemini-test-slug/);
    assert.match(res.stdout, /Model selection evidence: requestedKey=gemini-4-carbon; resolvedLabel=Gemini 4 Carbon \(High\); status=selected\./);
    assert.equal(fs.readFileSync(outPath, 'utf8').trim(), expectedReview);

    // Pre-flight visited /u/1/usage before /u/1/app
    assert.equal(cdp.log.openedUrls[0], 'https://gemini.google.com/u/1/usage');
    assert.equal(cdp.log.navigatedUrls[0], 'https://gemini.google.com/u/1/app');

    // Uploaded to nodeId 11 (code/diff input), NOT nodeId 10 (image/video input)
    assert.equal(cdp.log.fileUploads.length, 1);
    assert.equal(cdp.log.fileUploads[0].nodeId, 11);
    assert.deepEqual(cdp.log.fileUploads[0].files, [diffPath]);

    // Session meta recorded promptSubmitted=true and conversationId
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'gemini-test-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.status, 'completed');
    assert.equal(meta.browser.runtime.promptSubmitted, true);
    assert.equal(meta.browser.runtime.conversationId, 'eaf61820f84cb158');
    assert.equal(meta.browser.runtime.tabUrl, 'https://gemini.google.com/u/1/app/eaf61820f84cb158');

    // Conversation URL memo persisted for --harvest recovery
    const memo = fs.readFileSync(path.join(pgHome, 'conversation-urls', marker), 'utf8').trim();
    assert.equal(memo, 'https://gemini.google.com/u/1/app/eaf61820f84cb158');
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: gemini-cdp fails closed when thinking level stays Low (promptSubmitted=false)', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-low-'));
  const oracleHome = path.join(tmp, 'oracle-home');
  const cdp = await startMockGeminiCdp({
    forceAriaAfterSelect: 'Open mode picker, currently Carbon',
  });
  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${cdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--no-check-usage',
      '--slug', 'fail-low-slug',
      '-p', 'Review this PR.',
      '--timeout', '30s',
    ], { ORACLE_HOME_DIR: oracleHome });

    assert.equal(res.code, 1);
    assert.match(res.stderr, /Fail-closed model verification failed/);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.equal(cdp.log.closedIds.length, 1);
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'fail-low-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.browser.runtime.promptSubmitted, false);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: gemini-cdp exits 5 and writes throttle.cooldown when /usage reports 100%', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-usage-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const cdp = await startMockGeminiCdp({
    usageText: 'Usage limits\nULTRA\nCurrent usage\n100% used\nResets at 4:00 AM\nWeekly limit\n12% used',
  });
  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${cdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--authuser', '1',
      '--slug', 'usage-full-slug',
      '-p', 'Review this PR.',
      '--timeout', '30s',
    ], { PRO_GATE_HOME: pgHome, ORACLE_HOME_DIR: oracleHome });

    assert.equal(res.code, 5);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.equal(fs.existsSync(path.join(pgHome, 'throttle.cooldown')), true);
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'usage-full-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.browser.runtime.promptSubmitted, false);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: cdp-salvage --sweep-root closes only Gemini root tabs, whatever PRO_GATE_PROVIDER says', async () => {
  const cdp = await startMockGeminiCdp({
    seedTabs: [
      { id: 'chat-root', url: 'https://chatgpt.com/' },
      { id: 'gem-root-1', url: 'https://gemini.google.com/u/1/app' },
      { id: 'gem-usage-1', url: 'https://gemini.google.com/u/1/usage' },
      { id: 'gem-conv', url: 'https://gemini.google.com/u/1/app/eaf61820f84cb158' },
    ],
  });
  try {
    // #1490: the provider setting is no longer read here; a stale value must not widen the sweep.
    const res = await runProcess('node', [SALVAGE_BIN, '--sweep-root', '-', '10', String(cdp.port)], {
      PRO_GATE_PROVIDER: 'chatgpt',
    });
    assert.equal(res.code, 0, res.stderr);
    assert.deepEqual(cdp.log.closedIds, ['gem-root-1', 'gem-usage-1']);
    assert.equal(cdp.tabs.has('chat-root'), true);
    assert.equal(cdp.tabs.has('gem-conv'), true);
  } finally {
    await cdp.close();
  }
});

test('e2e mock-CDP: cdp-salvage harvests and finalizes a Gemini /u/1/app/<id> conversation', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-salvage-'));
  const pgHome = path.join(tmp, 'pg-home');
  const marker = 'pg-run-StartupBros-com-hov-stack-1419-1797320000-99';
  const strippedReview = '[P1] bin/gemini-cdp.mjs:10 sample finding\n\nVERDICT: FIX-FIRST — fix sample';
  const reviewBody = `${strippedReview} (run marker: ${marker})`;
  const convUrl = 'https://gemini.google.com/u/1/app/9988776655443322';
  const completedDir = path.join(pgHome, 'completed');
  fs.mkdirSync(completedDir, { recursive: true });
  const resultFile = path.join(completedDir, marker);
  fs.writeFileSync(resultFile, `${strippedReview}\n`);

  const cdp = await startMockGeminiCdp({
    seedTabs: [{ id: 'gem-live', url: convUrl }],
    customEval: (tab, expr) => {
      if (expr.includes('pro-gate:throttle-modal')) return null;
      if (expr.includes('readReviewText')) {
        return {
          text: `run marker: ${marker}\n${reviewBody}`,
          promptAt: 0,
          scope: { following: 1, assistantLast: true, finished: true, generating: false, href: convUrl },
        };
      }
      return undefined;
    },
  });

  try {
    const harv = await runProcess('node', [SALVAGE_BIN, marker, '10', String(cdp.port)], {
      PRO_GATE_HOME: pgHome,
      PRO_GATE_PROVIDER: 'gemini',
      PRO_GATE_TEST_MODE: 'ci-fixture',
      PRO_GATE_TEST_POLL_MS: '50',
    });
    assert.equal(harv.code, 0, `stderr=${harv.stderr}`);
    assert.match(harv.stdout, /VERDICT: FIX-FIRST/);

    const org = await runProcess('node', [
      SALVAGE_BIN, '--organize', '--finalize', '--result-file', resultFile,
      '--accepted-url', convUrl, '--archive', marker, '10', String(cdp.port),
    ], {
      PRO_GATE_HOME: pgHome,
      PRO_GATE_PROVIDER: 'gemini',
      PRO_GATE_TEST_MODE: 'ci-fixture',
      PRO_GATE_TEST_POLL_MS: '50',
    });
    assert.equal(org.code, 0, `stderr=${org.stderr}`);
    assert.match(org.stdout, /rename=skipped archive=skipped close=closed/);
    assert.equal(cdp.log.closedIds.includes('gem-live'), true);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('shell integration: pro-gate-lib, doctor, and install.sh wire Gemini provider cleanly', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-shell-'));
  try {
    const libOut = spawnSync('bash', ['-c', `
      set -euo pipefail
      source "$1"
      export PRO_GATE_PROVIDER=gemini
      echo "provider=$(pg_provider)"
      echo "identity=$(pg_oracle_identity)"
      echo "fallback=$(pg_model_label '')"
      echo "warn_low=$(pg_derive_model_warn 'Gemini 4 Carbon (Low)' 'selected')"
      echo "warn_high=$(pg_derive_model_warn 'Gemini 4 Carbon (High)' 'selected')"
      echo "url_gem_ok=$(pg_conversation_url_ok 'https://gemini.google.com/u/1/app/eaf61820f84cb158' && echo yes || echo no)"
      echo "url_gem_root=$(pg_conversation_url_ok 'https://gemini.google.com/u/1/app' && echo yes || echo no)"
      echo "url_chat_ok=$(pg_conversation_url_ok 'https://chatgpt.com/c/abc-123' && echo yes || echo no)"
      echo "app_url_default=$(unset PRO_GATE_GEMINI_AUTHUSER; pg_gemini_app_url)"
      echo "app_url_u1=$(PRO_GATE_GEMINI_AUTHUSER=1 pg_gemini_app_url)"
      pg_os() { echo macos; }
      echo "mac_mode_gemini=$(unset PRO_GATE_BROWSER_MODE; pg_browser_mode)"
      echo "mac_mode_explicit=$(PRO_GATE_BROWSER_MODE=native pg_browser_mode)"
    `, '_', LIB_SH], { encoding: 'utf8' });
    assert.equal(libOut.status, 0, libOut.stderr);
    assert.match(libOut.stdout, /provider=gemini/);
    assert.match(libOut.stdout, new RegExp(`identity=${GEMINI_CDP_VERSION}`));
    assert.match(libOut.stdout, /fallback=the frontier Gemini reasoning model/);
    assert.match(libOut.stdout, /warn_low=resolved model 'Gemini 4 Carbon \(Low\)' matches the weak-model denylist/);
    assert.match(libOut.stdout, /warn_high=$/m);
    assert.match(libOut.stdout, /url_gem_ok=yes/);
    assert.match(libOut.stdout, /url_gem_root=no/);
    assert.match(libOut.stdout, /url_chat_ok=no/);
    assert.match(libOut.stdout, /app_url_default=https:\/\/gemini\.google\.com\/app$/m);
    assert.match(libOut.stdout, /app_url_u1=https:\/\/gemini\.google\.com\/u\/1\/app$/m);
    assert.match(libOut.stdout, /mac_mode_gemini=remote-chrome/);
    assert.match(libOut.stdout, /mac_mode_explicit=native/);

    // install.sh deploys executable gemini-cdp.mjs
    const pgHome = path.join(tmp, 'installed');
    const oracleDir = path.join(tmp, 'oracle');
    const inst = spawnSync('bash', [INSTALL_BIN, '--local-source', '--skip-services'], {
      env: { ...process.env, PRO_GATE_HOME: pgHome, ORACLE_DIR: oracleDir },
      encoding: 'utf8',
    });
    assert.equal(inst.status, 0, inst.stderr);
    const deployedGemini = path.join(pgHome, 'gemini-cdp.mjs');
    assert.equal(fs.existsSync(deployedGemini), true);
    const ver = spawnSync('node', [deployedGemini, '--version'], { encoding: 'utf8' });
    assert.equal(ver.status, 0);
    assert.equal(ver.stdout.trim(), GEMINI_CDP_VERSION);

    // pro-gate-doctor.sh reports Gemini driver healthy without requiring npm @steipete/oracle
    const fakeBin = path.join(tmp, 'fakebin');
    fs.mkdirSync(fakeBin, { recursive: true });
    for (const tool of ['gh', 'git', 'timeout', 'jq', 'flock', 'curl', 'node', 'python3']) {
      const real = spawnSync('which', [tool], { encoding: 'utf8' }).stdout.trim();
      if (real) fs.symlinkSync(real, path.join(fakeBin, tool));
    }
    const doc = spawnSync('bash', [DOCTOR_BIN], {
      env: {
        ...process.env,
        PRO_GATE_HOME: pgHome,
        PRO_GATE_PROVIDER: 'gemini',
        PRO_GATE_GEMINI_MODEL: 'gemini-4-carbon',
        PRO_GATE_GEMINI_THINKING: 'high',
        PRO_GATE_GEMINI_AUTHUSER: '1',
        PRO_GATE_BROWSER_MODE: 'native',
        PATH: `${fakeBin}:/usr/bin:/bin`,
      },
      encoding: 'utf8',
    });
    assert.match(doc.stdout, /provider: gemini \(model: gemini-4-carbon, thinking: high, authuser: 1\)/);
    assert.match(doc.stdout, new RegExp(`gemini-cdp driver installed \\(${GEMINI_CDP_VERSION}\\)`));
    assert.doesNotMatch(doc.stdout, /configured oracle command missing/);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: oracle-review.sh --diff runs full Gemini 4 Carbon High pipeline end-to-end', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-oracle-review-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const diffPath = path.join(tmp, 'sample.diff');
  const outPath = path.join(tmp, 'review.md');
  fs.mkdirSync(pgHome, { recursive: true });
  fs.writeFileSync(
    diffPath,
    'diff --git a/src/app.js b/src/app.js\nindex 1111111..2222222 100644\n--- a/src/app.js\n+++ b/src/app.js\n@@ -1,2 +1,3 @@\n export function add(a, b) {\n+  if (typeof a !== "number") throw new TypeError("a must be a number");\n   return a + b;\n }\n',
  );

  const reviewTemplate = [
    'P0: none',
    'P1: none',
    '',
    'Reviewed `src/app.js`: the runtime `typeof a !== "number"` guard in `add` prevents string concatenation without changing numeric callers.',
    '',
    'VERDICT: SHIP — clean input guard in src/app.js (run marker: {{MARKER}})',
  ].join('\n');

  const cdp = await startMockGeminiCdp({
    responseText: reviewTemplate,
    doneAfterTicks: 2,
    customEval: (tab, expr) => {
      if (expr.includes('pro-gate:throttle-modal')) return null;
      if (expr.includes('readReviewText')) {
        const m = tab.state.promptText.match(/\b(pg-run-[A-Za-z0-9.-]+)\b/);
        const body = m ? tab.state.responseText.replaceAll('{{MARKER}}', m[1]) : tab.state.responseText;
        return {
          text: m ? `run marker: ${m[1]}\n${body}` : body,
          promptAt: 0,
          scope: { following: 1, assistantLast: true, finished: true, generating: false, href: tab.url },
        };
      }
      return undefined;
    },
  });

  try {
    const res = await runProcess('bash', [
      path.join(ROOT, 'bin', 'oracle-review.sh'),
      '--diff', diffPath,
      '--out', outPath,
      '--timeout', '2',
    ], {
      PRO_GATE_HOME: pgHome,
      ORACLE_HOME_DIR: oracleHome,
      PRO_GATE_PROVIDER: 'gemini',
      PRO_GATE_GEMINI_MODEL: 'gemini-4-carbon',
      PRO_GATE_GEMINI_THINKING: 'high',
      PRO_GATE_GEMINI_AUTHUSER: '1',
      PRO_GATE_BROWSER_MODE: 'remote-chrome',
      ORACLE_BROWSER_PORT: String(cdp.port),
      PRO_GATE_MIN_UPTIME: '0',
      PRO_GATE_SELF_HEAL: '0',
      PRO_GATE_TAB_SWEEP: '0',
      PRO_GATE_CHROME_HEADROOM: '0',
      PRO_GATE_CHAT_ARCHIVE: '1',
      PRO_GATE_TEST_MODE: 'ci-fixture',
      PRO_GATE_TEST_POLL_MS: '50',
    });

    assert.equal(res.code, 0, `stdout=${res.stdout}\nstderr=${res.stderr}`);
    const out = fs.readFileSync(outPath, 'utf8');
    assert.match(out, /VERDICT: SHIP/);
    assert.match(out, /src\/app\.js/);
    assert.doesNotMatch(out, /run marker: pg-run-/);
    assert.match(res.stderr, /Gemini 4 Carbon \(High\)/);
    assert.doesNotMatch(res.stderr, /matches the weak-model denylist/);
    // Tab finalized and closed cleanly by cdp-salvage --organize --finalize
    assert.equal(cdp.log.closedIds.length >= 1, true, `expected tab to close, closedIds=${JSON.stringify(cdp.log.closedIds)}`);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: oracle-review.sh treats Gemini exit-5 usage exhaustion as throttled without retry', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-throttle-review-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const diffPath = path.join(tmp, 'sample.diff');
  const outPath = path.join(tmp, 'review.md');
  fs.mkdirSync(pgHome, { recursive: true });
  fs.writeFileSync(
    diffPath,
    'diff --git a/src/app.js b/src/app.js\nindex 1111111..2222222 100644\n--- a/src/app.js\n+++ b/src/app.js\n@@ -1,2 +1,3 @@\n export function add(a, b) {\n+  if (typeof a !== "number") throw new TypeError("a must be a number");\n   return a + b;\n }\n',
  );

  const cdp = await startMockGeminiCdp({
    usageText: 'Usage limits\nULTRA\nCurrent usage\n100% used\nResets at 4:00 AM\nWeekly limit\n12% used',
  });

  try {
    const res = await runProcess('bash', [
      path.join(ROOT, 'bin', 'oracle-review.sh'),
      '--diff', diffPath,
      '--out', outPath,
      '--timeout', '2',
    ], {
      PRO_GATE_HOME: pgHome,
      ORACLE_HOME_DIR: oracleHome,
      PRO_GATE_PROVIDER: 'gemini',
      PRO_GATE_GEMINI_MODEL: 'gemini-4-carbon',
      PRO_GATE_GEMINI_THINKING: 'high',
      PRO_GATE_GEMINI_AUTHUSER: '1',
      PRO_GATE_BROWSER_MODE: 'remote-chrome',
      ORACLE_BROWSER_PORT: String(cdp.port),
      PRO_GATE_MIN_UPTIME: '0',
      PRO_GATE_SELF_HEAL: '0',
      PRO_GATE_TAB_SWEEP: '0',
      PRO_GATE_CHROME_HEADROOM: '0',
    });

    assert.equal(res.code, 8, `expected deferred exit 8, got ${res.code}\nstderr=${res.stderr}`);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.equal(fs.existsSync(path.join(pgHome, 'throttle.cooldown')), true);
    assert.equal(fs.existsSync(outPath), false);
    assert.match(res.stderr, /Gemini usage limit exhausted pre-flight/);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: an install that never set PRO_GATE_PROVIDER reviews through Gemini (signed-out hint, nothing sent)', async () => {
  // pro-gate 0.68.0 (#1490): Gemini is the only provider, so a runtime .env with no provider line
  // must reach the Gemini driver rather than refuse or fall back to anything else.
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-unset-provider-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const diffPath = path.join(tmp, 'sample.diff');
  const outPath = path.join(tmp, 'review.md');
  fs.mkdirSync(pgHome, { recursive: true });
  fs.writeFileSync(diffPath, 'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n');

  const cdp = await startMockGeminiCdp({ signedOut: true });
  try {
    const env = {
      ...process.env,
      HOME: tmp,
      PRO_GATE_HOME: pgHome,
      ORACLE_HOME_DIR: oracleHome,
      PRO_GATE_GEMINI_AUTHUSER: '',
      PRO_GATE_BROWSER_MODE: 'remote-chrome',
      ORACLE_BROWSER_PORT: String(cdp.port),
      PRO_GATE_MIN_UPTIME: '0',
      PRO_GATE_SELF_HEAL: '0',
      PRO_GATE_TAB_SWEEP: '0',
      PRO_GATE_CHROME_HEADROOM: '0',
      PRO_GATE_MAX_RETRIES: '0',
      PRO_GATE_SALVAGE_SECS: '2',
    };
    delete env.PRO_GATE_PROVIDER;
    const res = await new Promise((resolve) => {
      const child = spawn('bash', [
        path.join(ROOT, 'bin', 'oracle-review.sh'), '--diff', diffPath, '--out', outPath, '--timeout', '2',
      ], { env });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d.toString(); });
      child.stderr.on('data', (d) => { stderr += d.toString(); });
      child.on('close', (code) => resolve({ code, stdout, stderr }));
    });

    // #1489: a signed-out browser fails every queued round the same way, so it defers (exit 8) under
    // a cooldown with the round refunded, instead of failing this round and letting the next one try.
    assert.equal(res.code, 8, `a signed-out browser defers the queue\nstderr=${res.stderr}`);
    assert.doesNotMatch(res.stderr, /no longer supported/);
    assert.match(res.stderr, /Sign into gemini\.google\.com/, `expected the driver's sign-in hint\nstderr=${res.stderr}`);
    assert.match(res.stderr, /not signed into Google .*round refunded, cooldown started, queue deferred/, `expected the deferral\nstderr=${res.stderr}`);
    assert.match(fs.readFileSync(path.join(pgHome, 'throttle.cooldown'), 'utf8'), / gemini-signed-out\n$/);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.equal(fs.existsSync(outPath), false);
    // The Gemini driver ran: its session record says Send never happened and carries the sign-in hint.
    const sessions = fs.readdirSync(path.join(oracleHome, 'sessions'));
    assert.equal(sessions.length, 1, `sessions=${sessions.join(',')}`);
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', sessions[0], 'meta.json'), 'utf8'));
    assert.equal(meta.browser?.runtime?.promptSubmitted, false);
    assert.match(meta.error?.message ?? '', /Sign into gemini\.google\.com/);
    assert.equal(meta.error?.details?.code, 'signed-out');
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: gemini-cdp closes unsubmitted tab on SIGTERM and hints authuser=1 on signed-out /app', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-sig-'));
  const oracleHome = path.join(tmp, 'oracle-home');

  // 1. Signed-out /usage with empty authuser hints PRO_GATE_GEMINI_AUTHUSER=1
  const signedOutCdp = await startMockGeminiCdp({ signedOut: true });
  const signedOutHome = path.join(tmp, 'pg-home-signed-out');
  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${signedOutCdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--slug', 'signed-out-slug',
      '-p', 'Review this PR.',
      '--timeout', '30s',
    ], { ORACLE_HOME_DIR: oracleHome, PRO_GATE_HOME: signedOutHome, PRO_GATE_GEMINI_AUTHUSER: '' });
    assert.equal(res.code, 7, `#1489: signed out exits 7\nstderr=${res.stderr}`);
    assert.match(res.stderr, /PRO_GATE_GEMINI_AUTHUSER=1/);
    assert.equal(signedOutCdp.log.closedIds.length, 1);
    assert.match(fs.readFileSync(path.join(signedOutHome, 'throttle.cooldown'), 'utf8'), / gemini-signed-out\n$/);
    const signedOutMeta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'signed-out-slug', 'meta.json'), 'utf8'));
    assert.equal(signedOutMeta.error.details.code, 'signed-out');
    assert.equal(signedOutMeta.browser.runtime.promptSubmitted, false);
  } finally {
    await signedOutCdp.close();
  }

  // 2. SIGTERM before Send closes the unsubmitted tab and records promptSubmitted=false
  const slowCdp = await startMockGeminiCdp({
    customEval: (tab, expr) => {
      // Keep composer unready so SIGTERM lands cleanly before Send
      if (expr.includes('hasSNlM0e') && expr.includes('modeAria')) {
        return { href: tab.url, ready: false, signedOut: false, hasSNlM0e: true, modeAria: null };
      }
      return undefined;
    },
  });
  try {
    const child = spawn('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${slowCdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--no-check-usage',
      '--slug', 'sigterm-unsubmitted-slug',
      '-p', 'Review this PR.',
      '--timeout', '30s',
    ], { env: { ...process.env, ORACLE_HOME_DIR: oracleHome } });
    let stderr = '';
    child.stderr.on('data', (d) => { stderr += d.toString(); });
    const deadline = Date.now() + 5_000;
    while (slowCdp.log.openedUrls.length === 0 && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 50));
    }
    assert.equal(slowCdp.log.openedUrls.length, 1, 'expected tab to open before SIGTERM');
    child.kill('SIGTERM');
    const code = await new Promise((resolve) => child.on('close', resolve));
    assert.equal(code, 143, `expected exit 143 on SIGTERM, got ${code}\nstderr=${stderr}`);
    assert.equal(slowCdp.log.closedIds.length, 1, 'expected unsubmitted tab to close on SIGTERM');
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'sigterm-unsubmitted-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.browser.runtime.promptSubmitted, false);
    assert.equal(meta.error.details.code, 'interrupted');
  } finally {
    await slowCdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: gemini-cdp nudges Page.bringToFront when hidden background tab finishes unpainted', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-raf-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const outPath = path.join(tmp, 'review.md');
  const marker = 'pg-run-StartupBros-com-hov-stack-1455-1797390000-11';
  const expectedReview = `P0: none\n\nVERDICT: SHIP — painted after bringToFront (run marker: ${marker})`;
  const cdp = await startMockGeminiCdp({
    hidden: true,
    doneAfterTicks: 2,
    responseText: expectedReview,
  });

  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${cdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--no-check-usage',
      '--slug', 'hidden-raf-slug',
      '-p', `Review this PR.\n(run marker: ${marker})`,
      '--write-output', outPath,
      '--timeout', '30s',
    ], { PRO_GATE_HOME: pgHome, ORACLE_HOME_DIR: oracleHome });

    assert.equal(res.code, 0, `stderr=${res.stderr}`);
    assert.equal(cdp.log.bringToFrontCount, 1);
    assert.match(res.stderr, /Page\.bringToFront to flush DOM paint/);
    assert.equal(fs.readFileSync(outPath, 'utf8').trim(), expectedReview);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

// #326: Gemini ends a failed turn with an empty reply and its own failure notice under a completed
// footer. The driver stops after two polls showing it instead of waiting out its timeout; the
// wrapper's pre-retry probe then proves the finished turn. Without the completed footer it waits.
async function runFailureNoticeDriver(scenario, timeout) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-notice-'));
  const marker = 'pg-run-StartupBros-com-hov-stack-326-1797390000-12';
  const outPath = path.join(tmp, 'review.md');
  const cdp = await startMockGeminiCdp({ doneAfterTicks: 2, ...scenario });
  const started = Date.now();
  try {
    const res = await runProcess('node', [
      GEMINI_BIN,
      '--remote-chrome', `127.0.0.1:${cdp.port}`,
      '-m', 'gemini-4-carbon',
      '--thinking', 'high',
      '--no-check-usage',
      '--slug', 'failure-notice-slug',
      '-p', `Review this PR.\n(run marker: ${marker})`,
      '--write-output', outPath,
      '--timeout', timeout,
    ], { PRO_GATE_HOME: path.join(tmp, 'pg-home'), ORACLE_HOME_DIR: path.join(tmp, 'oracle-home') });
    return { ...res, secs: (Date.now() - started) / 1000, wroteOutput: fs.existsSync(outPath) };
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

test('e2e mock-CDP: #326 gemini-cdp stops waiting once Gemini shows its failure notice under a completed footer', async () => {
  const res = await runFailureNoticeDriver({ failureNotice: "Can't reach Gemini." }, '60s');
  assert.equal(res.code, 1, `stderr=${res.stderr}`);
  assert.match(res.stderr, /Gemini failure notice shown after generation stopped: Can't reach Gemini\./);
  assert.doesNotMatch(res.stderr, /Timed out after/);
  assert.ok(res.secs < 45, `took ${res.secs}s`);
  assert.equal(res.wroteOutput, false);
});

test('e2e mock-CDP: #326 a failure notice without the completed footer does not end the wait', async () => {
  const res = await runFailureNoticeDriver({ failureNotice: "Can't reach Gemini.", noticeFooter: false }, '10s');
  assert.equal(res.code, 1, `stderr=${res.stderr}`);
  assert.match(res.stderr, /Timed out after 10s waiting for Gemini response\./);
  assert.doesNotMatch(res.stderr, /failure notice shown/);
});

// #1489: a composer that never becomes ready. The page the driver saw goes to the log and the
// session record; a hidden tab is brought to the front before Send; a timeout on its own stays an
// ordinary failure (exit 1), and only a usage page that ALSO never rendered makes it provider-wide.
const COMPOSER_TEST_ENV = { PRO_GATE_TEST_MODE: 'ci-fixture', PRO_GATE_TEST_COMPOSER_MS: '2000' };
const STUCK_PAGE = {
  href: 'https://gemini.google.com/u/1/app', title: 'Gemini', readyState: 'complete',
  visibilityState: 'hidden', editor: false, modeButton: false, textLength: 38,
  text: 'Something went wrong. Try again later.',
};
function stuckComposerEval(tab, expr) {
  if (expr.includes('hasSNlM0e') && expr.includes('modeAria')) {
    return { href: tab.url, ready: false, signedOut: false, hasSNlM0e: true, modeAria: null, hidden: tab.state.hidden };
  }
  if (expr.includes('textLength') && expr.includes('visibilityState')) {
    return { ...STUCK_PAGE, href: tab.url, visibilityState: tab.state.hidden ? 'hidden' : 'visible' };
  }
  return undefined;
}

test('e2e mock-CDP: #1489 composer timeout records what the page showed and nudges a hidden tab first', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-composer-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const cdp = await startMockGeminiCdp({ hidden: true, customEval: stuckComposerEval });
  try {
    const res = await runProcess('node', [
      GEMINI_BIN, '--remote-chrome', `127.0.0.1:${cdp.port}`, '-m', 'gemini-4-carbon', '--thinking', 'high',
      '--no-check-usage', '--slug', 'composer-timeout-slug', '-p', 'Review this PR.', '--timeout', '30s',
    ], { ...COMPOSER_TEST_ENV, PRO_GATE_HOME: pgHome, ORACLE_HOME_DIR: oracleHome });
    assert.equal(res.code, 1, `a composer timeout alone stays an ordinary failure\nstderr=${res.stderr}`);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.ok(cdp.log.bringToFrontCount >= 1, 'a hidden composer tab is brought to the front before Send');
    assert.match(res.stderr, /Composer tab is hidden and not ready; calling Page\.bringToFront/);
    const line = res.stderr.split('\n').find((l) => l.includes('page at readiness timeout: '));
    assert.ok(line, `expected the readiness snapshot line\nstderr=${res.stderr}`);
    const logged = JSON.parse(line.slice(line.indexOf('page at readiness timeout: ') + 'page at readiness timeout: '.length));
    assert.equal(logged.text, STUCK_PAGE.text);
    assert.equal(logged.editor, false);
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'composer-timeout-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.browser.runtime.promptSubmitted, false);
    assert.equal(meta.error.details.code, 'composer-timeout');
    assert.equal(meta.error.details.page.text, STUCK_PAGE.text);
    assert.equal(fs.existsSync(path.join(pgHome, 'throttle.cooldown')), false, 'one stuck page must not pause the queue');
    assert.equal(cdp.log.closedIds.length, 1, 'the unsubmitted tab is closed');
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('e2e mock-CDP: #1489 usage counters and composer both fail to render: exit 6 and the shared cooldown', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-unavailable-'));
  const pgHome = path.join(tmp, 'pg-home');
  const oracleHome = path.join(tmp, 'oracle-home');
  const cdp = await startMockGeminiCdp({ usageText: '', customEval: stuckComposerEval });
  try {
    const res = await runProcess('node', [
      GEMINI_BIN, '--remote-chrome', `127.0.0.1:${cdp.port}`, '-m', 'gemini-4-carbon', '--thinking', 'high',
      '--slug', 'unavailable-slug', '-p', 'Review this PR.', '--timeout', '60s',
    ], { ...COMPOSER_TEST_ENV, PRO_GATE_HOME: pgHome, ORACLE_HOME_DIR: oracleHome });
    assert.equal(res.code, 6, `stderr=${res.stderr}`);
    assert.equal(cdp.log.sentPrompts, 0);
    assert.match(res.stderr, /usage page at pre-flight timeout: \{/);
    assert.match(res.stderr, /Gemini pages are not rendering/);
    assert.match(fs.readFileSync(path.join(pgHome, 'throttle.cooldown'), 'utf8'), / gemini-unavailable\n$/);
    const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'unavailable-slug', 'meta.json'), 'utf8'));
    assert.equal(meta.browser.runtime.promptSubmitted, false);
    assert.equal(meta.error.details.code, 'gemini-unavailable');
    assert.equal(meta.error.details.page.text, STUCK_PAGE.text);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

// #1561: Google redirects a browser it distrusts to its CAPTCHA page, from /usage or later from
// /app. The driver used to wait out both page budgets there and report Gemini as down.
for (const [where, anchor, navigations] of [
  ['the usage page', 'signedOut', 0],
  ['the composer page', 'hasSNlM0e', 1],
]) {
  test(`e2e mock-CDP: #1561 a CAPTCHA redirect on ${where} asks for a person and loads nothing more`, async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-captcha-'));
    const pgHome = path.join(tmp, 'pg-home');
    const oracleHome = path.join(tmp, 'oracle-home');
    const cdp = await startMockGeminiCdp({
      customEval: (tab, expr) => (expr.includes(anchor)
        ? { href: 'https://www.google.com/sorry/index?continue=https://gemini.google.com/usage', text: '', ready: false, signedOut: false }
        : undefined),
    });
    try {
      const started = Date.now();
      const res = await runProcess('node', [
        GEMINI_BIN, '--remote-chrome', `127.0.0.1:${cdp.port}`, '-m', 'gemini-4-carbon', '--thinking', 'high',
        '--slug', 'captcha-slug', '-p', 'Review this PR.', '--timeout', '60s',
      ], { PRO_GATE_HOME: pgHome, ORACLE_HOME_DIR: oracleHome });
      const elapsedMs = Date.now() - started;
      assert.equal(res.code, 7, `stderr=${res.stderr}`);
      assert.match(res.stderr, /ERROR: Google is showing its "unusual traffic" CAPTCHA .*solve it/);
      assert.doesNotMatch(res.stderr, /not rendering|not signed in/);
      assert.ok(elapsedMs < 12_000, `stops at once, before either page budget (15s, 60s) runs out: ${elapsedMs}ms`);
      assert.equal(cdp.log.openedUrls.length, 1);
      assert.equal(cdp.log.navigatedUrls.length, navigations);
      assert.equal(cdp.log.sentPrompts, 0);
      assert.match(fs.readFileSync(path.join(pgHome, 'throttle.cooldown'), 'utf8'), / gemini-unusual-traffic\n$/);
      const meta = JSON.parse(fs.readFileSync(path.join(oracleHome, 'sessions', 'captcha-slug', 'meta.json'), 'utf8'));
      assert.equal(meta.browser.runtime.promptSubmitted, false);
      assert.equal(meta.error.details.code, 'unusual-traffic');
    } finally {
      await cdp.close();
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });
}

test('e2e mock-CDP: #1489 oracle-review.sh defers (exit 8) without retrying when Gemini pages do not render', async () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'pg-gemini-unavailable-review-'));
  // The caller exports no PRO_GATE_HOME (a default install): the engine's own default home must
  // still reach the driver, or the cooldown is never armed and the queue retries at once.
  const pgHome = path.join(tmp, '.pro-review-daemon');
  const oracleHome = path.join(tmp, 'oracle-home');
  const diffPath = path.join(tmp, 'sample.diff');
  const outPath = path.join(tmp, 'review.md');
  fs.mkdirSync(pgHome, { recursive: true });
  fs.writeFileSync(diffPath, 'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n');
  const cdp = await startMockGeminiCdp({ usageText: '', customEval: stuckComposerEval });
  try {
    const env = {
      ...process.env,
      ...COMPOSER_TEST_ENV,
      HOME: tmp,
      ORACLE_HOME_DIR: oracleHome,
      PRO_GATE_PROVIDER: 'gemini',
      PRO_GATE_GEMINI_AUTHUSER: '1',
      PRO_GATE_BROWSER_MODE: 'remote-chrome',
      ORACLE_BROWSER_PORT: String(cdp.port),
      PRO_GATE_MIN_UPTIME: '0',
      PRO_GATE_SELF_HEAL: '0',
      PRO_GATE_TAB_SWEEP: '0',
      PRO_GATE_CHROME_HEADROOM: '0',
      PRO_GATE_MAX_RETRIES: '2',
      PRO_GATE_SALVAGE_SECS: '2',
    };
    delete env.PRO_GATE_HOME;
    delete env.PRO_GATE_COOLDOWN_FILE;
    const res = await new Promise((resolve) => {
      const child = spawn('bash', [
        path.join(ROOT, 'bin', 'oracle-review.sh'), '--diff', diffPath, '--out', outPath, '--timeout', '60',
      ], { env });
      let stdout = '';
      let stderr = '';
      child.stdout.on('data', (d) => { stdout += d.toString(); });
      child.stderr.on('data', (d) => { stderr += d.toString(); });
      child.on('close', (code) => resolve({ code, stdout, stderr }));
    });
    assert.equal(res.code, 8, `expected deferred exit 8\nstderr=${res.stderr}`);
    assert.equal(cdp.log.sentPrompts, 0);
    const usageOpens = cdp.log.openedUrls.filter((u) => u.includes('/usage')).length;
    assert.equal(usageOpens, 1, `one attempt only, no retries (opened=${cdp.log.openedUrls.join(',')})`);
    assert.match(res.stderr, /Gemini pages are not rendering .*round refunded, cooldown started, queue deferred/);
    assert.doesNotMatch(res.stderr, /CDP salvage/);
    assert.match(fs.readFileSync(path.join(pgHome, 'throttle.cooldown'), 'utf8'), / gemini-unavailable\n$/);
    assert.equal(fs.existsSync(outPath), false);
  } finally {
    await cdp.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
