// click, type and key against a real browser, through the wsl-cdp CLI itself.
//
// drive.test.mjs checks the CDP calls the driver sends, against a fake that
// answers with canned values. That cannot show that the functions the driver
// runs inside the page parse and behave, that the click lands where it aims,
// or that the CLI hands its arguments to the driver unchanged. This test starts
// a throwaway headless Chrome (scratch profile, free port, a page made here)
// and drives it with the real CLI, so all of that runs for real.
//
// It starts no Windows browser and never touches a real one. It skips when no
// Chrome or Chromium is installed; set WSL_CDP_TEST_CHROME to a binary to pick
// one. GitHub's ubuntu-24.04 image has Google Chrome.
import { test, before, after } from "node:test";
import assert from "node:assert";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const CLI = new URL("../wsl-cdp", import.meta.url).pathname;

function findChrome() {
  if (process.env.WSL_CDP_TEST_CHROME) return process.env.WSL_CDP_TEST_CHROME;
  for (const name of ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]) {
    for (const dir of (process.env.PATH || "").split(":")) {
      const p = path.join(dir, name);
      // A snap build cannot read a profile under /tmp, so it is passed over.
      if (dir.startsWith("/snap/")) continue;
      try {
        fs.accessSync(p, fs.constants.X_OK);
        return p;
      } catch {
        // not here
      }
    }
  }
  return null;
}

const CHROME = findChrome();
// On CI a missing browser is a failure, not a quiet skip (GitHub's ubuntu image has Chrome).
const IN_CI = !!process.env.GITHUB_ACTIONS;
const skip = CHROME || IN_CI ? false : "no Chrome or Chromium found (set WSL_CDP_TEST_CHROME to run this test)";

const PAGE = `<!doctype html><meta charset="utf-8"><title>wsl-cdp input e2e</title>
<style>body{margin:8px;font:16px sans-serif} input,button,textarea{margin:4px}</style>
<form id="f">
  <label id="lb">Size <input type="radio" name="size" id="rb" value="b"></label>
  <input id="name" value="pre">
  <input id="mail" type="email" value="a@example.com">
  <input id="agree" type="checkbox">
  <input id="ro" readonly value="fixed">
  <input id="cap" maxlength="3">
  <button id="go" type="submit">Go</button>
</form>
<input id="bounce" onfocus="document.getElementById('decoy').focus()"> <input id="decoy">
<input id="up" value="abc" oninput="this.value = this.value.toUpperCase()"> <input id="lock" oninput="this.value = ''">
<div id="wrap" style="padding:10px;width:300px"><div id="ce" contenteditable="true" style="min-height:24px">secret draft</div></div>
<div style="position:relative;display:inline-block"><button id="covered">covered</button><div id="overlay" style="position:absolute;inset:0"></div></div>
<button id="hidden" style="display:none">hidden</button>
<div style="height:1500px"></div>
<textarea id="far"></textarea>
<script>
window.__ev = [];
window.__submits = 0;
for (const t of ["pointerdown", "mousedown", "mouseup", "click", "keydown", "keypress", "keyup", "beforeinput", "input", "change"])
  document.addEventListener(t, (e) => __ev.push(t + ":" + (e.target.id || e.target.nodeName) + ":" + e.isTrusted), true);
document.getElementById("f").addEventListener("submit", (e) => { e.preventDefault(); __submits += 1; });
</script>`;

let browser;
let profile;
let state;
let env;
let tab;

function cli(...args) {
  const r = spawnSync(CLI, args, { env, encoding: "utf8", timeout: 60000 });
  return { code: r.status, out: r.stdout || "", err: r.stderr || "" };
}
function ev(js) {
  const r = cli("eval", js, tab);
  assert.strictEqual(r.code, 0, `eval ${js}: ${r.err}`);
  return JSON.parse(r.out);
}
const events = () => ev("__ev");
const clear = () => ev("__ev.length = 0");
const value = (id) => ev(`document.getElementById(${JSON.stringify(id)}).value`);

async function waitFor(fn, ms, what) {
  const end = Date.now() + ms;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 100));
  }
}

before(async () => {
  if (!CHROME && IN_CI) throw new Error("::error::no Chrome or Chromium on this CI runner; the real-browser input test may not skip in CI");
  if (!CHROME) return;
  profile = fs.mkdtempSync(path.join(os.tmpdir(), "wslcdp-e2e-profile-"));
  state = fs.mkdtempSync(path.join(os.tmpdir(), "wslcdp-e2e-state-"));
  browser = spawn(
    CHROME,
    [
      "--headless=new",
      "--remote-debugging-port=0",
      `--user-data-dir=${profile}`,
      "--window-size=1000,800",
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-gpu",
      // A throwaway profile on a page made here; CI runners may lack the
      // user namespaces Chrome's sandbox needs.
      "--no-sandbox",
      "--disable-extensions",
      "--disable-background-networking",
      "--disable-sync",
      "--mute-audio",
      "about:blank",
    ],
    { stdio: ["ignore", "ignore", "pipe"] },
  );
  let log = "";
  browser.stderr.on("data", (d) => (log = (log + d).slice(-4000)));
  const portFile = path.join(profile, "DevToolsActivePort");
  const port = await waitFor(() => {
    try {
      return fs.readFileSync(portFile, "utf8").split("\n")[0].trim() || null;
    } catch {
      return null;
    }
  }, 30000, `Chrome's DevToolsActivePort (${CHROME}); its stderr: ${log}`);
  env = { ...process.env, WSL_CDP_PORT: port, WSL_CDP_STATE: state, WSL_CDP_OWNER: "input-e2e" };
  const opened = cli("open", "--new", "data:text/html;charset=utf-8," + encodeURIComponent(PAGE));
  assert.strictEqual(opened.code, 0, opened.err);
  tab = opened.out.split("\t")[0].trim();
  assert.match(tab, /^[A-F0-9]{32}$/, `open printed a tab id: ${opened.out}`);
  await waitFor(() => cli("eval", "document.readyState", tab).out.trim() === '"complete"', 15000, "the page to load");
});

after(() => {
  if (browser) browser.kill("SIGKILL");
  // The killed browser may still be writing for a moment.
  for (const d of [profile, state]) if (d) fs.rmSync(d, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
});

test("click: a radio inside a label is checked, by trusted events only", { skip }, () => {
  clear();
  const r = cli("click", "#rb", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.match(r.out, /^clicked input#rb\[name=size\]\[type=radio\] "Size" at \(\d+,\d+\) in tab [A-F0-9]{32}/);
  assert.strictEqual(ev("document.getElementById('rb').checked"), true);
  const evs = events();
  assert.ok(evs.includes("click:rb:true"), evs.join(" "));
  assert.deepStrictEqual(evs.filter((e) => !e.endsWith(":true")), [], "every event is trusted");
});

test("type: appends after what the field holds, and the report never quotes it", { skip }, () => {
  clear();
  const r = cli("type", "#name", "XY", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("name"), "preXY");
  assert.match(r.out, /typed 2 chars into input#name at .*, after the 3 chars it held; it now holds 5/);
  assert.doesNotMatch(r.out + r.err, /pre/);
  const evs = events();
  assert.ok(evs.includes("input:name:true"), evs.join(" "));
  assert.deepStrictEqual(evs.filter((e) => !e.endsWith(":true")), []);
});

test("type --replace: replaces an email field's contents; '' empties a field", { skip }, () => {
  let r = cli("type", "--replace", "#mail", "z@example.org", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("mail"), "z@example.org");
  assert.match(r.out, /replacing the 13 chars it held; it now holds 13/);
  r = cli("type", "--replace", "#name", "", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("name"), "");
});

test("type: counts characters, not UTF-16 units", { skip }, () => {
  const r = cli("type", "--replace", "#name", "😀x", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("name"), "😀x");
  assert.match(r.out, /typed 2 chars into .*; it now holds 2/);
});

test("type and click on a wrapper around a draft: text goes in, the draft is never printed", { skip }, () => {
  let r = cli("type", "#wrap", " more", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(ev("document.getElementById('ce').innerText"), "secret draft more");
  assert.doesNotMatch(r.out + r.err, /secret|draft/);
  r = cli("click", "#wrap", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.match(r.out, /^clicked div#wrap at /);
  assert.doesNotMatch(r.out + r.err, /secret|draft/);
});

test("key: Enter submits the form, Shift+Tab moves focus back", { skip }, () => {
  let r = cli("type", "#name", "n", tab);
  assert.strictEqual(r.code, 0, r.err);
  clear();
  r = cli("key", "Enter", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.match(r.out, /pressed Enter in tab .* with focus on input#name/);
  assert.strictEqual(ev("__submits"), 1);
  assert.ok(events().includes("keydown:name:true"));
  r = cli("key", "Shift+Tab", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(ev("document.activeElement.id"), "rb");
});

test("type: dropped or cut text is reported, never passed off as typed", { skip }, () => {
  const r = cli("type", "#cap", "abcdef", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("cap"), "abc");
  assert.match(r.out, /typed 6 chars into input#cap.*; it now holds 3/);
  assert.match(r.err, /does not end with the text typed/);
});

test("type: text a page reformats is a warning; text it throws away is a failure", { skip }, () => {
  let r = cli("type", "--replace", "#up", "xyz", tab);
  assert.strictEqual(r.code, 0, `an uppercase mask kept the text, in its own form: ${r.err}`);
  assert.strictEqual(value("up"), "XYZ");
  assert.match(r.err, /does not hold exactly the text typed/);
  r = cli("type", "#lock", "gone", tab);
  assert.strictEqual(r.code, 1, r.out);
  assert.match(r.err, /the text did not go into input#lock: it still holds 0 chars/);
  assert.strictEqual(value("lock"), "");
});

test("type: a textarea below the fold is scrolled to and filled", { skip }, () => {
  const r = cli("type", "#far", "down", tab);
  assert.strictEqual(r.code, 0, r.err);
  assert.strictEqual(value("far"), "down");
});

// Planted negative: a field that hands focus elsewhere as soon as it gets it.
// The click went in, so the page saw it; no text may follow it anywhere.
test("type: focus that moved off the field after the click types nothing", { skip }, () => {
  clear();
  const r = cli("type", "#bounce", "secret", tab);
  assert.strictEqual(r.code, 1, r.out);
  assert.match(r.err, /clicking #bounce \(input#bounce\) did not put focus on it \(focus is on input#decoy\); nothing was typed/);
  assert.strictEqual(value("decoy"), "");
  assert.strictEqual(value("bounce"), "");
  assert.deepStrictEqual(events().filter((e) => /^(keydown|keypress|beforeinput|input):/.test(e)), [], "no key or text event");
});

// Planted negatives: each is refused, and the page sees no event at all.
test("refused: a checkbox, a read-only field, a covered or hidden button, no tab id", { skip }, () => {
  const before = { agree: ev("document.getElementById('agree').checked"), ro: value("ro"), submits: ev("__submits") };
  clear();
  const cases = [
    [["type", "#agree", "hello", tab], 1, /#agree \(input#agree\[type=checkbox\]\) is a checkbox input, not a text field; nothing was sent/],
    [["type", "#ro", "x", tab], 1, /#ro \(input#ro\) is read-only; nothing was sent/],
    [["click", "#covered", tab], 1, /is covered at \(\d+,\d+\) by div#overlay.*nothing was sent/],
    [["type", "#covered", "x", tab], 1, /is covered at/],
    [["click", "#hidden", tab], 1, /has no visible box/],
    [["click", "#nope", tab], 1, /no element matches selector: #nope/],
    [["key", "Hyper+Enter", tab], 2, /unknown modifier/],
    [["click", "#go"], 2, /the tab id is required/],
  ];
  for (const [args, code, why] of cases) {
    const r = cli(...args);
    assert.strictEqual(r.code, code, `${args.join(" ")}: ${r.out} ${r.err}`);
    assert.match(r.err, why, args.join(" "));
  }
  assert.deepStrictEqual(events(), [], "the page saw no event from any refused call");
  assert.deepStrictEqual(
    { agree: ev("document.getElementById('agree').checked"), ro: value("ro"), submits: ev("__submits") },
    before,
  );
});

// hov-stack#1387 in a real browser: with no tab id, a session's call stays in
// its own tab after another session opens a newer one; a session with no tab
// of its own is refused; and so is a shell with no session identity
// (hov-stack#1432), before its script reaches any tab.
test("no tab id: a session's call stays in its own tab when another session opens a newer one", { skip }, async () => {
  const as = (owner, ...args) => {
    const e = { ...env };
    for (const k of ["CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "WSL_CDP_OWNER", "WSL_CDP_OWNER_PID"]) delete e[k];
    if (owner) e.WSL_CDP_OWNER = owner;
    const r = spawnSync(CLI, args, { env: e, encoding: "utf8", timeout: 60000 });
    return { code: r.status, out: r.stdout || "", err: r.stderr || "" };
  };
  const openAs = (owner, title) => {
    const r = as(owner, "open", "--new", "data:text/html;charset=utf-8," + encodeURIComponent(`<title>${title}</title>`));
    assert.strictEqual(r.code, 0, r.err);
    return r.out.split("\t")[0].trim();
  };
  const titleIn = (owner, id) => as(owner, "eval", "document.title", id).out.trim();
  const mine = openAs("input-e2e", "mark-a");
  const theirs = openAs("input-e2e-other", "mark-b");
  try {
    await waitFor(() => titleIn("input-e2e", mine) === '"mark-a"', 15000, "the session's own tab to load");
    await waitFor(() => titleIn("input-e2e-other", theirs) === '"mark-b"', 15000, "the other session's tab to load");
    const a = as("input-e2e", "eval", "document.title");
    assert.strictEqual(a.code, 0, a.err);
    assert.strictEqual(a.out.trim(), '"mark-a"', "its own newest tab, not the newer one another session opened");
    const b = as("input-e2e-other", "eval", "document.title");
    assert.strictEqual(b.out.trim(), '"mark-b"', b.err);
    const none = as("input-e2e-none", "text");
    assert.strictEqual(none.code, 2, none.out + none.err);
    assert.match(none.err, /no tab id given, and this session has no tab of its own open/);
    const anon = as(null, "eval", "document.title = 'touched'");
    assert.strictEqual(anon.code, 2, anon.out + anon.err);
    assert.match(anon.err, /no tab id given, and this caller has no session identity to find a tab of its own by/);
    assert.strictEqual(titleIn("input-e2e", mine), '"mark-a"', "the script ran in no tab");
    assert.strictEqual(titleIn("input-e2e-other", theirs), '"mark-b"', "the script ran in no tab");
  } finally {
    as("input-e2e", "close", mine);
    as("input-e2e-other", "close", theirs);
  }
});
