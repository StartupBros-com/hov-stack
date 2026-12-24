#!/usr/bin/env node
// wsl-cdp-drive: the node half of the wsl-cdp CLI. Needs node >= 22 (global
// WebSocket + fetch). No npm dependencies.
//
// Page verbs (a WebSocket to one tab):
//   eval <js> [tabId]         Runtime.evaluate, returnByValue, prints the value as JSON
//   text [tabId]              document.body.innerText of the tab
//   screenshot <file> [tabId] Page.captureScreenshot (png) written to <file>
//   upload <winPath> <selector> [tabId]
//                             DOM.setFileInputFiles on the matched file input,
//                             then dispatches input+change so page JS reacts.
//                             winPath must be a WINDOWS path the browser can
//                             read (the CLI wrapper handles staging/translation).
//   click <selector> <tabId>  a trusted left click (Input.dispatchMouseEvent) at
//                             the middle of the element's box, once it is
//                             scrolled into view and known to be what a click
//                             there hits
//   type <append|replace> <selector> <text> <tabId>
//                             click the field, then Input.insertText: added
//                             after what it holds, or replacing it
//   key <key> <tabId>         one trusted key press (Enter, Tab, Escape, ...,
//                             optionally Shift+/Control+/Alt+/Meta+)
//   login <once|retry> <tabId> sign in with the login saved for the tab's host
//                             (see WSL_CDP_LOGIN_CMD below)
//                             The input verbs need a tab id. With none, eval,
//                             text, screenshot and upload use the caller's own
//                             newest tab (see defaultTab).
//
// Tab verbs (see wsl-cdp-tabs.mjs for the record they keep and the rules):
//   open <url> [--new]        the caller's own tab on <url> reloaded, else a new
//                             tab; prints "<id>\t<url>"
//   read <url> [shotFile]     <url> in a background tab of its own: wait for the
//                             page to settle, print its text, close the tab
//   tabs [--mine] [--long] [--json]
//   hold <tabId>...           never close these automatically
//   release <tabId>... [--after SECONDS]
//                             what these hold is saved: close each once it has
//                             sat unused that long (default 3 h), even if held
//   sweep [--print] [--dry-run]
//                             close the recorded tabs that are safe to close
//
// Tab selection for eval, text, screenshot and upload: explicit tabId, else the
// first "page" target. click, type and key take only an explicit tabId.
import { spawn, spawnSync } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, statSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as tabs from "./wsl-cdp-tabs.mjs";

const PORT = process.env.WSL_CDP_PORT || "9223";
const BASE = `http://127.0.0.1:${PORT}`;
const TIMEOUT_MS = 20000;
// Every HTTP call to the bridge is bounded. The browser is shared by dozens of
// sessions and can stall, and a call with no limit would sit for minutes where
// the one call `open` used to make gave up after ten seconds.
const HTTP_MS = 10000;
// How long `open` may spend getting one of the session's own tabs back before
// it opens a new one instead, all steps together.
const REUSE_MS = 4000;
// How long a page verb waits for a reload or close that is under way on its tab.
const CLAIM_WAIT_MS = 10000;
// A tab the browser has discarded accepts a connection and then answers
// nothing. Measured on Chrome, 2026-12-05: a loaded tab and one still loading
// answered a one-line evaluate in under 50 ms; a discarded one was still
// silent at 2.5 s and 20 s, and asking did not bring it back. The sweep asks
// the pages a missing record may have become for this long, all at once.
const PROBE_MS = msFromEnv("WSL_CDP_PROBE_MS", 2500);
// Before an idle held tab is closed, its text is read twice this far apart and
// must not have changed, so a reply still being written is not cut off.
const SAVE_GAP_MS = msFromEnv("WSL_CDP_SAVE_GAP_MS", 3000);
// How long the save may wait for the page to answer. A tab that stays silent
// this long is only treated as discarded if the sweep followed it to a new id.
const SAVE_READ_MS = msFromEnv("WSL_CDP_SAVE_READ_MS", 10000);
// At most this many tabs are saved and closed per sweep, the rest at the next
// one: each takes a few seconds, and a sweep's claims stop counting for other
// calls a minute after the sweep began.
const SAVES_PER_SWEEP = 8;
// Saved texts are deleted after this long.
const SAVED_KEEP_S = 30 * 86400;
function msFromEnv(name, fallback) {
  const raw = process.env[name];
  return raw !== undefined && /^[0-9]{1,7}$/.test(raw) ? Number(raw) : fallback;
}

// Bookkeeping. None of it may fail a verb, so every use goes through book().
// Nothing is written here at load: only the verbs that make a record prepare
// the state directory, so a caller that never opens a tab through the CLI
// leaves nothing on disk.
const NOW = tabs.nowSeconds();
const CFG = tabs.config();
const GLOBS = tabs.holdGlobs();
const LASTING = tabs.lastingHoldGlobs();
const SIGNIN = tabs.signInGlobs();
const ME = tabs.identity();
const STORE = tabs.openStore(tabs.stateRoot(), PORT);
function book(fn) {
  try {
    return fn();
  } catch {
    return undefined;
  }
}
function prepareStore() {
  try {
    STORE.ensure();
    return true;
  } catch {
    return false;
  }
}

function envMs(name, fallbackMs) {
  const raw = process.env[name];
  if (raw === undefined || raw === "") return fallbackMs;
  if (!/^[0-9]+$/.test(raw)) throw new Error(`${name} must be whole seconds (got '${raw}')`);
  return Number(raw) * 1000;
}

function http(path, init = {}, ms = HTTP_MS) {
  return fetch(`${BASE}${path}`, { ...init, signal: AbortSignal.timeout(ms) });
}
async function getJson(path, ms = HTTP_MS) {
  try {
    return await (await http(path, {}, ms)).json();
  } catch (e) {
    throw new Error(`cannot reach the bridge at ${BASE}${path} (${e.message}) — run: wsl-cdp doctor`);
  }
}
const pageMap = (list) => new Map(list.filter((x) => x.type === "page").map((x) => [x.id, x]));

// A tab the sweep closed leaves a short note behind, so the session that still
// holds its id is told what happened and how to get the page back.
const buriedDir = () => join(STORE.dir, "closed");
function bury(id, info) {
  mkdirSync(buriedDir(), { recursive: true });
  const path = join(buriedDir(), `${id}.json`);
  writeFileSync(path, `${JSON.stringify({ ...info, at: NOW })}\n`);
  // Dated by this call's clock, like every other file here, so the prune and
  // a test's chosen moment agree.
  utimesSync(path, NOW, NOW);
}
function buried(id) {
  if (!/^[A-Za-z0-9-]{1,64}$/.test(String(id))) return null;
  try {
    return JSON.parse(readFileSync(join(buriedDir(), `${id}.json`), "utf8"));
  } catch {
    return null;
  }
}
function pruneOld(dir, keepSeconds) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (NOW - Math.floor(statSync(p).mtimeMs / 1000) > keepSeconds) unlinkSync(p);
  }
}

// What a call holding an id that is gone is told. The sweep leaves one of two
// notes: it closed the tab (and maybe saved its text first), or the browser
// discarded the tab and it lives on under another id.
function goneMessage(tabId, note) {
  const ago = tabs.fmtAge(NOW - note.at);
  if (note.to) {
    return (
      `no tab ${tabId}: the browser discarded it to save memory ${ago} ago or less, and it is now tab ${note.to}. ` +
      `A discarded tab holds nothing until a person shows it again, and a page verb in it waits and fails. ` +
      `Its address: ${note.url}`
    );
  }
  const saved = note.saved ? ` Its text was saved first: ${note.saved}${note.html ? ` (the page's HTML: ${note.html})` : ""}.` : "";
  return `no tab ${tabId}: wsl-cdp closed it ${ago} ago (${note.reason}).${saved} Open the page again: wsl-cdp open ${note.url}`;
}

async function target(tabId) {
  const list = await getJson("/json/list");
  const t = tabId
    ? list.find((x) => x.id === tabId)
    : list.find((x) => x.type === "page");
  if (!t) {
    if (!tabId) throw new Error("no page targets (wsl-cdp open URL first)");
    const note = book(() => buried(tabId));
    if (note) throw new Error(goneMessage(tabId, note));
    throw new Error(`no tab ${tabId}`);
  }
  return t;
}

function connect(wsUrl, openMs = TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    const pending = new Map();
    const listeners = new Map();
    let nextId = 1;
    let opened = false;
    let closedErr = null;
    const opening = setTimeout(() => {
      reject(new Error(`websocket did not open within ${openMs}ms: ${wsUrl}`));
      ws.close();
    }, openMs);
    const on = (method, fn) => {
      if (!listeners.has(method)) listeners.set(method, new Set());
      listeners.get(method).add(fn);
      return () => listeners.get(method)?.delete(fn);
    };
    ws.onopen = () => {
      opened = true;
      clearTimeout(opening);
      resolve({
        send(method, params = {}, timeoutMs = TIMEOUT_MS) {
          // A socket that has already closed drops what is sent into it without
          // an error, so the call would sit until its timer: fail it now.
          if (closedErr) return Promise.reject(closedErr);
          const id = nextId++;
          return new Promise((res, rej) => {
            const timer = setTimeout(() => {
              if (pending.delete(id)) rej(new Error(`${method} timed out after ${timeoutMs}ms`));
            }, timeoutMs);
            pending.set(id, { res, rej, timer });
            ws.send(JSON.stringify({ id, method, params }));
          });
        },
        on,
        // Resolves with the event's params, or null when it has not arrived in time.
        once(method, timeoutMs) {
          return new Promise((res) => {
            const off = on(method, (params) => {
              clearTimeout(timer);
              off();
              res(params);
            });
            const timer = setTimeout(() => {
              off();
              res(null);
            }, timeoutMs);
          });
        },
        close: () => ws.close(),
      });
    };
    ws.onerror = () => {
      if (opened) return;
      clearTimeout(opening);
      reject(new Error(`websocket connect failed: ${wsUrl}`));
    };
    ws.onclose = () => {
      // The tab was closed or the browser exited mid-request. Fail every
      // in-flight call now instead of hanging until each per-call timer fires
      // (or forever, for a call whose timer already fired but left the socket
      // open). Pre-open closes are already surfaced by onerror.
      const err = new Error("CDP websocket closed before response (tab closed or browser exited?)");
      closedErr = err;
      for (const { rej, timer } of pending.values()) {
        clearTimeout(timer);
        rej(err);
      }
      pending.clear();
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && pending.has(msg.id)) {
        const { res, rej, timer } = pending.get(msg.id);
        clearTimeout(timer);
        pending.delete(msg.id);
        msg.error ? rej(new Error(msg.error.message)) : res(msg.result);
      } else if (msg.method && listeners.has(msg.method)) {
        for (const fn of [...listeners.get(msg.method)]) fn(msg.params);
      }
    };
  });
}

async function evaluate(cdp, expression) {
  const r = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || "evaluation threw");
  return r.result.value;
}

// Note on the tab's record what is about to be done to it. Only a tab that
// already has a record gets one: `open` makes them, and a tab without one
// stays untouchable. This runs BEFORE the verb touches the page, so a tab that
// is being driven can never look, to a sweep or to another `open`, like one
// that was only read. If the note cannot be written the record is deleted,
// which leaves the tab untouchable rather than wrongly described.
function touch(page, kind) {
  try {
    const rec = STORE.get(page.id);
    if (!rec) return;
    try {
      if (kind === "drive") {
        // A drive in a released tab is a follow-up whose answer nothing has
        // saved yet, so the release no longer holds. The token it writes first
        // also stops a release being made at this moment (see release below).
        STORE.cancelRelease(page.id);
        STORE.mark(page.id, "driven", NOW);
      }
      if (kind === "read") {
        STORE.mark(page.id, "read", NOW);
        STORE.setLanded(page.id, page.url);
      }
      // Only a conversation page leaves a lasting hold. A start page is held
      // while it shows that address (tabs.isHeld) and no longer: written down
      // here, the hold would outlast a redirect to a sign-in page.
      if (tabs.matchesHold(page.url, LASTING)) STORE.mark(page.id, "held", NOW);
      STORE.used(page.id, NOW);
      if (ME && rec.owner === ME.owner) STORE.beat(ME, NOW);
    } catch {
      STORE.drop(page.id);
    }
  } catch {
    // No record could be read: nothing to keep up to date.
  }
}

// A page whose window is occluded (the Windows display is off, the session is
// locked) or whose tab sits behind another draws no frames: a screenshot stalls
// and a page that renders on requestAnimationFrame never fills in. Focus
// emulation makes this DevTools session hold the page visible (measured: a
// background tab reads hidden and draws nothing without it, visible and
// drawing with it). `read` asks for it, because it works in a tab it put in
// the background itself, and so do click, type and key: in a tab that is not
// showing, a trusted click took 4.7 s to land without it and 62 ms with it,
// and the page had no focus to type into (measured on Brave, 2026-12-14).
// eval, text, screenshot and upload leave the page's own view of its
// visibility alone.
async function keepDrawing(cdp) {
  try {
    await cdp.send("Emulation.setFocusEmulationEnabled", { enabled: true });
  } catch {
    // A browser without the command: the verb reports whatever the page then does.
  }
}

// An `open` may be reloading this tab, or a sweep closing it, at this very
// moment: both claim the tab first and then look at its record again. The verb
// has already written its own note by the time it gets here, so either the
// other call saw that note and left the tab alone, or its claim is visible now
// and the verb waits for it to finish. True when it waited.
async function waitOutClaim(id) {
  if (!book(() => STORE.claimed(id, NOW))) return false;
  const until = Date.now() + CLAIM_WAIT_MS;
  while (Date.now() < until && book(() => STORE.claimed(id, NOW))) {
    await new Promise((r) => setTimeout(r, 50));
  }
  return true;
}

// A drive on a held start page is often the one that sends the first message,
// and touch ran before it, while the address was still the start page's. Look
// at the address once the verb is done, so a conversation it reached keeps its
// lasting hold. The tab's last use is left as touch set it.
async function noteConversation(cdp, t) {
  if (!tabs.matchesHold(t.url, GLOBS) || tabs.matchesHold(t.url, LASTING)) return;
  const rec = book(() => STORE.get(t.id));
  if (!rec || rec.held) return;
  let href = "";
  try {
    href = await evaluate(cdp, "location.href");
  } catch {
    return;
  }
  if (tabs.matchesHold(href, LASTING)) book(() => STORE.mark(t.id, "held", NOW));
}

// Whatever reads the browser's list writes the lasting hold for a recorded
// conversation it sees (tabs.unmarkedLasting).
function noteConversations(recs, pages) {
  for (const id of tabs.unmarkedLasting(recs, pages, LASTING)) book(() => STORE.mark(id, "held", NOW));
}

async function withCdp(tabId, kind, action, { draw = false } = {}) {
  let t = await target(tabId);
  if (kind) {
    touch(t, kind);
    // After a wait the tab may have been closed, or reloaded on a new socket.
    if (await waitOutClaim(t.id)) t = await target(t.id);
  }
  const cdp = await connect(t.webSocketDebuggerUrl);
  try {
    if (draw) await keepDrawing(cdp);
    const out = await action(cdp, t);
    if (kind === "drive") await noteConversation(cdp, t);
    return out;
  } finally {
    cdp.close();
  }
}

// innerText comes from an uncontrolled page: strip C0 control chars and DEL
// (but keep \t \n \r) so a hostile page can't inject terminal escapes or
// NULs into an agent's stdout / a downstream parser.
function cleanText(raw) {
  return String(raw ?? "").replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, "");
}

async function capture(cdp, file) {
  const { data } = await cdp.send("Page.captureScreenshot", { format: "png" });
  const buf = Buffer.from(data, "base64");
  writeFileSync(file, buf);
  return buf.length;
}

// Real input: click, type and key send CDP's Input domain, so the page gets
// trusted events (isTrusted true), as from a person, where an eval'd .click()
// or value set is synthetic and ignored by pages that check. They act only in
// the tab named. The page verbs' no-id default (defaultTab) is a guess: before
// 0.9.0 it was the first page in /json/list, the tab anyone last opened or
// brought to the front (measured 2026-12-14: one session's no-id call moved to
// another session's tab the moment that tab opened), and even a session's own
// newest tab may be the wrong one. Real input into the wrong tab cannot be
// taken back. Nothing is sent until the target is known to
// be there, to have a box on screen, and to be what a click at that point hits.
// Each call to the page gets this long: a page with a JavaScript dialog open
// takes no input at all.
const INPUT_MS = 10000;

class UsageError extends Error {}

function requireTab(tabId, usage) {
  if (!tabId) throw new UsageError(`${usage} (the tab id is required: input goes only to a tab named by id; list yours with wsl-cdp tabs --mine)`);
  return tabId;
}

// The tab eval, text, screenshot and upload act in when the caller names none.
// A caller with a session identity gets its own newest tab (tabs.pickDefault),
// and a usage error when it has none open, so it never lands in another
// session's tab or a person's. A caller without one (a person at a terminal, a
// timer, another agent's shell) owns no tab, so there is nothing safe to pick:
// the tab the browser lists first is whichever was last opened or brought to
// the front. It gets a usage error before the driver asks the browser for
// anything (the CLI's bridge check asks only for its version), as
// click, type and key do and as chrome-devtools-mcp does for a page tool with
// no pageId (hov-stack#1432).
async function defaultTab(tabId, verb) {
  if (tabId) return tabId;
  if (!ME) {
    throw new UsageError(`${verb}: no tab id given, and this caller has no session identity to find a tab of its own by; name the tab id wsl-cdp open printed (list tabs: wsl-cdp tabs), or set WSL_CDP_OWNER to a name only this caller uses`);
  }
  const pages = (await getJson("/json/list")).filter((x) => x.type === "page");
  const pick = tabs.pickDefault({ recs: book(() => STORE.load()) || new Map(), pages, owner: ME.owner });
  if (!pick) {
    throw new UsageError(`${verb}: no tab id given, and this session has no tab of its own open; open one with wsl-cdp open URL, or name a tab id (list them: wsl-cdp tabs)`);
  }
  if (pick.count > 1) {
    console.error(`wsl-cdp: no tab id given, so ${verb} uses your newest tab (${pick.page.id}) of the ${pick.count} you have open; name a tab id to choose (wsl-cdp tabs --mine)`);
  }
  return pick.page.id;
}

// Keys `key` can press: [key, code, Windows virtual key code, text]. A key
// with text (Enter, Space) is sent as keyDown with that text, so the page
// also gets keypress and the default action (Enter submits a form); one
// without is a rawKeyDown, as Chromium sends for a non-character key.
const KEYS = {
  enter: ["Enter", "Enter", 13, "\r"],
  tab: ["Tab", "Tab", 9],
  escape: ["Escape", "Escape", 27],
  backspace: ["Backspace", "Backspace", 8],
  delete: ["Delete", "Delete", 46],
  space: [" ", "Space", 32, " "],
  arrowup: ["ArrowUp", "ArrowUp", 38],
  arrowdown: ["ArrowDown", "ArrowDown", 40],
  arrowleft: ["ArrowLeft", "ArrowLeft", 37],
  arrowright: ["ArrowRight", "ArrowRight", 39],
  home: ["Home", "Home", 36],
  end: ["End", "End", 35],
  pageup: ["PageUp", "PageUp", 33],
  pagedown: ["PageDown", "PageDown", 34],
};
const KEY_NAMES = "Enter, Tab, Escape, Backspace, Delete, Space, ArrowUp, ArrowDown, ArrowLeft, ArrowRight, Home, End, PageUp, PageDown";
// CDP's modifier bits.
const MODIFIERS = { alt: 1, control: 2, ctrl: 2, meta: 4, shift: 8 };

function parseKey(spec) {
  const parts = String(spec || "").split("+");
  const name = parts.pop().toLowerCase();
  let modifiers = 0;
  for (const m of parts) {
    const bit = MODIFIERS[m.toLowerCase()];
    if (!bit) throw new UsageError(`unknown modifier '${m}' in '${spec}': use Shift+, Control+, Alt+ or Meta+`);
    modifiers |= bit;
  }
  const k = KEYS[name];
  if (!k) throw new UsageError(`unknown key '${spec}': supported keys are ${KEY_NAMES}, each optionally after Shift+, Control+, Alt+ or Meta+ (type text with wsl-cdp type)`);
  // With Control, Alt or Meta held a key types nothing, as on a keyboard: a
  // page's Control+Enter handler sees the key, and no line break goes in.
  const text = k[3] && !(modifiers & 7) ? k[3] : undefined;
  return { key: k[0], code: k[1], keyCode: k[2], text, modifiers, label: parts.concat(k[0] === " " ? "Space" : k[0]).join("+") };
}

async function pressKey(cdp, k) {
  const base = { key: k.key, code: k.code, windowsVirtualKeyCode: k.keyCode, nativeVirtualKeyCode: k.keyCode, modifiers: k.modifiers };
  const down = k.text ? { type: "keyDown", ...base, text: k.text, unmodifiedText: k.text } : { type: "rawKeyDown", ...base };
  // Once the key has gone down it always comes back up, even when the page is
  // slow to answer the press, so no key is left held in the tab.
  let downErr = null;
  try {
    await cdp.send("Input.dispatchKeyEvent", down, INPUT_MS);
  } catch (e) {
    downErr = e;
  }
  const up = cdp.send("Input.dispatchKeyEvent", { type: "keyUp", ...base }, INPUT_MS);
  if (downErr) {
    await up.catch(() => {});
    throw inputError(downErr);
  }
  await up;
}

function inputError(e) {
  return /timed out/.test(e.message) && !/dialog blocks/.test(e.message)
    ? new Error(`${e.message}: the page did not answer (a JavaScript alert, confirm or prompt dialog blocks the page until someone answers it)`)
    : e;
}
// The whole of click, type and key: a lookup that times out gets the same hint.
const hinted = (fn) => (cdp, t) => fn(cdp, t).catch((e) => {
  throw inputError(e);
});

// Shared by the page functions below. whyNot(e) is "" when e takes typed text,
// and otherwise says why not. owns(a) is true when a is the target, inside it,
// or the control of a target label.
const EDITABLE_JS = `const TEXT_INPUT = /^(text|search|email|url|tel|password|number)$/;
  const whyNot = (e) => {
    if (!e || !e.tagName) return "not a text field";
    if (e instanceof HTMLInputElement) {
      if (!TEXT_INPUT.test(e.type)) return "a " + e.type + " input, not a text field";
      return e.disabled ? "disabled" : e.readOnly ? "read-only" : "";
    }
    if (e instanceof HTMLTextAreaElement) return e.disabled ? "disabled" : e.readOnly ? "read-only" : "";
    return e.isContentEditable ? "" : "not a text field";
  };
  const owns = (t, a) => !!a && (a === t || t.contains(a) || (t.tagName === "LABEL" && t.control === a));`;

// Runs in the page, on the target element: what it is, for the report, and
// whether a click at (x, y) reaches it. A click on a label reaches its control.
// What a field holds is never read into the description: it may be a password,
// or an unsent draft in an editable area. So an element's own text is left out
// when it is a field or holds one, and always for type and key ("quiet").
// "field" is "" when the target can take typed text (it is a text field, holds
// one, or is the label of one), and otherwise says why not.
const LOOK_FN = `function (x, y, quiet) {
  ${EDITABLE_JS}
  const name = (el) => {
    if (!el || !el.tagName) return "nothing";
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    for (const a of ["name", "type", "role"]) { const v = el.getAttribute(a); if (v) s += "[" + a + "=" + v + "]"; }
    const button = el.tagName === "INPUT" && /^(submit|button|reset)$/i.test(el.type);
    const field = el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable ||
      !!(el.querySelector && el.querySelector("input, textarea, select, [contenteditable]"));
    const label = el.getAttribute("aria-label") || (el.labels && el.labels[0] && el.labels[0].innerText) ||
      el.getAttribute("placeholder") || (button ? el.value : "") || (quiet || field ? "" : el.innerText) || "";
    const l = String(label).replace(/\\s+/g, " ").trim().slice(0, 60);
    return l ? s + ' "' + l + '"' : s;
  };
  const hit = document.elementFromPoint(x, y);
  const label = hit && hit.closest ? hit.closest("label") : null;
  const reaches = !!hit && (hit === this || this.contains(hit) || (!!label && label.control === this));
  let field = whyNot(this);
  if (field === "not a text field") {
    const inner = this.tagName === "LABEL" && this.control ? [this.control] : Array.from(this.querySelectorAll("input, textarea, [contenteditable]"));
    field = inner.some((e) => whyNot(e) === "") ? "" : this.tagName === "LABEL" && this.control ? whyNot(this.control) : "not a text field, and it holds none";
  }
  return { desc: name(this), covered: reaches ? null : name(hit), field };
}`;

// Runs in the page after the focusing click, for `type`: is focus on the
// target (or inside it, for a wrapper around the field), and where the text
// goes. "replace" selects what the field holds, so the new text replaces it;
// otherwise the caret moves to the end, so the text is added after it and
// never into the middle where the click happened to land.
const CARET_FN = `function (mode) {
  ${EDITABLE_JS}
  const a = document.activeElement;
  const at = a && a.tagName ? a.tagName.toLowerCase() + (a.id ? "#" + a.id : "") : "nothing";
  if (!owns(this, a)) return { focused: false, active: at };
  const why = whyNot(a);
  if (why) return { focused: true, editable: false, active: at + ", " + why };
  if (a instanceof HTMLInputElement || a instanceof HTMLTextAreaElement) {
    const had = [...a.value].length;
    if (mode === "replace") {
      try { a.select(); return { focused: true, editable: true, had }; }
      catch (e) { return { focused: true, editable: true, had, needSelectAll: true }; }
    }
    try { a.setSelectionRange(had, had); return { focused: true, editable: true, had }; }
    catch (e) { return { focused: true, editable: true, had, needEnd: true }; }
  }
  const had = [...(a.innerText || "")].length;
  const r = document.createRange();
  r.selectNodeContents(a);
  if (mode !== "replace") r.collapse(false);
  const s = getSelection();
  s.removeAllRanges();
  s.addRange(r);
  return { focused: true, editable: true, had };
}`;

// Runs in the page before the text goes in: what the field holds, kept in the
// page. The driver gets back only a handle to this object, never its contents,
// and hands the handle to LANDED_FN.
const SNAP_FN = `function () {
  ${EDITABLE_JS}
  const a = owns(this, document.activeElement) ? document.activeElement : this;
  return { v: "value" in a && typeof a.value === "string" ? a.value : a.innerText || "" };
}`;

// Runs in the page after the text went in: did it land? Compares inside the
// page, so only a length and yes or no answers leave it, never what the field
// holds. "same" is whether the field still holds exactly what SNAP_FN saw, so
// text a page reformats to the same length is not taken for text it dropped.
// An editable area turns spaces it shows into no-break spaces and may end in a
// line break, so both are evened out first.
const LANDED_FN = `function (text, mode, before) {
  ${EDITABLE_JS}
  const a = owns(this, document.activeElement) ? document.activeElement : this;
  const raw = "value" in a && typeof a.value === "string" ? a.value : a.innerText || "";
  const norm = (s) => String(s).replace(/\\u00a0/g, " ").replace(/\\r\\n?/g, "\\n").replace(/\\n+$/, "");
  const v = norm(raw);
  const t = norm(text);
  const same = !!before && typeof before.v === "string" && raw === before.v;
  return { len: [...raw].length, exact: mode === "replace" ? v === t : v.endsWith(t), same };
}`;

// An object made in the page and left there: the driver holds only its handle.
async function keepIn(cdp, objectId, fn) {
  const r = await cdp.send("Runtime.callFunctionOn", { objectId, functionDeclaration: fn, returnByValue: false });
  if (r.exceptionDetails || !r.result?.objectId) return null;
  return r.result.objectId;
}

async function callOn(cdp, objectId, fn, args = []) {
  const r = await cdp.send("Runtime.callFunctionOn", {
    objectId,
    functionDeclaration: fn,
    // A { handle } argument passes an object kept in the page by its id.
    arguments: args.map((a) => (a && typeof a === "object" && "handle" in a ? (a.handle ? { objectId: a.handle } : { value: null }) : { value: a })),
    returnByValue: true,
  });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || "the page threw");
  return r.result?.value;
}

function quadArea(q) {
  let a = 0;
  for (let i = 0; i < 8; i += 2) a += q[i] * q[(i + 3) % 8] - q[(i + 2) % 8] * q[i + 1];
  return Math.abs(a) / 2;
}

// Find the element, scroll it into view and work out where a click lands:
// the middle of its first box, clipped to the part of the page on screen. The
// lookup is the DOM domain's, not the page's own querySelector, so page script
// cannot move it. Throws, having sent no input, when there is nothing to click.
async function locate(cdp, selector, { quiet = false } = {}) {
  await cdp.send("DOM.enable");
  const { root } = await cdp.send("DOM.getDocument", { depth: 0 });
  let nodeId;
  try {
    ({ nodeId } = await cdp.send("DOM.querySelector", { nodeId: root.nodeId, selector }));
  } catch (e) {
    throw new UsageError(`not a CSS selector the page accepts: ${selector} (${e.message}); nothing was sent`);
  }
  if (!nodeId) throw new Error(`no element matches selector: ${selector}; nothing was sent`);
  return aim(cdp, { nodeId }, selector, { quiet });
}

// The second half of locate, for an element already in hand: ref is its
// { nodeId } or { objectId }, and selector is what messages call it.
async function aim(cdp, ref, selector, { quiet = false } = {}) {
  try {
    await cdp.send("DOM.scrollIntoViewIfNeeded", ref);
  } catch {
    // No layout object (display:none): the box check below reports it.
  }
  let quads = [];
  try {
    ({ quads } = await cdp.send("DOM.getContentQuads", ref));
  } catch {
    quads = [];
  }
  const q = (quads || []).find((x) => quadArea(x) >= 1);
  if (!q) throw new Error(`${selector} has no visible box (hidden, zero size, or not rendered); nothing was sent`);
  const xs = [q[0], q[2], q[4], q[6]];
  const ys = [q[1], q[3], q[5], q[7]];
  let [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  try {
    const m = await cdp.send("Page.getLayoutMetrics");
    const vp = m.cssLayoutViewport || m.layoutViewport;
    if (vp && vp.clientWidth > 0 && vp.clientHeight > 0) {
      [x0, x1] = [Math.max(x0, 0), Math.min(x1, vp.clientWidth)];
      [y0, y1] = [Math.max(y0, 0), Math.min(y1, vp.clientHeight)];
      if (x1 <= x0 || y1 <= y0) throw new Error(`${selector} is outside the visible part of the page even after scrolling; nothing was sent`);
    }
  } catch (e) {
    if (/nothing was sent/.test(e.message)) throw e;
    // No layout metrics: the hit test below still decides.
  }
  const x = Math.round((x0 + x1) / 2);
  const y = Math.round((y0 + y1) / 2);
  const objectId = ref.objectId || (await cdp.send("DOM.resolveNode", ref)).object.objectId;
  const look = (await callOn(cdp, objectId, LOOK_FN, [x, y, quiet])) || {};
  const desc = cleanText(look.desc || selector).slice(0, 120);
  if (look.covered) {
    throw new Error(`${selector} (${desc}) is covered at (${x},${y}) by ${cleanText(look.covered).slice(0, 120)}, which a click there would hit instead; nothing was sent`);
  }
  return { objectId, x, y, desc, field: typeof look.field === "string" ? look.field : "" };
}

// A left click at (x, y): move, press, release. Once the press has gone out
// the release always follows, so no button is left held down in the tab.
async function clickAt(cdp, x, y) {
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }, INPUT_MS).catch((e) => {
    throw inputError(e);
  });
  let pressErr = null;
  try {
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1 }, INPUT_MS);
  } catch (e) {
    pressErr = e;
  }
  const release = cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 1 }, INPUT_MS);
  if (pressErr) {
    await release.catch(() => {});
    throw inputError(pressErr);
  }
  await release.catch((e) => {
    throw inputError(e);
  });
}

// Click into the field el (from locate or aim) and put text in it: after what
// it holds, or instead of it with mode "replace". Returns what the field held
// before and whether the text landed, as counts and yes or no answers only.
async function typeInto(cdp, el, text, mode, name) {
  // Refused before the click: a click on a checkbox, a button or a link
  // would act on the page, and no text could go into it anyway.
  if (el.field) throw new Error(`${name} (${el.desc}) is ${cleanText(el.field)}; nothing was sent`);
  await clickAt(cdp, el.x, el.y);
  const caret = (await callOn(cdp, el.objectId, CARET_FN, [mode])) || {};
  if (!caret.focused) {
    throw new Error(`clicking ${name} (${el.desc}) did not put focus on it (focus is on ${cleanText(caret.active)}); nothing was typed`);
  }
  if (!caret.editable) {
    throw new Error(`${name} (${el.desc}) is not a text field (focus is on ${cleanText(caret.active)}); nothing was typed`);
  }
  const before = await keepIn(cdp, el.objectId, SNAP_FN).catch(() => null);
  // A field that keeps no caret position (type=email, number): End puts the
  // caret last, and Control+A selects what it holds.
  if (caret.needEnd) await pressKey(cdp, parseKey("End"));
  if (caret.needSelectAll) await pressKey(cdp, { key: "a", code: "KeyA", keyCode: 65, modifiers: MODIFIERS.control });
  if (text === "") {
    if (caret.had > 0) await pressKey(cdp, parseKey("Backspace"));
  } else {
    await cdp.send("Input.insertText", { text }, INPUT_MS).catch((e) => {
      throw inputError(e);
    });
  }
  const landed = await callOn(cdp, el.objectId, LANDED_FN, [text, mode, { handle: before }]).catch(() => null);
  if (before) await cdp.send("Runtime.releaseObject", { objectId: before }).catch(() => {});
  return { had: caret.had || 0, landed: landed && typeof landed.len === "number" ? landed : null };
}

function tabWhere(t) {
  let host = "";
  try {
    host = new URL(t.url).host;
  } catch {
    host = "";
  }
  return host ? `tab ${t.id} (${host})` : `tab ${t.id}`;
}

// "Loaded" for a reader means more than the load event: a single-page app fires
// it on an empty shell and fills the page in afterwards. Wait until no request
// has been in flight for QUIET_MS and the text length has held still across two
// samples, or until the settle budget runs out, whichever comes first.
// Long-lived connections (WebSocket, EventSource) never finish, so they do not
// count as in flight.
const QUIET_MS = 500;
const SAMPLE_MS = 250;
function trackRequests(cdp) {
  const open = new Set();
  let quietSince = Date.now();
  const done = ({ requestId }) => {
    if (open.delete(requestId) && open.size === 0) quietSince = Date.now();
  };
  cdp.on("Network.requestWillBeSent", ({ requestId, type }) => {
    if (type === "WebSocket" || type === "EventSource") return;
    open.add(requestId);
  });
  cdp.on("Network.loadingFinished", done);
  cdp.on("Network.loadingFailed", done);
  return { quietFor: () => (open.size === 0 ? Date.now() - quietSince : 0) };
}

async function settle(cdp, requests, budgetMs) {
  const deadline = Date.now() + budgetMs;
  let last = -1;
  for (;;) {
    const len = await evaluate(cdp, "document.body ? document.body.innerText.length : 0");
    if (len === last && requests.quietFor() >= QUIET_MS) return true;
    last = len;
    if (Date.now() + SAMPLE_MS > deadline) return false;
    await new Promise((r) => setTimeout(r, SAMPLE_MS));
  }
}

async function loadAndSettle(cdp, start, { loadMs, settleMs }) {
  await cdp.send("Page.enable");
  try {
    await cdp.send("Network.enable");
  } catch {
    // Without request events the text-length check alone decides.
  }
  const requests = trackRequests(cdp);
  const loaded = cdp.once("Page.loadEventFired", loadMs);
  await start();
  const fired = await loaded;
  const settled = await settle(cdp, requests, settleMs);
  return { fired: fired !== null, settled };
}

// ---- login: sign in with a login the person saved for agents ----------------
//
// Off unless WSL_CDP_LOGIN_CMD names a program on this machine. It is run as
// `PROGRAM get HOST` and prints {"username","password","totp"} as JSON (totp,
// the current code, is optional), or exits 3 when nothing is saved for HOST.
// Which hosts a login may be used on is its decision; HOST is what the browser
// says the tab's top page is, with the port when it is not 443, never what the
// page says. What it prints goes into the page's own fields and nowhere else:
// not to stdout or stderr, not into an error, not into the log.
//
// It is meant to give up easily. A form is filled only when it says it is a
// sign-in form. Each step (name, password, code) is sent once. A line goes into
// the log before a password is sent, and while the last line for a host is not
// a sign-in that was seen to work, the password does not go there again without
// --retry: many sessions share these accounts, and repeated tries lock them.
const LOGIN_FORM_MS = 8000;
const LOGIN_STEP_MS = 15000;
const LOGIN_STEADY_MS = 1200;
// A form that is gone may be a spinner, with "wrong password" still to come.
const LOGIN_GONE_MS = 4000;
const LOGIN_CMD_MS = 30000;
// How long a password sent with no clear outcome keeps the next call away.
const LOGIN_UNSURE_MS = 12 * 3600 * 1000;

// Runs in the page. stage is what login has sent so far: 0 nothing, 1 the user
// name, 2 the password. With no want: which step is showing. With one: the
// element for it. Fields count while disabled, as many pages disable them while
// a sign-in is under way; hidden ones do not, as many pages keep decoys.
const SIGNIN_FN = `(stage, want) => {
  const IN = /\\b(sign|log)[\\s_-]*(in|on)\\b|\\b(signin|login|logon)\\b/i;
  const OUT = /\\b(sign|log)[\\s_-]*(out|off)\\b|\\b(signout|logout|logoff)\\b/i;
  const IN_PATH = /^(sign[-_]?in|log[-_]?in|log[-_]?on|sso)(\\.\\w+)?$/i;
  const OTHER = /\\bsign[\\s_-]*up\\b|\\b(signup|create|register|registration|join|subscribe|newsletter|search|filter|delete|remove|pay|buy|order|checkout|save|update|change|reset|recover|invite|transfer|settings)\\b/i;
  const ELSEWHERE = /google|github|gitlab|apple|microsoft|facebook|linkedin|orcid|passkey|\\bsso\\b|single sign|saml|\\b(show|hide|forgot|cancel|back|options|another|other ways|help|trouble)\\b/i;
  const GO = /\\b(continue|next|submit|verify|confirm|go)\\b/i;
  const NEW = /\\b(new|choose|create|set|repeat|confirm|re-?enter)[\\s_-]*((a|an|your|the|new|strong)[\\s_-]+)*pass/i;
  const SETUP = /\\b(enable|activate|turn on|set[\\s-]*up|enrol+|delete|remove|pay|payment|transfer)\\b/i;
  // On the page after a password: it was wrong, or a person has more to do.
  const NOT_YET = /\\b(wrong|incorrect|invalid|bad|unknown)\\s+(user|name|pass|log|credential|e-?mail|code|sign)|\\b(did|does|do)(n.t| not) (match|recogni[sz]e)|\\btry again\\b|\\btoo many\\b|\\b(check|open) your (e-?mail|inbox|phone)|\\b(sent|mailed) (you )?(an?|the) (e-?mail|link|code|message)|\\b(is|was|are|were) (wrong|incorrect|invalid)\\b|\\bmore information (is )?(required|needed)\\b|\\b(approve|verify|confirm) (this|that|your|the|it|you|sign|log)/i;
  const seen = (e) => {
    const r = e.getBoundingClientRect();
    return r.width > 4 && r.height > 4 && !e.closest("[aria-hidden=true], [inert]") && e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  };
  const all = (q, root = document) => Array.from(root.querySelectorAll(q)).filter(seen);
  const hint = (e) => [e.name, e.id, e.autocomplete, e.placeholder, e.getAttribute("aria-label"), e.labels && e.labels[0] && e.labels[0].innerText].join(" ");
  const says = (e) => [e.innerText, e.tagName === "INPUT" ? e.value : "", e.getAttribute("aria-label")].join(" ").trim();
  const path = (url) => { try { return new URL(url || "", location.href).pathname.split("/"); } catch { return []; } };

  const TEXT = "input:not([type]), input[type=text], input[type=email], input[type=tel], input[type=number]";
  const isCode = (e) => e.autocomplete === "one-time-code" || /\\b(otp|totp|2fa|mfa)\\b|one.?time|(verification|authentication|security|authenticator|6.digit).?code|app_totp/i.test(hint(e));
  const isUser = (e) => (e.type === "email" || /user|e-?mail|login|identifier|account/i.test(hint(e))) && !/search|filter|newsletter|subscribe|invite|friend/i.test(hint(e));

  // The page says so in as many words; not "locks after 5 incorrect attempts".
  const wrong = document.body.innerText.split(/[.!?\\n]+/).some((t) => !/\\b(if|when|after|attempts?|tries)\\b/i.test(t) && /\\b(password|credentials?|user ?name|log-?in|e-?mail)\\b.{0,40}\\b(wrong|incorrect|invalid|not correct)\\b|\\b(wrong|incorrect|invalid) ([a-z-]+ (or|and) )?(password|credentials?|user ?name|log-?in|e-?mail)\\b/i.test(t));

  // The form a field is in, or the nearest box around it that has a button.
  const scope = (e) => {
    if (e.form) return e.form;
    let p = e.parentElement;
    while (p && p !== document.body && !all("button, input[type=submit], [role=button]", p).length) p = p.parentElement;
    return p || document.body;
  };
  // What a person would press to send it. Never "Sign in with Google" and such.
  const button = (root) => {
    const form = root.tagName === "FORM";
    const found = all("button, input[type=submit], input[type=image], [role=button]", root).filter((b) => !ELSEWHERE.test(says(b)));
    const sends = form ? found.filter((b) => b.type === "submit" || b.type === "image") : [];
    return found.find((b) => IN.test(says(b))) || sends.find((b) => GO.test(says(b))) || sends[0] || found.find((b) => GO.test(says(b))) || null;
  };
  const cards = all(TEXT).some((e) => /^cc-/.test(e.autocomplete) || /card.?(number|no\\b)|\\b(cvv|cvc|csc)\\b/i.test(hint(e)));
  const outs = Array.from(document.querySelectorAll("a, button, input[type=submit], [role=button], [role=menuitem], form[action]")).filter((e) => OUT.test(e.tagName === "FORM" ? path(e.getAttribute("action")).join(" ") : (e.textContent || e.value || "").slice(0, 80) + " " + (e.getAttribute("aria-label") || "") + " " + path(e.getAttribute("href")).join(" ")));

  // The headings that speak for a field: the page's own, those in its form, and
  // the last one before it.
  const heads = (field, root) => {
    const H = "h1, h2, h3, h4, legend, [role=heading]";
    const above = all(H).filter((h) => h.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).slice(-1);
    return all("h1").concat(all(H, root), above).map((h) => h.innerText);
  };
  // Why the form around this field is not one to fill in; "" when it is.
  const why = (field) => {
    const root = scope(field);
    const b = button(root);
    const words = b ? says(b) : "";
    const inside = all("input[type=password]", root).filter((e) => !isCode(e));
    const titles = heads(field, root);
    const action = path(root.tagName === "FORM" ? root.getAttribute("action") : "");
    const paths = path(location.href).concat(action);
    if (cards) return "asks for a payment card";
    if (inside.length > 1 || inside.some((e) => e.autocomplete === "new-password" || NEW.test(hint(e)))) return "makes an account or changes a password";
    if (OTHER.test(words) && !IN.test(words)) return "is for something else, by its button";
    if (paths.some((s) => (OTHER.test(s) && !IN.test(s)) || /^(password[-_]?)?expired$/i.test(s))) return "is for something else, by its address";
    if (titles.some((h) => (/sign[\\s-]*up|\\b(create|register|join|reset|change|delete|confirm|checkout|payment)\\b/i.test(h) && !IN.test(h)) || NEW.test(h))) return "is for something else, by its heading";
    if (!b && root.tagName !== "FORM") return "has no button to press";
    if (words && !IN.test(words) && !GO.test(words)) return "does not say that it signs you in";
    // Once the user name is in, the next page need not say it again, and nor
    // does one that asks for the password again because it was wrong.
    if (stage === 1 || (stage === 2 && wrong && field.type === "password" && !outs.length)) return "";
    // A user name alone could be a newsletter or a search box, also on a page
    // whose address says login, so there the form itself has to say it.
    const own = IN.test(words) || titles.some((h) => IN.test(h) && h.length < 60) || (root.tagName === "FORM" && root.hasAttribute("action") && action.some((s) => IN_PATH.test(s)));
    const named = /\\busername\\b/.test(field.autocomplete) || /^(user_?name|login|identifier)$/i.test(field.name || field.id);
    if (!own && !(field.type === "password" ? paths.some((s) => IN_PATH.test(s)) : named && paths.some((s) => IN_PATH.test(s)))) return "does not say that it signs you in";
    return outs.length ? "is on a page that shows you signed in already" : "";
  };
  const whyCode = (field) => {
    const root = scope(field);
    const b = button(root);
    return cards || outs.some(seen) || [b ? says(b) : "", ...heads(field, root)].some((t) => SETUP.test(t));
  };

  const texts = all(TEXT);
  const passwords = all("input[type=password]").filter((e) => !isCode(e));
  const users = texts.filter((e) => !isCode(e) && isUser(e));
  const code = texts.concat(all("input[type=password]")).find(isCode);
  const password = passwords.find((e) => why(e) === "");
  const username = password
    ? texts.filter((e) => !isCode(e) && scope(e) === scope(password) && (password.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_PRECEDING)).sort((a, b) => isUser(a) - isUser(b)).pop()
    : passwords.length ? undefined : users.find((e) => why(e) === "");
  // Two things to press between the fields. After the user name: the way to the
  // password, on a page that offers a code or an app first; never while the user
  // name still shows, as it may be on its way. After the password: the Yes that
  // belongs to "Stay signed in?", which a site asks once it took the password.
  const label = (e) => (e.innerText || e.value || e.getAttribute("aria-label") || "").trim();
  const press = (want, root = document) => all("a, button, input[type=submit], [role=button], [role=link]", root).find((e) => want.test(label(e)));
  const link = stage === 1 && !passwords.length && !users.length ? press(/^(use|enter|(sign|log) in with) ((my|your|a|the) )?password( instead)?$/i) || press(/^(other ways to (sign|log) in|try another way)$/i) : null;
  const asked = stage === 2 && !passwords.length && !code && !outs.some(seen) && all("h1, h2, h3, [role=heading]").find((h) => /^(stay|keep me) (signed|logged) in\\s*\\?$/i.test(h.innerText.trim()));
  const stay = asked ? press(/^yes$/i, asked.closest("form, dialog, [role=dialog]") || scope(asked)) : null;
  // A code alone is only for a sign-in whose password login itself has sent.
  const step = password ? "password" : stage === 2 && code && !whyCode(code) ? "code" : link ? "link" : stay ? "stay" : username ? "username" : passwords.length || users.length ? "other" : "none";
  const field = password || (step === "code" ? code : username);
  const root = field ? scope(field) : null;
  if (want === "link" || want === "stay") return step === want ? link || stay : null;
  if (want === "username") return username && !username.readOnly && !username.disabled ? username : null;
  if (want === "password") return password || null;
  if (want === "code") return code && (step === "code" || (password && scope(code) === scope(password))) ? code : null;
  if (want === "remember") return root ? all("input[type=checkbox]", root).find((e) => !e.checked && /remember|stay.{0,8}(signed|logged)|keep.{0,8}(signed|logged)/i.test(hint(e))) || null : null;
  // A form with no method would put the password in the page's address.
  if (want === "post") {
    if (root && root.tagName === "FORM") {
      if ((root.getAttribute("method") || "").toLowerCase() !== "post") root.setAttribute("method", "post");
      for (const b of document.querySelectorAll("[formmethod]")) if (b.form === root) b.removeAttribute("formmethod");
    }
    return null;
  }
  if (want === "button") { const b = root && button(root); return b && !b.disabled && b.getAttribute("aria-disabled") !== "true" ? b : null; }

  // A test for a person that nobody has passed yet.
  const value = (q) => Array.from(document.querySelectorAll(q)).some((e) => e.value);
  const robot =
    (all("iframe").some((e) => /recaptcha|hcaptcha|arkoselabs|challenges\\.cloudflare/i.test(e.src) && !/size=invisible/.test(e.src) && e.getBoundingClientRect().height > 40) && !value("[name=g-recaptcha-response], [name=h-captcha-response], [name=cf-turnstile-response]")) ||
    (!!document.querySelector("[name=cf-turnstile-response]") && !value("[name=cf-turnstile-response]"));
  return {
    step, robot,
    // Seen, not only somewhere in the page: many keep a hidden menu ready.
    signed: outs.some(seen) && !code && !NOT_YET.test(document.body.innerText),
    // Enough once "Stay signed in?" was answered, or when no password was asked
    // for: many account pages keep their way out in a closed menu.
    out: outs.length > 0 && step === "none" && !code && !NOT_YET.test(document.body.innerText),
    wrong,
    // A page to sign in from, whatever else it shows.
    asksIn: all("a, button, input[type=submit], [role=button], [role=link]").some((e) => IN.test(label(e))),
    label: step === "link" || step === "stay" ? label(link || stay) : "",
    why: step === "other" ? why(passwords[0] || users[0]) : "",
    button: !!(root && button(root)),
    boxes: !!code && code.maxLength === 1,
    ready: document.readyState !== "loading",
  };
}`;

const WIPE_JS = `for (const e of document.querySelectorAll("input[type=password]")) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(e, "");
  e.dispatchEvent(new Event("input", { bubbles: true }));
}`;

// Where the tab's top page is, from the browser.
async function topPage(cdp) {
  const { frameTree } = await cdp.send("Page.getFrameTree");
  const u = new URL(frameTree.frame.url);
  return { host: u.host, where: /^https?:$/.test(u.protocol) ? u.origin + u.pathname : u.protocol, doc: frameTree.frame.loaderId, safe: u.protocol === "https:" };
}

// The page once `was` is over (another step, or another document) and has stayed
// so for a moment; with no `was`, once there is something to fill in. When time
// runs out, the page as it then is, with stuck set.
async function signinStep(cdp, was, stage, budgetMs) {
  const end = Date.now() + budgetMs;
  let held = null;
  let since = 0;
  let now = null;
  for (;;) {
    // Asked in the middle of a navigation, the page has no answer yet.
    now = (await topPage(cdp).then(async (page) => ({ ...page, ...(await evaluate(cdp, `(${SIGNIN_FN})(${stage})`)) })).catch(() => null)) || now;
    const idle = now && (now.step === "none" || now.step === "other");
    const over = now && now.ready && (was ? now.step !== was.step || now.label !== was.label || now.doc !== was.doc || (now.wrong && !was.wrong) : !idle);
    if (!over) held = null;
    else if (!held || held.step !== now.step || held.label !== now.label || held.doc !== now.doc) [held, since] = [now, Date.now()];
    else if (Date.now() - since >= (idle && !now.signed ? LOGIN_GONE_MS : LOGIN_STEADY_MS)) return now;
    if (Date.now() > end) {
      if (!now) throw new Error("the page did not answer; nothing was typed");
      return { ...now, stuck: !held };
    }
    await new Promise((r) => setTimeout(r, SAMPLE_MS));
  }
}

function savedLogin(host) {
  // Neither what it prints nor what it complains about is ever passed on:
  // either may hold part of a login.
  const r = spawnSync(process.env.WSL_CDP_LOGIN_CMD || "", ["get", host], { encoding: "utf8", timeout: LOGIN_CMD_MS, stdio: ["ignore", "pipe", "ignore"] });
  if (r.status === 3) return null;
  if (r.error || r.status !== 0) throw new Error(`the login program (WSL_CDP_LOGIN_CMD) failed (${r.error ? r.error.code : r.signal || `exit ${r.status}`}); nothing was typed`);
  let got = null;
  try {
    got = JSON.parse(r.stdout);
  } catch {
    // Reported below, without the text.
  }
  if (!got || typeof got.password !== "string" || !got.password) throw new Error("the login program (WSL_CDP_LOGIN_CMD) printed no usable login; nothing was typed");
  return got;
}

// One line for every password sent ("sent"), and one for how it ended when that
// is known: "signed-in", "accepted" (the password was right, the rest is not
// known), or "refused", which is also a page that did not go on.
const LOGIN_LOG = () => join(tabs.stateRoot(), "logins.log");
function noteLogin(host, outcome) {
  appendFileSync(LOGIN_LOG(), `${JSON.stringify({ at: new Date().toISOString(), host, outcome, owner: ME ? ME.owner : null })}\n`, { mode: 0o600 });
}
function lastLogin(host) {
  let lines = [];
  try {
    lines = readFileSync(LOGIN_LOG(), "utf8").trim().split("\n");
  } catch {
    return null;
  }
  for (const line of lines.reverse()) {
    try {
      const rec = JSON.parse(line);
      if (rec.host === host) return rec;
    } catch {
      // a line cut short
    }
  }
  return null;
}

// One login at a time for a host, across every session. Returns what gives the
// lock back, or null while another call that is still running holds it.
function lockLogin(host) {
  mkdirSync(tabs.stateRoot(), { recursive: true, mode: 0o700 });
  const file = join(tabs.stateRoot(), `login-${encodeURIComponent(host)}.lock`);
  const mine = `${process.pid} ${Date.now()}`;
  for (let tries = 0; tries < 2; tries++) {
    try {
      writeFileSync(file, mine, { flag: "wx", mode: 0o600 });
      return () => {
        try {
          if (readFileSync(file, "utf8") === mine) unlinkSync(file);
        } catch {
          // already gone
        }
      };
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
    }
    try {
      process.kill(parseInt(readFileSync(file, "utf8"), 10), 0);
      return null;
    } catch (e) {
      if (e.code === "EPERM") return null;
      // Its process is gone. What it had sent is in the log.
      try {
        unlinkSync(file);
      } catch {
        // another call was first
      }
    }
  }
  return null;
}

async function login(cdp, t, { retry }) {
  await cdp.send("Page.enable");
  const handOver = (why) => new Error(`${why}. Ask the person to finish it in ${tabWhere(t)}`);
  const sent = new Set();
  const hosts = new Set();
  const locks = new Map();
  let stage = 0;
  let typed = false;
  let stayed = false;

  const field = async (want) => {
    const r = await cdp.send("Runtime.evaluate", { expression: `(${SIGNIN_FN})(${stage}, ${JSON.stringify(want)})`, returnByValue: false });
    return r.result?.objectId ? aim(cdp, { objectId: r.result.objectId }, `the ${want}`, { quiet: true }) : null;
  };
  // The page may have moved on since it was looked at, so the browser is asked
  // again right before anything goes in.
  const same = async (on) => {
    const now = await topPage(cdp);
    if (now.host !== on.host || now.doc !== on.doc || !now.safe) throw handOver("the page changed while signing in");
  };
  const put = async (want, text, on) => {
    const el = await field(want);
    if (!el) throw handOver(`the ${want} field went away`);
    await same(on);
    if (want === "password") typed = true;
    const { landed } = await typeInto(cdp, el, text, "replace", `the ${want} field`);
    if (!landed || !landed.exact) throw handOver(`the ${want} did not go into its field whole`);
  };
  const putCode = async (code, on) => {
    if (!on.boxes) return put("code", code, on);
    // A row of one-digit boxes moves the focus itself, one digit at a time.
    const el = await field("code");
    if (!el) throw handOver("the code field went away");
    await same(on);
    await clickAt(cdp, el.x, el.y);
    for (const digit of code) {
      const box = await evaluate(cdp, `(() => { const a = document.activeElement; return !!a && a.tagName === "INPUT" && a.maxLength === 1; })()`);
      if (!box) throw handOver("the code did not go into its boxes");
      await same(on);
      await cdp.send("Input.insertText", { text: digit }, INPUT_MS);
    }
  };
  const press = async (on) => {
    let b = null;
    if (on.button) {
      // Many pages turn the button on a moment after the last character.
      for (let i = 0; !b && i < 10; i++) {
        b = await field("button");
        if (!b) await new Promise((r) => setTimeout(r, SAMPLE_MS));
      }
      if (!b) throw handOver("its button stays switched off");
    }
    await same(on);
    if (b) await clickAt(cdp, b.x, b.y);
    else await pressKey(cdp, parseKey("Enter"));
  };

  try {
    let page = await signinStep(cdp, null, stage, LOGIN_FORM_MS);
    for (;;) {
      const { host, step } = page;
      if (step === "none" || step === "other") {
        if (stage === 2 && (page.signed || (stayed && page.out))) {
          for (const h of hosts) noteLogin(h, "signed-in");
          return page;
        }
        if (stage === 2 && stayed) {
          throw new Error(`${[...hosts].join(" and ")} took the saved login and was told to stay signed in, but nothing on the page shows that you are in. Read it before you go on or ask anyone (wsl-cdp text ${t.id})`);
        }
        if (stage === 2) {
          throw new Error(`the saved login went to ${[...hosts].join(" and ")} and its form is gone, but nothing on the page shows that you are signed in. Read it before you go on or ask anyone (wsl-cdp text ${t.id})`);
        }
        // Signed in already: the user name was enough.
        if (stage === 1 && step === "none" && (page.signed || page.out) && !page.asksIn) return page;
        if (stage === 1 && step === "none") {
          throw new Error(`${host} showed no password field after the user name. It may have let you in without one, or want something else: read it before you go on or ask anyone (wsl-cdp text ${t.id})`);
        }
        if (step === "other") throw handOver(`the form showing ${page.why}, so login leaves it alone`);
        throw handOver("no sign-in form is showing in the top page (it may be a Sign in button to click first, a form inside a frame, or already signed in)");
      }
      if (step === "link" || step === "stay") {
        const el = sent.has(page.label) ? null : await field(step);
        if (el) {
          await same(page);
          await clickAt(cdp, el.x, el.y);
          sent.add(page.label);
        }
        const next = el && (await signinStep(cdp, page, stage, LOGIN_STEP_MS));
        if (!next || next.stuck) throw handOver(`${host} did not go on after "${page.label}"`);
        if (step === "stay") {
          stayed = true;
          for (const h of hosts) noteLogin(h, "accepted");
        }
        page = next;
        continue;
      }
      if (stage === 2 && step !== "code") {
        for (const h of hosts) noteLogin(h, "refused");
        throw handOver(`${host} did not take the saved login${page.wrong ? ": it says the user name or password is wrong" : ""}`);
      }
      if (sent.has(step)) throw handOver(`${host} asked for the ${step} a second time`);
      if (!page.safe) throw handOver(`${page.where} is not an https page, so nothing was typed`);

      if (!locks.has(host)) {
        const unlock = lockLogin(host);
        if (!unlock) throw new Error(`another session is signing in to ${host} right now. Load the page again in a minute: the browser is shared, so you may be signed in by then`);
        locks.set(host, unlock);
        const last = lastLogin(host);
        const again = `(once a person says it is right: wsl-cdp login --retry ${t.id})`;
        if (last && last.outcome === "refused" && !retry) throw handOver(`${host} refused the saved login at ${last.at}, so it was not sent again ${again}`);
        if (last && last.outcome === "sent" && !retry && Date.now() - Date.parse(last.at) < LOGIN_UNSURE_MS) {
          throw handOver(`the saved login went to ${host} at ${last.at} and was not seen to work, so it was not sent again ${again}`);
        }
      }
      // Asked again at every step: the host may have changed, and a code expires.
      const saved = savedLogin(host);
      if (!saved) throw handOver(`no login is saved for ${host}`);

      if (step === "code") {
        if (!saved.totp) throw handOver(`${host} wants a code, and none is saved with this login`);
        await putCode(String(saved.totp), page);
      } else {
        for (const end = Date.now() + LOGIN_FORM_MS; page.robot; page = await signinStep(cdp, null, stage, SAMPLE_MS)) {
          if (Date.now() > end) throw handOver(`${host} wants proof that a person is there, so nothing was typed`);
          await new Promise((r) => setTimeout(r, SAMPLE_MS));
        }
        await same(page);
        const withCode = step === "password" && (await field("code"));
        if (withCode && !saved.totp) throw handOver(`${host} wants a code with the password, and none is saved with this login`);
        if (await field("username")) {
          if (!saved.username) throw handOver(`${host} wants a user name, and none is saved with this login`);
          await put("username", saved.username, page);
        }
        if (step === "password") {
          const box = await field("remember").catch(() => null);
          if (box) await clickAt(cdp, box.x, box.y).catch(() => {});
          await field("post");
          await put("password", saved.password, page);
          if (withCode) await putCode(String(saved.totp), page);
          await field("post");
          hosts.add(host);
          noteLogin(host, "sent");
        }
      }
      sent.add(step);
      const then = step === "username" ? 1 : 2;
      // Many code pages send themselves at the last digit.
      let next = step === "code" ? await signinStep(cdp, page, then, 2500) : null;
      if (!next || next.stuck) {
        await press(page);
        next = await signinStep(cdp, page, then, LOGIN_STEP_MS);
      }
      stage = then;
      if (next.stuck) {
        if (next.robot) throw handOver(`${host} wants proof that a person is there`);
        if (step === "password") noteLogin(host, "refused");
        throw handOver(`${host} did not go on after the ${step}`);
      }
      if (next.doc !== page.doc) typed = false;
      page = next;
    }
  } finally {
    // A password still in the page is taken out, whatever went wrong.
    if (typed) await evaluate(cdp, WIPE_JS).catch(() => {});
    for (const unlock of locks.values()) unlock();
  }
}

// The automatic sweep runs as its own detached process with no stdio, so the
// verb that started it returns at once: a caller that captures `open`'s output
// must never wait on, or see anything from, the cleanup behind it. `open` and
// `read` start it, and so do the verbs that only look (text, eval, screenshot,
// upload, tabs --long), but those only once some call has made the record
// store: a machine that never opened a tab through the CLI gets nothing on disk.
// Without them, a released tab past its window sat for over an hour on
// 2026-12-05 because no session happened to open a page.
function startSweep({ onlyIfStore = false } = {}) {
  if (!CFG.sweep) return;
  book(() => {
    if (onlyIfStore && !existsSync(STORE.dir)) return;
    if (!STORE.sweepDue(NOW, CFG.sweepEvery)) return;
    const sweepArgs = process.argv[0] === "scriptc" ? ["sweep"] : [fileURLToPath(import.meta.url), "sweep"];
    spawn(process.execPath, sweepArgs, { detached: true, stdio: "ignore" }).unref();
  });
}

// Said wherever unrecorded tabs are counted. Nothing of wsl-cdp's ever closes
// one, and on 2026-12-05 most of them were tabs the browser had discarded
// before this release followed discarded tabs to their new ids.
const UNRECORDED_HINT =
  "wsl-cdp: a tab with no record is never closed automatically. Tabs a person opened, most tabs restored by a browser restart, " +
  "and tabs the browser discarded before wsl-cdp 0.7.0 have none; chrome://discards shows which were discarded (Loading state 'unloaded'). " +
  "Close the ones nobody needs with wsl-cdp close ID";

// This call's clock: NOW, moved on by the time the process has run. A sweep
// that saves tabs runs for many seconds, and its claims are dated by this so
// that they hold for a minute from when each was made.
const STARTED_MS = Date.now();
const clock = () => NOW + Math.floor((Date.now() - STARTED_MS) / 1000);

// Does each of these pages answer? "silent" when the socket opens and a
// one-line evaluate gets no answer in PROBE_MS, or the socket does not open in
// that time (both are what a discarded tab does), "answered" when anything
// comes back, "error" when the connection is refused. All asked at once.
async function probePages(pages, ids) {
  const out = new Map();
  await Promise.all(
    ids.map(async (id) => {
      const p = pages.get(id);
      if (!p || !p.webSocketDebuggerUrl) return out.set(id, "error");
      let cdp = null;
      try {
        cdp = await connect(p.webSocketDebuggerUrl, PROBE_MS);
      } catch (e) {
        return out.set(id, /did not open within/.test(e.message) ? "silent" : "error");
      }
      try {
        await cdp.send("Runtime.evaluate", { expression: "1", returnByValue: true }, PROBE_MS);
        out.set(id, "answered");
      } catch (e) {
        // A protocol error is still an answer; a socket that closed is not.
        out.set(id, /timed out after/.test(e.message) ? "silent" : /websocket closed/.test(e.message) ? "error" : "answered");
      } finally {
        cdp.close();
      }
    }),
  );
  return out;
}

// Follow records whose tab the browser discarded to the id it came back under
// (tabs.relinkGroups). A group moves only when exactly one of its pages is
// silent and none could not be asked. Returns the moves made; the record ids
// to keep this time although their tab is missing, with their entry in the
// last look to carry on; and the page ids to leave out of the next look. The
// last three are for a group that could not be settled now: a look that held
// those pages would rule them out for good, and one without the record's
// entry would leave nothing to match it against.
async function relinkDiscarded({ recs, pages, dry, print }) {
  const keep = new Set();
  const hide = new Set();
  // For a record kept unsettled, its entry in the last look, which the next
  // look carries on: without it the next sweep could not match the record.
  const carry = new Map();
  const moves = [];
  const groups = tabs.relinkGroups({ recs, pages, look: book(() => STORE.look()) });
  if (!groups.length) return { keep, hide, carry, moves, moved: 0 };
  const answers = await probePages(pages, [...new Set(groups.flatMap((g) => g.to))]);
  for (const g of groups) {
    const silent = g.to.filter((id) => answers.get(id) === "silent");
    const unsure = g.to.some((id) => answers.get(id) === "error");
    if (unsure) {
      keep.add(g.from);
      carry.set(g.from, g.seen);
      for (const id of g.to) hide.add(id);
      continue;
    }
    // None silent: every page there is a live one someone opened, and the
    // record's tab was closed. More than one: two discarded tabs on one
    // address, and nothing says which was this one.
    if (silent.length !== 1) continue;
    const to = silent[0];
    const rec = recs.get(g.from);
    if (dry) {
      keep.add(g.from);
      console.log(["would relink", g.from, to, g.url].join("\t"));
      continue;
    }
    if (!book(() => STORE.claim(to, clock()))) {
      keep.add(g.from);
      carry.set(g.from, g.seen);
      hide.add(to);
      continue;
    }
    try {
      if (!book(() => STORE.relink(g.from, to, NOW))) continue;
      moves.push({ from: g.from, to });
      book(() => bury(g.from, { id: g.from, to, url: g.url, reason: "discarded by the browser" }));
      const page = pages.get(to);
      book(() => STORE.log(tabs.logLine("relinked", { id: `${g.from}->${to}`, owner: rec.owner, reason: "the browser discarded it; same address, silent", url: page.url, title: page.title })));
      if (print) console.log(["relinked", g.from, to, g.url].join("\t"));
    } finally {
      book(() => STORE.release(to));
    }
  }
  return { keep, hide, carry, moves, moved: moves.length };
}

// Save what an idle held tab shows before the sweep closes it: its text, and
// its HTML when that is not huge, under <store>/saved/, readable by this user
// only. The text is read twice SAVE_GAP_MS apart and must be the same and not
// empty both times, so a page still being written is kept. A tab that does
// not answer is kept too, unless the sweep followed it from an id the browser
// discarded: then nothing of the page is in memory, and a note of its address
// and title is all there is to save. Returns the saved paths, or null to keep
// the tab.
const HTML_MAX = 20 * 1024 * 1024;
async function saveTab(c) {
  const dir = join(STORE.dir, "saved");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  const base = join(dir, c.id);
  const iso = (s) => new Date(s * 1000).toISOString();
  const head = (what) =>
    [
      `# wsl-cdp: ${what}`,
      `# tab: ${c.id}${c.rec.relinked ? ` (was ${c.rec.relinked.from} before the browser discarded it)` : ""}`,
      `# owner: ${c.rec.owner}`,
      `# address: ${tabs.cleanLine(c.page.url)}`,
      `# title: ${tabs.cleanLine(c.page.title)}`,
      `# opened: ${iso(c.rec.opened)}  last used: ${iso(c.rec.used)}  saved: ${iso(clock())}`,
      `# why: ${c.reason}`,
      "",
    ].join("\n");
  const write = (path, text) => {
    writeFileSync(path, text, { mode: 0o600 });
    // Confirm it is all there before anything is closed on the strength of it.
    if (readFileSync(path, "utf8") !== text) throw new Error(`could not save ${path}`);
    // Dated by this call's clock, like the notes in closed/, so the prune and
    // a test's chosen moment agree.
    const t = clock();
    utimesSync(path, t, t);
    return path;
  };
  const answers = await probePages(new Map([[c.id, c.page]]), [c.id]);
  if (answers.get(c.id) === "silent") {
    // Only a tab still discarded holds nothing to read. One used since the
    // sweep followed it was shown and answered, and its silence now means
    // something else: it is kept, as any tab that does not answer is.
    if (!tabs.stillDiscarded(c.rec)) return null;
    return {
      saved: write(
        `${base}.txt`,
        `${head("the browser had discarded this tab, so nothing of the page was in memory to save before it was closed")}\n`,
      ),
    };
  }
  if (answers.get(c.id) !== "answered") return null;
  let cdp;
  try {
    cdp = await connect(c.page.webSocketDebuggerUrl, SAVE_READ_MS);
  } catch {
    return null;
  }
  try {
    const read = () => cdp.send("Runtime.evaluate", { expression: "document.body ? document.body.innerText : ''", returnByValue: true }, SAVE_READ_MS);
    const first = (await read()).result?.value;
    await new Promise((r) => setTimeout(r, SAVE_GAP_MS));
    const second = (await read()).result?.value;
    if (typeof first !== "string" || !first.trim() || first !== second) return null;
    const out = { saved: write(`${base}.txt`, `${head("saved this tab's text before closing it")}\n${cleanText(first)}\n`) };
    try {
      const html = (await cdp.send("Runtime.evaluate", { expression: "document.documentElement.outerHTML", returnByValue: true }, SAVE_READ_MS)).result?.value;
      if (typeof html === "string" && html.length <= HTML_MAX) out.html = write(`${base}.html`, html);
    } catch {
      // The text is what was promised; the HTML is a bonus.
    }
    return out;
  } catch {
    return null;
  } finally {
    cdp.close();
  }
}

// jq's @uri, which the CLI used for this before: everything but the
// unreserved characters is percent-encoded.
function uriEncode(s) {
  return encodeURIComponent(s).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
}

async function newTab(url) {
  let res;
  try {
    res = await http(`/json/new?${uriEncode(url)}`, { method: "PUT" });
  } catch (e) {
    throw new Error(`cannot reach the bridge at ${BASE}/json/new (${e.message}) — run: wsl-cdp doctor`);
  }
  if (!res.ok) throw new Error(`the browser refused to open a tab (/json/new answered ${res.status})`);
  return res.json();
}

// The tabs showing in a browser window right now, which a person may be
// looking at. /json/list cannot say which those are: it puts the newest tab
// first even when that tab was made in the background (measured on a headed
// browser). The browser-level target list does mark the active tab of each
// window, but as a "tab" target with an id of its own, so it is matched to
// pages by address and title, and every match is kept. Tabs and pages come
// from one answer, so a page that changes its title between two questions
// cannot slip through. When the browser does not say which tab is showing
// (headless has no window; the question can fail), the first tab in
// /json/list is kept instead: the best guess there is.
async function activePages(list) {
  const guess = new Set(list.length ? [list[0].id] : []);
  try {
    const ver = await getJson("/json/version", 5000);
    const browser = await connect(ver.webSocketDebuggerUrl, 5000);
    try {
      const { targetInfos } = await browser.send("Target.getTargets", { filter: [{ type: "tab" }, { type: "page" }] }, 5000);
      const all = targetInfos || [];
      const showing = all.filter((t) => t.type === "tab" && t.embedderData?.tabActive);
      if (!showing.length) return guess;
      return new Set(all.filter((p) => p.type === "page" && showing.some((a) => a.url === p.url && a.title === p.title)).map((p) => p.targetId));
    } finally {
      browser.close();
    }
  } catch {
    return guess;
  }
}

// Close a tab unless it is the browser's last page tab: closing that one can
// exit a browser that was started with nothing but a debugging port.
async function closeTab(id) {
  const pages = pageMap(await getJson("/json/list"));
  if (!pages.has(id)) return true;
  if (pages.size <= 1) return false;
  return (await http(`/json/close/${id}`, {}, 5000)).ok;
}

// Reload one of the session's own tabs for `open`, and return once the reload
// has taken: the old document is gone and the new one is on its way. That is
// where a new tab stands when `open` returns, and `open` never waited for a
// page to finish. A reload that has not taken within REUSE_MS throws, and the
// caller opens a new tab: handing back a tab that still shows the old document
// would let the next `text` read stale words.
async function reloadForReuse(page) {
  const until = Date.now() + REUSE_MS;
  const left = () => Math.max(1, until - Date.now());
  const cdp = await connect(page.webSocketDebuggerUrl, left());
  try {
    await cdp.send("Page.enable", {}, left());
    const took = new Promise((res) => {
      const off = cdp.on("Page.frameNavigated", (p) => {
        if (p?.frame?.parentId) return; // a frame inside the page, not the page
        off();
        res(true);
      });
      setTimeout(() => {
        off();
        res(false);
      }, left());
    });
    await cdp.send("Page.reload", {}, left());
    if (!(await took)) throw new Error("the reload did not start in time");
  } finally {
    cdp.close();
  }
}

const argv = process.argv.slice(2);
const cmd = argv[0] || "";
if (cmd === "--version") {
  const runtime = process.argv[0] === "scriptc" ? "scriptc" : "node";
  console.log(`wsl-cdp-drive 1 (${runtime})`);
  process.exit(0);
}
// eval and upload take page text as arguments, which may itself start with
// "--": only the tab verbs have flags.
const TAB_VERBS = new Set(["open", "read", "tabs", "hold", "release", "sweep"]);
const rest = argv.slice(1);
const flags = new Set(TAB_VERBS.has(cmd) ? rest.filter((a) => a.startsWith("--")) : []);
const [a1, a2, a3] = TAB_VERBS.has(cmd) ? rest.filter((a) => !a.startsWith("--")) : rest;

try {
  if (cmd === "eval") {
    if (!a1) throw new Error("usage: wsl-cdp eval JS [TAB_ID]");
    await withCdp(await defaultTab(a2, "eval"), "drive", async (cdp) => {
      console.log(JSON.stringify(await evaluate(cdp, a1)));
    });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "text") {
    await withCdp(await defaultTab(a1, "text"), "read", async (cdp) => {
      console.log(cleanText(await evaluate(cdp, "document.body.innerText")));
    });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "screenshot") {
    if (!a1) throw new Error("usage: wsl-cdp screenshot FILE [TAB_ID]");
    await withCdp(await defaultTab(a2, "screenshot"), "read", async (cdp, t) => {
      console.log(`${a1} (${await capture(cdp, a1)} bytes, tab ${t.id})`);
    });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "click") {
    const usage = "usage: wsl-cdp click SELECTOR TAB_ID";
    if (!a1) throw new UsageError(usage);
    requireTab(a2, usage);
    await withCdp(a2, "drive", hinted(async (cdp, t) => {
      const el = await locate(cdp, a1);
      await clickAt(cdp, el.x, el.y);
      console.log(`clicked ${el.desc} at (${el.x},${el.y}) in ${tabWhere(t)}`);
    }), { draw: true });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "type") {
    // From the CLI: type <append|replace> SELECTOR TEXT TAB_ID.
    const [mode, selector, text, tabId] = rest;
    const usage = "usage: wsl-cdp type [--replace] SELECTOR TEXT TAB_ID";
    if (mode !== "append" && mode !== "replace") throw new UsageError(usage);
    if (!selector || text === undefined) throw new UsageError(usage);
    requireTab(tabId, usage);
    if (text === "" && mode !== "replace") throw new UsageError("nothing to type: TEXT is empty (to empty a field: wsl-cdp type --replace SELECTOR '' TAB_ID)");
    await withCdp(tabId, "drive", hinted(async (cdp, t) => {
      const el = await locate(cdp, selector, { quiet: true });
      const { had, landed } = await typeInto(cdp, el, text, mode, selector);
      const n = [...text].length;
      const chars = (k) => `${k} char${k === 1 ? "" : "s"}`;
      const how = mode === "replace" ? `, replacing the ${chars(had)} it held` : had ? `, after the ${chars(had)} it held` : "";
      const ok = !!landed;
      if (ok && !landed.exact && landed.same) {
        throw new Error(`the text did not go into ${el.desc}: it still holds ${chars(had)} (the page dropped it: a field script controls, or one at its maxlength); the click went in, no text did`);
      }
      console.log(`typed ${chars(n)} into ${el.desc} at (${el.x},${el.y}) in ${tabWhere(t)}${how}${ok ? `; it now holds ${landed.len}` : ""}`);
      if (ok && !landed.exact) {
        console.error(`wsl-cdp: ${el.desc} does not ${mode === "replace" ? "hold exactly" : "end with"} the text typed: the page changed, cut or reformatted it (an input mask, maxlength or autocomplete); look before going on (wsl-cdp screenshot FILE ${t.id})`);
      }
    }), { draw: true });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "key") {
    const usage = "usage: wsl-cdp key KEY TAB_ID";
    if (!a1) throw new UsageError(usage);
    const k = parseKey(a1);
    requireTab(a2, usage);
    await withCdp(a2, "drive", hinted(async (cdp, t) => {
      // What has focus, so the caller can see where the key went: LOOK_FN on
      // the focused element, with a point off the page (only its name is used).
      const on = await evaluate(cdp, `(${LOOK_FN}).call(document.activeElement || document.body, -1, -1, true).desc`).catch(() => null);
      await pressKey(cdp, k);
      console.log(`pressed ${k.label} in ${tabWhere(t)}${on ? ` with focus on ${cleanText(on).slice(0, 120)}` : ""}`);
    }), { draw: true });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "login") {
    // From the CLI: login <once|retry> TAB_ID.
    const usage = "usage: wsl-cdp login [--retry] TAB_ID";
    requireTab(a2, usage);
    if (!process.env.WSL_CDP_LOGIN_CMD) throw new Error("no saved logins are set up on this machine (WSL_CDP_LOGIN_CMD is not set). Ask the person to sign in in that tab");
    await withCdp(a2, "drive", hinted(async (cdp, t) => {
      const page = await login(cdp, t, { retry: a1 === "retry" });
      console.log(`signed in: tab ${t.id} is now at ${page.where} and ${page.signed ? "offers to sign out" : "has a sign-out in its menu"}`);
    }), { draw: true });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "upload") {
    if (!a1 || !a2) throw new Error("usage: wsl-cdp upload FILE SELECTOR [TAB_ID]");
    await withCdp(await defaultTab(a3, "upload"), "drive", async (cdp, t) => {
      await cdp.send("DOM.enable");
      const { root } = await cdp.send("DOM.getDocument", { depth: 1 });
      const { nodeId } = await cdp.send("DOM.querySelector", { nodeId: root.nodeId, selector: a2 });
      if (!nodeId) throw new Error(`no element matches selector: ${a2}`);
      await cdp.send("DOM.setFileInputFiles", { files: [a1], nodeId });
      // setFileInputFiles alone does not reliably fire the page's own handlers
      // (measured against GitHub's social-preview uploader): dispatch input +
      // change on the same selector so uploader JS reacts.
      await evaluate(cdp, `(() => {
        const el = document.querySelector(${JSON.stringify(a2)});
        el.dispatchEvent(new Event("input", { bubbles: true }));
        el.dispatchEvent(new Event("change", { bubbles: true }));
        return true; })()`);
      console.log(`upload set: ${a1} -> ${a2} (tab ${t.id}); the page's own uploader takes it from here`);
    });
    startSweep({ onlyIfStore: true });
  } else if (cmd === "open") {
    const url = a1;
    if (!url) throw new Error("usage: wsl-cdp open [--new] URL");
    // A caller with no session identity gets what `open` always did: a new
    // tab and no record.
    const tracked = Boolean(ME) && prepareStore();
    let recs = null;
    let pages = null;
    if (tracked) {
      // A failure here is a failure to look, not to open: go on to a new tab.
      try {
        // Records first, as in the sweep: the tab list is then the newest thing
        // this decides on, and a record that changes meanwhile is caught by
        // the second look below, once the tab is claimed.
        const loaded = STORE.load();
        pages = pageMap(await getJson("/json/list", 5000));
        recs = loaded;
        book(() => STORE.beat(ME, NOW));
      } catch {
        recs = null;
      }
    }
    let done = false;
    const mine = recs && !flags.has("--new") ? tabs.pickReuse({ recs, pages, owner: ME.owner, url, now: NOW, cfg: CFG, globs: GLOBS }) : null;
    if (mine && book(() => STORE.claim(mine.id, NOW))) {
      try {
        // Look again now that the tab is claimed: it may have been driven,
        // held or used since the records were read.
        const cur = STORE.get(mine.id);
        if (cur && !cur.driven && !cur.held && cur.used === mine.used) {
          STORE.used(mine.id, NOW);
          await reloadForReuse(pages.get(mine.id));
          // A new tab comes to the front, so a reused one does too.
          await http(`/json/activate/${mine.id}`, {}, 3000).catch(() => {});
          console.log(`${mine.id}\t${url}`);
          done = true;
          book(() => STORE.log(tabs.logLine("reused", { id: mine.id, owner: ME.owner, reason: "same address, only read", url })));
        }
      } catch {
        // The tab went away or would not reload: a new one below.
      } finally {
        book(() => STORE.release(mine.id));
      }
    }
    if (!done) {
      let t;
      try {
        t = await newTab(url);
      } catch (e) {
        // The browser was asked for a tab and gave none, or did not answer in
        // time. A slow browser may still be making it, so nothing may ask
        // again: exit 3 tells the CLI not to fall back to its own request.
        console.error(`wsl-cdp: ${e.message}`);
        process.exit(3);
      }
      console.log(`${t.id}\t${t.url}`);
      if (tracked) {
        // Only a conversation address or a WSL_CDP_TAB_HOLD pattern gives the
        // record a `held` flag at once. A tab opened on a temporary chat's
        // start page is held by the sweep for as long as it is not on a
        // sign-in page, so a redirect there leaves nothing held.
        book(() => STORE.create({ id: t.id, owner: ME.owner, url, held: tabs.matchesHold(url, LASTING) }, NOW));
        const note = recs ? book(() => tabs.nudge({ recs, pages, owner: ME.owner, url, now: NOW, newId: t.id, globs: GLOBS, signIn: SIGNIN, saveIdle: CFG.saveIdle })) : null;
        if (note) console.error(note);
      }
    }
    if (tracked) startSweep();
  } else if (cmd === "read") {
    const url = a1;
    const shot = a2;
    if (!url) throw new Error("usage: wsl-cdp read URL [--shot FILE]");
    const loadMs = envMs("WSL_CDP_READ_TIMEOUT", 30000);
    const settleMs = envMs("WSL_CDP_READ_SETTLE", 8000);
    const writable = prepareStore();
    let id = null;
    let closing = null;
    // One close, however many times this is asked for: a stop signal that
    // arrives while the close is under way waits for that close instead of
    // exiting over it.
    const cleanup = () => {
      if (!closing && id) {
        const tab = id;
        closing = (async () => {
          const closed = await closeTab(tab).catch(() => false);
          if (closed) book(() => STORE.drop(tab));
          else console.error(`wsl-cdp: left tab ${tab} open (it is the browser's last tab, or the close failed)`);
        })();
      }
      return closing || Promise.resolve();
    };
    // A read that is stopped part-way still closes its tab; if it is killed
    // outright, the record below lets the next sweep close it.
    for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) {
      process.on(sig, () => cleanup().finally(() => process.exit(130)));
    }
    try {
      // Only the browser-level socket can ask for a background tab; the HTTP
      // endpoint always fronts the tab it makes. A background tab cannot take
      // the front from a tab another session is typing into.
      try {
        const ver = await getJson("/json/version");
        const browser = await connect(ver.webSocketDebuggerUrl);
        try {
          id = (await browser.send("Target.createTarget", { url: "about:blank", background: true })).targetId;
        } finally {
          browser.close();
        }
      } catch {
        id = (await newTab("about:blank")).id;
      }
      if (writable) book(() => STORE.create({ id, owner: ME ? ME.owner : "-", url, ephemeral: true, read: true }, NOW));
      await withCdp(
        id,
        null,
        async (cdp) => {
          const { fired, settled } = await loadAndSettle(
            cdp,
            async () => {
              const nav = await cdp.send("Page.navigate", { url }, loadMs);
              if (nav.errorText) throw new Error(`could not load ${url}: ${nav.errorText}`);
            },
            { loadMs, settleMs },
          );
          const landed = await evaluate(cdp, "location.href");
          if (!fired) console.error(`wsl-cdp: ${url} did not finish loading within ${loadMs / 1000}s; printing what is there`);
          else if (!settled) console.error("wsl-cdp: the page was still changing when the wait ran out; printing what is there");
          if (landed && landed !== url && landed !== `${url}/`) console.error(`wsl-cdp: landed on ${cleanText(landed)}`);
          if (shot) console.error(`${shot} (${await capture(cdp, shot)} bytes)`);
          console.log(cleanText(await evaluate(cdp, "document.body ? document.body.innerText : ''")));
        },
        { draw: true },
      );
    } finally {
      await cleanup();
    }
    if (writable) startSweep();
  } else if (cmd === "tabs") {
    if (flags.has("--mine") && !ME) {
      console.error("wsl-cdp: tabs --mine needs a session identity (CLAUDE_CODE_SESSION_ID or WSL_CDP_OWNER); this shell has none");
      process.exit(2);
    }
    const list = (await getJson("/json/list")).filter((x) => x.type === "page");
    const recs = STORE.load();
    noteConversations(recs, pageMap(list));
    const owners = STORE.owners();
    let rows = list.map((p) => {
      const rec = recs.get(p.id);
      const state = !rec ? "-" : ME && rec.owner === ME.owner ? "mine" : tabs.ownerAlive(owners.get(rec.owner), rec.owner) ? "live" : "gone";
      const kind = !rec ? "-" : tabs.isReleased(rec) ? "released" : tabs.isHeld(rec, p, GLOBS, SIGNIN) ? "held" : rec.ephemeral ? "reading" : rec.driven ? "driven" : rec.read ? "read" : "opened";
      return {
        id: p.id,
        url: p.url,
        title: p.title || "",
        owner: rec ? rec.owner : null,
        state,
        kind,
        opened: rec ? rec.opened : null,
        used: rec ? rec.used : null,
      };
    });
    if (flags.has("--mine")) rows = rows.filter((r) => r.state === "mine");
    const long = flags.has("--long");
    if (flags.has("--json")) {
      console.log(JSON.stringify(long ? rows : rows.map(({ id, url }) => ({ id, url })), null, 2));
    } else {
      for (const r of rows) {
        if (!long) console.log(`${r.id}\t${r.url}`);
        else {
          const age = r.opened === null ? "-" : tabs.fmtAge(NOW - r.opened);
          const unused = r.used === null ? "-" : tabs.fmtAge(NOW - r.used);
          console.log([r.id, r.owner ? r.owner.slice(0, 8) : "-", r.state, r.kind, age, unused, r.url].join("\t"));
        }
      }
      // A person reading the long listing is told what the rows with no
      // record are, on stderr, so the listing itself parses as before.
      if (long && rows.some((r) => r.owner === null)) console.error(UNRECORDED_HINT);
    }
    startSweep({ onlyIfStore: true });
  } else if (cmd === "hold") {
    const ids = rest.filter((a) => !a.startsWith("--"));
    if (!ids.length) throw new Error("usage: wsl-cdp hold TAB_ID...");
    for (const id of ids) {
      if (!STORE.get(id)) {
        console.log(`${id}\tno record: nothing closes this tab automatically`);
        continue;
      }
      STORE.cancelRelease(id);
      STORE.mark(id, "held", NOW);
      console.log(`${id}\theld`);
    }
  } else if (cmd === "release") {
    let after = CFG.idleReleased;
    const ids = [];
    for (let i = 0; i < rest.length; i += 1) {
      const a = rest[i];
      if (a === "--after" || a.startsWith("--after=")) {
        const v = a === "--after" ? rest[(i += 1)] : a.slice("--after=".length);
        if (!/^[0-9]{1,9}$/.test(v ?? "")) throw new Error("release --after takes a whole number of seconds");
        after = Number(v);
      } else if (a.startsWith("--")) {
        throw new Error(`unknown option '${a}' for release (supported: --after SECONDS)`);
      } else ids.push(a);
    }
    if (!ids.length) throw new Error("usage: wsl-cdp release TAB_ID... [--after SECONDS]");
    for (const id of ids) {
      if (!STORE.get(id)) {
        console.log(`${id}\tno record: nothing closes this tab automatically; once what it holds is saved, close it with wsl-cdp close ${id}`);
        continue;
      }
      // The window runs from the release: a tab last used hours ago must not
      // close at the next sweep, before the follow-up time it was promised.
      // The one exception is the session's own count: past its keepReleased
      // newest released tabs, the oldest go sooner (tabs.sweepPlan).
      if (!STORE.markReleased(id, after, NOW)) {
        console.log(`${id}\twithdrawn: an eval, upload or hold began in it while it was being released, so it stays held; release it again once what it holds is saved`);
        continue;
      }
      const keep = CFG.keepReleased;
      console.log(
        `${id}\treleased: closes once unused for ${tabs.fmtAge(after)}, or sooner once this session has released ${keep} newer tab${keep === 1 ? "" : "s"}; an eval, upload or hold in it first cancels this`,
      );
    }
  } else if (cmd === "sweep") {
    const dry = flags.has("--dry-run");
    const print = flags.has("--print") || dry;
    if (!prepareStore()) {
      if (print) console.error(`wsl-cdp: cannot write the tab records under ${STORE.dir}; nothing swept`);
      process.exit(0);
    }
    // Records first, then the browser's list. The other way round, a tab that
    // `open` made in between would have a record and no place in the list, and
    // its record would be thrown away as a closed tab's.
    const recs = STORE.load();
    const list = (await getJson("/json/list")).filter((x) => x.type === "page");
    const pages = pageMap(list);
    // A record whose tab the browser discarded follows the tab to its new id;
    // only then is anything planned, so the tab is planned under its record.
    const relinked = await relinkDiscarded({ recs, pages, dry, print });
    // Only the moved records are read again. The probes take seconds, and a
    // record an `open` made meanwhile has no place in the list read before
    // them: reading every record again would drop that one as a closed tab's.
    for (const { from, to } of relinked.moves) {
      recs.delete(from);
      const moved = book(() => STORE.get(to));
      if (moved) recs.set(to, moved);
    }
    // Only ask the browser which tabs are showing when there is a record to
    // act on: most sweeps find nothing to do.
    const active = recs.size ? await activePages(list) : new Set();
    // Written before planning; the plan holds these tabs by their address anyway.
    if (!dry) noteConversations(recs, pages);
    const plan = tabs.sweepPlan({ recs, pages, owners: STORE.owners(), now: NOW, cfg: CFG, globs: GLOBS, signIn: SIGNIN, active });
    if (!dry) for (const id of plan.drop) if (!relinked.keep.has(id)) STORE.drop(id);
    let closed = 0;
    const closedIds = new Set();
    let saves = 0;
    for (const c of plan.close) {
      if (dry) {
        console.log(["would close", c.id, c.reason, c.page.url].join("\t"));
        continue;
      }
      if (c.save && saves >= SAVES_PER_SWEEP) continue;
      // Take the tab, then look again: it may have been used, driven, held or
      // had its release taken back since the records were read, or an `open`
      // may be reloading it now.
      if (!STORE.claim(c.id, clock())) continue;
      try {
        const unchanged = () => {
          const cur = STORE.get(c.id);
          return Boolean(cur) && cur.used === c.rec.used && cur.driven === c.rec.driven && cur.held === c.rec.held && cur.released === c.rec.released;
        };
        if (!unchanged()) continue;
        // A held tab is closed for sitting idle only once what it shows is on
        // disk, and only if nothing used it while that was being written: the
        // save takes seconds, and the claim stops other verbs from starting on
        // it only for the moment they check.
        let keepNote = null;
        if (c.save) {
          saves += 1;
          keepNote = await saveTab(c).catch(() => null);
          if (!keepNote || !unchanged()) continue;
        }
        // Two closes rest on the browser as it was when the list was read: a
        // sign-in page may have been signed through since, and the tab is
        // then on the page it was opened for; and a newer released tab may
        // have closed, or had its release taken back by a follow-up, which
        // brings this one back inside the session's count. Those look at the
        // browser again, and since a drive can land while the list is fetched,
        // at the record again after it.
        if (c.signIn || c.capped) {
          let fresh = null;
          try {
            fresh = pageMap(await getJson("/json/list", 5000));
          } catch {
            fresh = null;
          }
          const shown = fresh ? fresh.get(c.id) : null;
          if (!shown || !unchanged()) continue;
          if (c.signIn && !tabs.matchesHold(shown.url, SIGNIN)) continue;
          if (c.capped && !tabs.surplusReleased({ recs: STORE.load(), pages: fresh, cfg: CFG, globs: GLOBS, signIn: SIGNIN }).has(c.id)) continue;
        }
        let ok = false;
        try {
          ok = (await http(`/json/close/${c.id}`, {}, 5000)).ok;
        } catch {
          ok = false;
        }
        if (!ok) continue;
        closed += 1;
        closedIds.add(c.id);
        STORE.drop(c.id);
        // Where the page went, and for a saved one where its text is: the
        // address shown last, since a chat's opened address is its start page.
        const url = c.save ? c.page.url : c.rec.url;
        book(() => bury(c.id, { id: c.id, url, reason: c.reason, ...(keepNote || {}) }));
        const reason = keepNote ? `${c.reason}: ${keepNote.saved}` : c.reason;
        book(() => STORE.log(tabs.logLine("closed", { id: c.id, owner: c.rec.owner, reason, url: c.page.url, title: c.page.title })));
        if (print) console.log(["closed", c.id, reason, c.page.url].join("\t"));
      } finally {
        STORE.release(c.id);
      }
    }
    if (!dry) {
      // What this sweep saw, for the next one to match discarded tabs against:
      // the pages listed, less the ones it closed, which the next sweep would
      // otherwise count as gone at their address. A page whose group could not
      // be settled now is left out, so the next sweep can still take it for the
      // tab it may be, and that group's record keeps its entry from the last
      // look, so the next sweep can still match it.
      const seen = {};
      for (const p of list) if (!relinked.hide.has(p.id) && !closedIds.has(p.id)) seen[p.id] = { url: p.url, title: p.title || "" };
      for (const [id, entry] of relinked.carry) if (entry) seen[id] = entry;
      book(() => STORE.writeLook({ at: NOW, pages: seen }));
      book(() => pruneOld(buriedDir(), 7 * 86400));
      book(() => pruneOld(join(STORE.dir, "saved"), SAVED_KEEP_S));
    }
    if (print) {
      const recorded = recs.size - plan.drop.length;
      const left = recorded - (dry ? plan.close.length : closed);
      const unrecorded = pages.size - recorded;
      console.error(
        `wsl-cdp: ${dry ? `would close ${plan.close.length}` : `closed ${closed}`} of ${recorded} recorded tab${recorded === 1 ? "" : "s"}; ` +
          `${left} recorded and ${unrecorded} unrecorded tab${unrecorded === 1 ? "" : "s"} ${dry ? "would stay" : "stay"} open`,
      );
      if (relinked.moved) console.error(`wsl-cdp: followed ${relinked.moved} tab${relinked.moved === 1 ? "" : "s"} the browser discarded to ${relinked.moved === 1 ? "its" : "their"} new id`);
      if (unrecorded) console.error(UNRECORDED_HINT);
      if (plan.kept.heldGone) {
        const how = CFG.saveIdle > 0
          ? `A held tab closes only once unused for ${tabs.fmtAge(CFG.saveIdle)} (WSL_CDP_TAB_SAVE_IDLE), with its text saved first`
          : "Nothing closes a held tab automatically unless WSL_CDP_TAB_SAVE_IDLE is set";
        console.error(`wsl-cdp: ${plan.kept.heldGone} of the held tabs belong to sessions that are gone. ${how}: list them with wsl-cdp tabs --long`);
      }
    }
  } else {
    console.error("usage: wsl-cdp <eval|text|screenshot|upload|click|type|key|login|open|read|tabs|hold|release|gc> ...");
    process.exit(2);
  }
  process.exit(0);
} catch (e) {
  console.error(`wsl-cdp: ${e.message}`);
  process.exit(e instanceof UsageError ? 2 : 1);
}
