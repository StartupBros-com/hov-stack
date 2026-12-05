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
// Tab selection for the page verbs: explicit tabId, else the first "page" target.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, statSync, unlinkSync, utimesSync, writeFileSync } from "node:fs";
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
function pruneBuried() {
  for (const name of readdirSync(buriedDir())) {
    const p = join(buriedDir(), name);
    if (NOW - Math.floor(statSync(p).mtimeMs / 1000) > 7 * 86400) unlinkSync(p);
  }
}

async function target(tabId) {
  const list = await getJson("/json/list");
  const t = tabId
    ? list.find((x) => x.id === tabId)
    : list.find((x) => x.type === "page");
  if (!t) {
    if (!tabId) throw new Error("no page targets (wsl-cdp open URL first)");
    const note = book(() => buried(tabId));
    if (note) {
      throw new Error(
        `no tab ${tabId}: wsl-cdp closed it ${tabs.fmtAge(NOW - note.at)} ago (${note.reason}). Open the page again: wsl-cdp open ${note.url}`,
      );
    }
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
// drawing with it). Only `read` asks for it, because only `read` works in a
// tab it put in the background itself; the other verbs leave the page's own
// view of its visibility alone.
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

// What a page shows, as one hash: its address, the text of its main region
// (the whole body when it has none, so a sidebar that lists other pages does
// not count), and what is typed or ticked in its fields, which innerText
// leaves out. Password fields are skipped. Runs of whitespace count as one
// space, since a new turn or a typed word adds more than whitespace. Measured
// on 2026-12-05: ten idle ChatGPT conversations hashed the same five minutes
// apart; the one that changed had a reply arriving. The page answers with one
// string, so nothing it returns is taken for anything but text.
const FINGERPRINT_JS = `JSON.stringify((() => {
  const root = document.querySelector("main") || document.body;
  if (!root) return [location.href, "", []];
  const skip = /^(hidden|password|file|submit|button|reset|image)$/i;
  const fields = [...root.querySelectorAll("textarea, input, select, [contenteditable=true]")]
    .filter((el) => !skip.test(el.type || ""))
    .map((el) => (el.isContentEditable ? el.innerText : /^(checkbox|radio)$/i.test(el.type || "") ? String(el.checked) : el.value) || "");
  return [location.href, root.innerText, fields];
})())`;
function fingerprintOf(raw) {
  let parts = null;
  try {
    parts = JSON.parse(raw);
  } catch {
    parts = null;
  }
  const flat = Array.isArray(parts) ? [parts[0], parts[1], ...(Array.isArray(parts[2]) ? parts[2] : [])] : [raw];
  const text = flat.map((s) => cleanText(s).replace(/\s+/g, " ").trim()).join("\n");
  return createHash("sha256").update(text).digest("hex");
}
// The fingerprint of a tab's page, or null when it cannot be had in a few
// seconds (the browser is stalled, the tab is frozen or gone). A read only:
// the record is not touched, so neither the tab's last use nor its release
// changes.
const FINGERPRINT_MS = 4000;
async function pageFingerprint(id) {
  const until = Date.now() + FINGERPRINT_MS;
  const left = () => Math.max(1, until - Date.now());
  let cdp = null;
  try {
    const t = pageMap(await getJson("/json/list", left())).get(id);
    if (!t) return null;
    cdp = await connect(t.webSocketDebuggerUrl, left());
    const r = await cdp.send("Runtime.evaluate", { expression: FINGERPRINT_JS, returnByValue: true }, left());
    if (r.exceptionDetails || typeof r.result?.value !== "string") return null;
    return fingerprintOf(r.result.value);
  } catch {
    return null;
  } finally {
    if (cdp) cdp.close();
  }
}

async function capture(cdp, file) {
  const { data } = await cdp.send("Page.captureScreenshot", { format: "png" });
  const buf = Buffer.from(data, "base64");
  writeFileSync(file, buf);
  return buf.length;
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

// The automatic sweep runs as its own detached process with no stdio, so the
// verb that started it returns at once: a caller that captures `open`'s output
// must never wait on, or see anything from, the cleanup behind it.
function startSweep() {
  if (!CFG.sweep) return;
  book(() => {
    if (!STORE.sweepDue(NOW, CFG.sweepEvery)) return;
    spawn(process.execPath, [fileURLToPath(import.meta.url), "sweep"], { detached: true, stdio: "ignore" }).unref();
  });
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
const cmd = argv[0];
// eval and upload take page text as arguments, which may itself start with
// "--": only the tab verbs have flags.
const TAB_VERBS = new Set(["open", "read", "tabs", "hold", "release", "sweep"]);
const rest = argv.slice(1);
const flags = new Set(TAB_VERBS.has(cmd) ? rest.filter((a) => a.startsWith("--")) : []);
const [a1, a2, a3] = TAB_VERBS.has(cmd) ? rest.filter((a) => !a.startsWith("--")) : rest;

try {
  if (cmd === "eval") {
    if (!a1) throw new Error("usage: wsl-cdp eval JS [TAB_ID]");
    await withCdp(a2 || undefined, "drive", async (cdp) => {
      console.log(JSON.stringify(await evaluate(cdp, a1)));
    });
  } else if (cmd === "text") {
    await withCdp(a1 || undefined, "read", async (cdp) => {
      console.log(cleanText(await evaluate(cdp, "document.body.innerText")));
    });
  } else if (cmd === "screenshot") {
    if (!a1) throw new Error("usage: wsl-cdp screenshot FILE [TAB_ID]");
    await withCdp(a2 || undefined, "read", async (cdp, t) => {
      console.log(`${a1} (${await capture(cdp, a1)} bytes, tab ${t.id})`);
    });
  } else if (cmd === "upload") {
    if (!a1 || !a2) throw new Error("usage: wsl-cdp upload FILE SELECTOR [TAB_ID]");
    await withCdp(a3 || undefined, "drive", async (cdp, t) => {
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
        const note = recs ? book(() => tabs.nudge({ recs, pages, owner: ME.owner, url, now: NOW, newId: t.id, globs: GLOBS, signIn: SIGNIN })) : null;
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
      const state = !rec ? "-" : ME && rec.owner === ME.owner ? "mine" : tabs.ownerAlive(owners.get(rec.owner)) ? "live" : "gone";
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
    }
  } else if (cmd === "hold") {
    const ids = rest.filter((a) => !a.startsWith("--"));
    if (!ids.length) throw new Error("usage: wsl-cdp hold TAB_ID...");
    for (const id of ids) {
      if (!STORE.get(id)) {
        console.log(`${id}\tno record: nothing closes this tab automatically`);
        continue;
      }
      STORE.cancelRelease(id);
      // A hold is the last word: no earlier release's fingerprint may close it.
      STORE.clearFingerprint(id);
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
      // What the page shows now is what the caller says is saved. Read before
      // the release is made, between two looks at the cancel token: a drive
      // that began in between may have changed the page as it was read, so
      // that read is not kept. A page that cannot be read leaves the release
      // as it always was, with no fingerprint.
      const token = book(() => STORE.cancelToken(id));
      const shown = await pageFingerprint(id);
      // The window runs from the release: a tab last used hours ago must not
      // close at the next sweep, before the follow-up time it was promised.
      // The one exception is the session's own count: past its keepReleased
      // newest released tabs, the oldest go sooner (tabs.sweepPlan).
      if (!STORE.markReleased(id, after, NOW)) {
        book(() => STORE.clearFingerprint(id));
        console.log(`${id}\twithdrawn: an eval, upload or hold began in it while it was being released, so it stays held; release it again once what it holds is saved`);
        continue;
      }
      if (shown && book(() => STORE.cancelToken(id)) === token) book(() => STORE.setFingerprint(id, shown, after, NOW));
      else book(() => STORE.clearFingerprint(id));
      const keep = CFG.keepReleased;
      const takenBack = CFG.closeUnchanged
        ? "an eval, upload or hold in it first cancels this, though after an eval or upload that leaves the page as it is now it still closes once unused that long"
        : "an eval, upload or hold in it first cancels this";
      console.log(
        `${id}\treleased: closes once unused for ${tabs.fmtAge(after)}, or sooner once this session has released ${keep} newer tab${keep === 1 ? "" : "s"}; ${takenBack}`,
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
    // Only ask the browser which tabs are showing when there is a record to
    // act on: most sweeps find nothing to do.
    const active = recs.size ? await activePages(list) : new Set();
    // Written before planning; the plan holds these tabs by their address anyway.
    if (!dry) noteConversations(recs, pages);
    const plan = tabs.sweepPlan({ recs, pages, owners: STORE.owners(), now: NOW, cfg: CFG, globs: GLOBS, signIn: SIGNIN, active });
    if (!dry) for (const id of plan.drop) STORE.drop(id);
    let closed = 0;
    let would = 0;
    let unchangedKept = 0;
    for (const c of plan.close) {
      // A tab offered because its page is as it was at its release closes only
      // once the page has been read again and still matches. With the rule
      // off, a sweep that prints says what it would do, and one that does not
      // print reads nothing.
      if (c.unchanged && (dry || !CFG.closeUnchanged)) {
        if (!print) continue;
        const now = await pageFingerprint(c.id);
        const verdict =
          now !== c.unchanged
            ? `would keep: ${now ? "the page has changed since its release" : "its page could not be read"}`
            : CFG.closeUnchanged
              ? "would close"
              : "would close with WSL_CDP_TAB_CLOSE_UNCHANGED=1";
        if (now === c.unchanged && !CFG.closeUnchanged) unchangedKept += 1;
        if (now === c.unchanged && CFG.closeUnchanged) would += 1;
        console.log([verdict, c.id, c.reason, c.page.url].join("\t"));
        continue;
      }
      if (dry) {
        would += 1;
        console.log(["would close", c.id, c.reason, c.page.url].join("\t"));
        continue;
      }
      // Take the tab, then look again: it may have been used, driven, held or
      // had its release taken back since the records were read, or an `open`
      // may be reloading it now.
      if (!STORE.claim(c.id, NOW)) continue;
      try {
        const unchanged = () => {
          const cur = STORE.get(c.id);
          return (
            Boolean(cur) &&
            cur.used === c.rec.used &&
            cur.driven === c.rec.driven &&
            cur.held === c.rec.held &&
            cur.released === c.rec.released &&
            (cur.fingerprint?.sha256 ?? null) === (c.rec.fingerprint?.sha256 ?? null)
          );
        };
        if (!unchanged()) continue;
        // The page itself, read now: anything on it that was not there at the
        // release keeps the tab, and so does a page that cannot be read. A
        // drive that lands during the read moves the record, which the second
        // look catches.
        if (c.unchanged) {
          const now = await pageFingerprint(c.id);
          if (now !== c.unchanged) {
            if (print) console.log(["kept", c.id, now ? "the page has changed since its release" : "its page could not be read", c.page.url].join("\t"));
            continue;
          }
          if (!unchanged()) continue;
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
        STORE.drop(c.id);
        book(() => bury(c.id, { id: c.id, url: c.rec.url, reason: c.reason }));
        book(() => STORE.log(tabs.logLine("closed", { id: c.id, owner: c.rec.owner, reason: c.reason, url: c.page.url, title: c.page.title })));
        if (print) console.log(["closed", c.id, c.reason, c.page.url].join("\t"));
      } finally {
        STORE.release(c.id);
      }
    }
    book(pruneBuried);
    if (print) {
      const recorded = recs.size - plan.drop.length;
      const left = recorded - (dry ? would : closed);
      const unrecorded = pages.size - recorded;
      console.error(
        `wsl-cdp: ${dry ? `would close ${would}` : `closed ${closed}`} of ${recorded} recorded tab${recorded === 1 ? "" : "s"}; ` +
          `${left} recorded and ${unrecorded} unrecorded tab${unrecorded === 1 ? "" : "s"} ${dry ? "would stay" : "stay"} open`,
      );
      if (unchangedKept) {
        console.error(
          `wsl-cdp: ${unchangedKept} held tab${unchangedKept === 1 ? " shows" : "s show"} exactly what ${unchangedKept === 1 ? "it" : "they"} showed when released, and a drive since took the release back. WSL_CDP_TAB_CLOSE_UNCHANGED=1 lets the sweep close such tabs`,
        );
      }
      if (plan.kept.heldGone) {
        console.error(
          `wsl-cdp: ${plan.kept.heldGone} of the held tabs belong to sessions that are gone. Only a release lets the sweep close a held tab: list them with wsl-cdp tabs --long`,
        );
      }
    }
  } else {
    console.error("usage: wsl-cdp <eval|text|screenshot|upload|open|read|tabs|hold|release|gc> ...");
    process.exit(2);
  }
  process.exit(0);
} catch (e) {
  console.error(`wsl-cdp: ${e.message}`);
  process.exit(1);
}
