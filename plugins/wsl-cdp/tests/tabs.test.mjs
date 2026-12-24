// Tab ownership: the rules (wsl-cdp-tabs.mjs, called directly) and the driver's
// tab verbs (wsl-cdp-drive.mjs, run as a process against tests/fake-browser.mjs).
//
// Every run sets its own owner, state directory and clock. The developer's
// shell has an agent session id in it and CI has none, so a test that leaned
// on the ambient environment would pass in one place and prove nothing in the
// other. The automatic sweep is off except in the one test that is about it:
// it runs detached, so it would race every tab count here.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as tabs from "../wsl-cdp-tabs.mjs";
import { startBrowser } from "./fake-browser.mjs";

// The rules called directly read the session registry too: point it nowhere.
process.env.WSL_CDP_SESSIONS_DIR = "";
const DRIVE = fileURLToPath(new URL("../wsl-cdp-drive.mjs", import.meta.url));
const CLI = fileURLToPath(new URL("../wsl-cdp", import.meta.url));
const FIXTURE = fileURLToPath(new URL("./fixtures/replay-session.json", import.meta.url));
const T0 = 1_800_000_000;
const U = "https://site.example/board";
const HELD = "https://chat.example/?temporary-chat=true";
// Where ChatGPT sent agent tabs opened on a temporary chat, 2026-12-05: the
// held address survives only URL-encoded, so no hold pattern matches it.
const SIGNIN = "https://chatgpt.com/auth/login?next=%2F%3Ftemporary-chat%3Dtrue%26mweb_fallback%3D1";
const CONV = "https://chatgpt.com/c/6b13-test?temporary-chat=true";

function scratch(t) {
  const dir = mkdtempSync(join(tmpdir(), "wslcdp-tabs-"));
  // A detached sweep may still be writing here. rmSync's own retries only remove
  // the folder again, never a file that came late, so start over instead.
  t.after(async () => {
    for (let tries = 0; ; tries++) {
      try { return rmSync(dir, { recursive: true, force: true }); }
      catch (e) { if (tries === 50) throw e; await sleep(100); }
    }
  });
  return dir;
}

// Run the driver, or with `bin` the bash CLI in front of it. `owner: null` is
// a caller with no session identity.
function drive(args, { port, state, owner = "sess-a", pid = process.pid, now = T0, env = {}, bin = null }) {
  // Tab settings a machine exports for every session (WSL_CDP_TAB_SAVE_IDLE
  // turns on the idle save) are left behind, and no session registry is read.
  const ambient = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("WSL_CDP_TAB_")));
  const e = { ...ambient, WSL_CDP_SESSIONS_DIR: "", WSL_CDP_PORT: String(port), WSL_CDP_STATE: state, WSL_CDP_TAB_NOW: String(now), WSL_CDP_TAB_SWEEP: "0", ...env };
  for (const k of ["CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "WSL_CDP_OWNER", "WSL_CDP_OWNER_PID"]) delete e[k];
  if (owner) {
    e.WSL_CDP_OWNER = owner;
    e.WSL_CDP_OWNER_PID = String(pid);
  }
  for (const [k, v] of Object.entries(env)) {
    if (v === undefined) delete e[k];
    else e[k] = v;
  }
  const p = bin ? spawn(bin, args, { env: e }) : spawn("node", [DRIVE, ...args], { env: e });
  const started = Date.now();
  const done = new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    p.stdout.on("data", (d) => (stdout += d));
    p.stderr.on("data", (d) => (stderr += d));
    p.on("close", (code) => resolve({ code, stdout, stderr, ms: Date.now() - started }));
  });
  // The process rides along, for the tests that stop one part-way.
  done.child = p;
  return done;
}
const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
// Has the promise settled yet? For "this call is still waiting".
const settled = (p) => Promise.race([p.then(() => true), sleep(0).then(() => false)]);
async function until(what, cond, ms = 5000) {
  const end = Date.now() + ms;
  while (!cond()) {
    assert.ok(Date.now() < end, `timed out waiting for ${what}`);
    await sleep(20);
  }
}
// What a scripted caller does with `open`: stderr thrown away, the last
// stdout line's first field is the tab id.
const idOf = (r) => r.stdout.trimEnd().split("\n").pop().split("\t")[0];

async function rig(t, opts) {
  const b = await startBrowser(opts);
  t.after(() => b.close());
  const state = scratch(t);
  return { b, state, at: (now, extra = {}) => ({ port: b.port, state, now, ...extra }) };
}

const cfg = tabs.config({});
const globs = tabs.holdGlobs({});
const rec = (id, o = {}) => ({ id, owner: "sess-a", url: U, opened: T0, used: T0, read: false, driven: false, held: false, ephemeral: false, landed: null, ...o });
const page = (id, url = U) => [id, { id, url, title: "" }];
const plan = (recs, pages, o = {}) =>
  tabs.sweepPlan({ recs: new Map(recs.map((r) => [r.id, r])), pages: new Map(pages), owners: new Map(), now: T0 + 86400 * 3, cfg, globs, alive: () => true, ...o });
const closes = (p) => p.close.map((c) => c.id).sort();

test("reuse: only an own tab that was read, never driven, and still shows the page", () => {
  const pick = (r, o = {}) =>
    tabs.pickReuse({ recs: new Map([[r.id, r]]), pages: new Map([page(r.id, o.pageUrl || U)]), owner: "sess-a", url: o.url || U, now: T0 + 600, cfg: o.cfg || cfg, globs });
  assert.equal(pick(rec("A", { read: true })).id, "A");
  assert.equal(pick(rec("A")), null, "opened but never read through the CLI: something else may be driving it");
  assert.equal(pick(rec("A", { read: true, driven: true })), null, "driven");
  assert.equal(pick(rec("A", { read: true, held: true })), null, "held");
  assert.equal(pick(rec("A", { read: true, ephemeral: true })), null, "a read's own tab");
  assert.equal(pick(rec("A", { read: true, owner: "sess-b" })), null, "another session's");
  assert.equal(pick(rec("A", { read: true }), { pageUrl: "https://site.example/elsewhere" }), null, "navigated away");
  assert.equal(pick(rec("A", { read: true }), { url: "https://site.example/other" }), null, "a different address");
  assert.equal(pick(rec("A", { read: true, used: T0 + 600 - cfg.reuseFloor + 1 })), null, "used a moment ago");
  assert.equal(pick(rec("A", { read: true }), { cfg: { ...cfg, reuse: false } }), null, "reuse switched off");
  assert.equal(pick(rec("A", { read: true, url: HELD }), { url: HELD, pageUrl: HELD }), null, "a held address");
  assert.equal(pick(rec("A", { read: true, landed: "https://site.example/login" }), { pageUrl: "https://site.example/login" }).id, "A", "a redirect on the way in still counts");
});

test("reuse: the most recently used of several wins", () => {
  const recs = new Map([rec("A", { read: true, used: T0 }), rec("B", { read: true, used: T0 + 100 })].map((r) => [r.id, r]));
  const got = tabs.pickReuse({ recs, pages: new Map([page("A"), page("B")]), owner: "sess-a", url: U, now: T0 + 600, cfg, globs });
  assert.equal(got.id, "B");
});

test("default tab: the caller's newest open tab, never another session's, a person's or a read's own", () => {
  const recs = new Map(
    [
      rec("A1", { opened: T0 }),
      rec("A2", { opened: T0 + 60 }),
      rec("B1", { owner: "sess-b", opened: T0 + 120 }),
      rec("R1", { opened: T0 + 180, ephemeral: true }),
      rec("GONE", { opened: T0 + 240 }),
    ].map((r) => [r.id, r]),
  );
  // In /json/list order, newest first: a read's tab, another session's, a
  // person's with no record, then the caller's two. GONE has closed.
  const pages = ["R1", "B1", "P1", "A1", "A2"].map((id) => ({ id, url: U }));
  const pick = tabs.pickDefault({ recs, pages, owner: "sess-a" });
  assert.equal(pick.page.id, "A2", "opened last, though listed after A1");
  assert.equal(pick.count, 2);
  assert.equal(tabs.pickDefault({ recs, pages, owner: "sess-c" }), null, "no tab of its own");
  assert.equal(tabs.pickDefault({ recs, pages: pages.filter((p) => !p.id.startsWith("A")), owner: "sess-a" }), null, "only closed tabs of its own");
  const tie = new Map([rec("X", { opened: T0 }), rec("Y", { opened: T0 })].map((r) => [r.id, r]));
  assert.equal(tabs.pickDefault({ recs: tie, pages: [{ id: "Y" }, { id: "X" }], owner: "sess-a" }).page.id, "Y", "a tie goes to the one listed first");
});

test("sweep: a tab that was only read is closed once it has sat for half an hour", () => {
  const other = page("Z", "https://person.example/");
  assert.deepEqual(closes(plan([rec("A", { read: true, used: T0 })], [page("A"), other], { now: T0 + cfg.idleRead })), ["A"]);
  assert.deepEqual(closes(plan([rec("A", { read: true, used: T0 })], [page("A"), other], { now: T0 + cfg.idleRead - 1 })), []);
});

test("sweep: a driven tab is not closed for sitting idle", () => {
  // Driven, still on the page it was opened on, idle far past half an hour,
  // and its session never opened that address again: it stays.
  const p = plan([rec("A", { driven: true })], [page("A"), page("Z")], { now: T0 + 12 * 3600 });
  assert.deepEqual(closes(p), []);
});

test("sweep: a driven tab its session has since replaced is closed", () => {
  const recs = [rec("A", { driven: true, opened: T0, used: T0 + 60 }), rec("B", { driven: true, opened: T0 + 7200, used: T0 + 7300 })];
  const p = plan(recs, [page("A"), page("B"), page("Z")], { now: T0 + 7300 + 60 });
  assert.deepEqual(closes(p), ["A"], "the older one, unused for half an hour; the newer one stays");
  assert.match(p.close[0].reason, /opened this address again/);
});

test("sweep: a replaced tab that has navigated away, or was never used, stays", () => {
  const newer = rec("B", { driven: true, opened: T0 + 7200, used: T0 + 7300 });
  const away = plan([rec("A", { driven: true }), newer], [page("A", "https://site.example/result/41"), page("B"), page("Z")], { now: T0 + 7400 });
  assert.deepEqual(closes(away), [], "it went somewhere: that page is not the one at the opened address");
  const unused = plan([rec("A"), newer], [page("A"), page("B"), page("Z")], { now: T0 + 7400 });
  assert.deepEqual(closes(unused), [], "never read or driven through the CLI: something else may be using it");
});

test("sweep: held tabs are never offered, whoever owns them and however old", () => {
  const recs = [rec("A", { read: true, held: true }), rec("B", { read: true, url: HELD }), rec("C", { driven: true })];
  const pages = [page("A"), page("B", HELD), page("C", HELD), page("Z")];
  const p = plan(recs, pages, { now: T0 + 86400 * 400, alive: () => false });
  assert.deepEqual(closes(p), []);
  assert.equal(p.kept.held, 3);
  assert.equal(p.kept.heldGone, 3, "counted, so a person can be told they exist");
});

test("sweep: a released held tab goes once unused for its window, and not a second before", () => {
  const W = 3 * 3600;
  const recs = [
    rec("A", { driven: true, url: HELD, held: true, released: W }),
    rec("B", { driven: true, url: HELD, held: true, released: 60 }),
    rec("C", { driven: true, url: HELD, held: true }),
  ];
  const pages = [page("A", HELD), page("B", HELD), page("C", HELD), page("Z")];
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + W - 1 })), ["B"], "each tab keeps its own window");
  const p = plan(recs, pages, { now: T0 + W });
  assert.deepEqual(closes(p), ["A", "B"]);
  assert.match(p.close.find((c) => c.id === "A").reason, /^released, unused for 3h$/);
  assert.equal(p.kept.held, 1, "a released tab is not counted as kept");
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 86400 * 400, alive: () => false })), ["A", "B"], "the unreleased one stays however old");
});

test("sweep: a released tab still keeps the window guards, and a released page that is not held can go earlier", () => {
  const recs = [rec("A", { url: HELD, held: true, released: 60 }), rec("B", { read: true, released: 86400 * 7 })];
  assert.deepEqual(closes(plan(recs, [page("A", HELD), page("B"), page("Z")], { now: T0 + 3600, active: new Set(["A"]) })), ["B"], "A is showing in a window; B was only read and sat 30 minutes");
  assert.deepEqual(closes(plan([recs[0]], [page("A", HELD)], { now: T0 + 3600 })), [], "nor is the browser's last tab closed");
});

test("held: a flag always holds, a pattern holds by page or opened address, never on a sign-in page", () => {
  assert.equal(tabs.isHeld(rec("A", { url: HELD }), { url: HELD }, globs), true, "a start page");
  assert.equal(tabs.isHeld(rec("A", { url: U }), { url: CONV }, globs), true, "navigated into a temporary chat");
  assert.equal(tabs.isHeld(rec("A", { url: HELD }), { url: "https://chat.example/c/1" }, globs), true, "opened on a held address, now elsewhere");
  assert.equal(tabs.isHeld(rec("A", { url: HELD }), { url: SIGNIN }, globs), false, "sent to sign in: nothing it was opened for is there");
  assert.equal(tabs.isHeld(rec("A", { url: HELD, held: true }), { url: SIGNIN }, globs), true, "held by hand, or by a conversation seen earlier");
  assert.equal(tabs.isHeld(rec("A"), { url: U }, globs), false);
  const lasting = tabs.lastingHoldGlobs({});
  assert.ok(tabs.matchesHold(CONV, lasting), "a conversation leaves a lasting hold");
  assert.ok(!tabs.matchesHold("https://chatgpt.com/?temporary-chat=true&model=pro", lasting), "a start page does not");
  assert.ok(tabs.matchesHold("https://bank.example/x", tabs.lastingHoldGlobs({ WSL_CDP_TAB_HOLD: "https://bank.example/*" })), "added patterns stay lasting");
  const signIn = tabs.signInGlobs({ WSL_CDP_TAB_SIGNIN: "https://id.example/*" });
  assert.ok(tabs.matchesHold(SIGNIN, signIn) && tabs.matchesHold("https://id.example/login", signIn));
  assert.ok(!tabs.matchesHold("https://evil.example/?u=https://chatgpt.com/auth/x", signIn), "anchored on scheme and host");
});

test("sweep: a tab sent to a sign-in page goes after ten minutes, unless held by a flag or showing", () => {
  const recs = [
    rec("A", { url: HELD, driven: true }),
    rec("B", { url: HELD, driven: true, held: true }),
    rec("C", { url: U, read: true }),
    rec("D", { url: HELD, driven: true }),
  ];
  const pages = [page("A", SIGNIN), page("B", SIGNIN), page("C", SIGNIN), page("D", SIGNIN), page("Z")];
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + cfg.idleSignIn - 1 })), []);
  const p = plan(recs, pages, { now: T0 + cfg.idleSignIn, active: new Set(["D"]) });
  assert.deepEqual(closes(p), ["A", "C"]);
  assert.match(p.close[0].reason, /^on a sign-in page, unused for 10m$/);
  assert.ok(p.close.every((c) => c.signIn), "marked, so the sweep looks at the page again before closing it");
  assert.equal(p.kept.held, 1, "B");
});

test("sweep: any close of a tab on a sign-in page asks for the page to be looked at again", () => {
  // With the sign-in wait set longer than a day, the day's idle limit picks the
  // tab instead; it was only closable because no pattern holds a sign-in page.
  const recs = [rec("A", { url: HELD, driven: true }), rec("E", { url: HELD, ephemeral: true }), rec("R", { url: U, read: true })];
  const p = plan(recs, [page("A", SIGNIN), page("E", SIGNIN), page("R"), page("Z")], { now: T0 + cfg.idleMax, cfg: { ...cfg, idleSignIn: 2 * 86400 } });
  assert.deepEqual(closes(p), ["A", "E", "R"]);
  assert.deepEqual(p.close.filter((c) => c.signIn).map((c) => c.id).sort(), ["A", "E"]);
  assert.match(p.close.find((c) => c.id === "A").reason, /^unused for /);
});

test("held: a recorded conversation without its lasting flag is found, so whoever sees it can write one", () => {
  const recs = new Map(
    [
      rec("A", { url: HELD, driven: true }),
      rec("B", { url: HELD, driven: true, held: true }),
      rec("C", { url: HELD, driven: true, released: 3600 }),
      rec("D", { url: HELD, driven: true }),
      rec("E", { url: HELD, driven: true }),
    ].map((r) => [r.id, r]),
  );
  const pages = new Map([page("A", CONV), page("B", CONV), page("C", CONV), page("D", HELD)]);
  assert.deepEqual(tabs.unmarkedLasting(recs, pages, tabs.lastingHoldGlobs({})), ["A"], "not one already flagged, released, on a start page or closed");
});

test("sweep: a start page that may hold a pasted message stays, even once its session opened a newer one", () => {
  // The send was confirmed but no conversation address appeared: the chat is
  // in this tab and nowhere else.
  const recs = [rec("A", { url: HELD, driven: true, opened: T0 }), rec("B", { url: HELD, driven: true, opened: T0 + 7200, used: T0 + 7200 })];
  const p = plan(recs, [page("A", HELD), page("B", HELD), page("Z")], { now: T0 + 86400 * 30, alive: () => false });
  assert.deepEqual(closes(p), []);
  assert.equal(p.kept.held, 2);
});

test("sweep: a session keeps its two newest released tabs open; its older released tabs go", () => {
  const W = 3 * 3600;
  const r = (id, used, o = {}) => rec(id, { url: HELD, driven: true, held: true, released: W, used, opened: used, ...o });
  const recs = [r("R1", T0), r("R2", T0 + 100), r("R3", T0 + 200), r("R4", T0 + 300), r("S1", T0, { owner: "sess-b" }), r("H1", T0, { released: null })];
  const pages = [...recs.map((x) => page(x.id, HELD)), page("Z")];
  const p = plan(recs, pages, { now: T0 + 400 });
  assert.deepEqual(closes(p), ["R1", "R2"], "R3 and R4 are the newest two; another session's and an unreleased tab are not counted");
  assert.match(p.close.find((c) => c.id === "R1").reason, /^released, and its session has released 2 newer tabs since$/);
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 100 + cfg.reuseFloor - 1 })), ["R1"], "R2 was used a moment ago");
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 400, active: new Set(["R1"]) })), ["R2"], "showing in a window");
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 400, cfg: { ...cfg, keepReleased: 0 } })), ["R1", "R2", "R3", "R4", "S1"]);
  // Released pages that are not chats do not count: they cannot push a saved chat out.
  const others = [rec("N1", { url: U, read: true, released: W, used: T0 + 390 }), rec("N2", { url: HELD, driven: true, released: W, used: T0 + 395 })];
  const withOthers = plan([...recs, ...others], [...pages, page("N1"), page("N2", SIGNIN)], { now: T0 + 400 });
  assert.deepEqual(closes(withOthers), ["R1", "R2"]);
  assert.deepEqual([...tabs.surplusReleased({ recs: new Map([...recs, ...others].map((x) => [x.id, x])), pages: new Map([...pages, page("N1"), page("N2", SIGNIN)]), cfg, globs })].sort(), ["R1", "R2"]);
  assert.equal(tabs.config({ WSL_CDP_TAB_KEEP_RELEASED: "5" }).keepReleased, 5);
  assert.equal(tabs.config({ WSL_CDP_TAB_IDLE_SIGNIN: "60" }).idleSignIn, 60);
});

test("store: a release is written, read back, taken back, and dropped with the record", (t) => {
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "AB12", owner: "sess-a", url: HELD, held: true }, T0);
  assert.equal(s.get("AB12").released, null);
  s.setReleased("AB12", 3600);
  assert.equal(s.get("AB12").released, 3600);
  assert.equal(s.load().get("AB12").released, 3600);
  s.clearReleased("AB12");
  assert.equal(s.get("AB12").released, null);
  s.clearReleased("AB12"); // twice is fine
  writeFileSync(join(s.dir, "AB12.released"), "soon\n");
  assert.equal(s.get("AB12").released, null, "a marker that is not a number releases nothing");
  s.setReleased("AB12", 60);
  s.cancelRelease("AB12");
  assert.equal(s.get("AB12").released, null);
  assert.ok(existsSync(join(s.dir, "AB12.cancel")));
  s.setReleased("AB12", 60);
  s.drop("AB12");
  assert.deepEqual(readdirSync(s.dir).filter((n) => n.startsWith("AB12")), []);
});

test("store: a release restarts the clock before its marker is visible", (t) => {
  // Last used four hours ago. A sweep that saw the marker beside the old use
  // would close the tab at once, before the window it was promised.
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "AB12", owner: "sess-a", url: HELD, held: true }, T0);
  const now = T0 + 4 * 3600;
  let seen = null;
  assert.equal(s.markReleased("AB12", 3 * 3600, now, () => { seen = s.get("AB12"); }), true);
  assert.equal(seen.used, now, "the clock had restarted when the marker went up");
  assert.equal(seen.released, null);
  const after = s.get("AB12");
  assert.equal(after.released, 3 * 3600);
  assert.deepEqual(closes(plan([after], [page("AB12", HELD), page("Z")], { now: now + 60 })), []);
});

test("store: a drive or hold that begins while a release is being made withdraws it", (t) => {
  // The drive lands after the release has looked but before its marker is up:
  // the drive's removal finds nothing to remove, and only the token shows it.
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "AB12", owner: "sess-a", url: HELD, held: true }, T0);
  s.cancelRelease("AB12"); // an earlier drive: its token is already there
  assert.equal(s.markReleased("AB12", 60, T0 + 10, () => s.cancelRelease("AB12")), false);
  assert.equal(s.get("AB12").released, null, "withdrawn, so the follow-up's answer is not closed with the tab");
  assert.deepEqual(closes(plan([s.get("AB12")], [page("AB12", HELD), page("Z")], { now: T0 + 86400 * 30 })), []);
  // With nothing in between, the same release stands.
  assert.equal(s.markReleased("AB12", 60, T0 + 20), true);
  assert.equal(s.get("AB12").released, 60);
});

test("nudge: released tabs are not counted against the session", () => {
  const live = Array.from({ length: 9 }, (_, i) => rec(`H${i}`, { url: HELD, held: true, driven: true }));
  const pages = new Map(live.map((r) => page(r.id, HELD)));
  const note = (rs) => tabs.nudge({ recs: new Map(rs.map((r) => [r.id, r])), pages, owner: "sess-a", url: U, now: T0 + 60, newId: "NEW" });
  assert.match(note(live), /keeping 10 held tabs open/);
  assert.match(note(live), /wsl-cdp release ID/);
  const released = live.map((r, i) => (i < 4 ? { ...r, released: 3600 } : r));
  assert.equal(note(released), null, "five held and unreleased, plus the new one, is under the line");
});

test("nudge: start pages in flight count as held, not as tabs to close; sign-in pages count as tabs to close", () => {
  const live = Array.from({ length: 12 }, (_, i) => rec(`P${i}`, { url: HELD, driven: true }));
  const note = (url) =>
    tabs.nudge({ recs: new Map(live.map((r) => [r.id, r])), pages: new Map(live.map((r) => page(r.id, url))), owner: "sess-a", url: U, now: T0 + 60, newId: "NEW", globs });
  assert.match(note(HELD), /keeping 13 held tabs open/);
  assert.doesNotMatch(note(HELD), /wsl-cdp close P/);
  assert.match(note(SIGNIN), /now has 13 tabs open/);
  assert.match(note(SIGNIN), /wsl-cdp close P0/);
});

test("sweep: a gone session's tabs go after the grace, a live session's do not", () => {
  const recs = [rec("A", { driven: true })];
  const owners = new Map([["sess-a", { pid: 1, start: "1", at: T0 }]]);
  const at = T0 + cfg.ownerGrace;
  assert.deepEqual(closes(plan(recs, [page("A"), page("Z")], { owners, now: at, alive: () => false })), ["A"]);
  assert.deepEqual(closes(plan(recs, [page("A"), page("Z")], { owners, now: at, alive: () => true })), [], "process still there");
  assert.deepEqual(closes(plan(recs, [page("A"), page("Z")], { owners, now: at - 1, alive: () => false })), [], "inside the grace");
  const called = new Map([["sess-a", { pid: 1, start: "1", at: at - 60 }]]);
  assert.deepEqual(closes(plan(recs, [page("A"), page("Z")], { owners: called, now: at, alive: () => false })), [], "relaunched under a new process and still calling");
});

test("sweep: anything recorded and unused for a day goes; a tab with no record never does", () => {
  const p = plan([rec("A", { driven: true })], [page("A"), page("Z")], { now: T0 + cfg.idleMax });
  assert.deepEqual(closes(p), ["A"]);
  assert.ok(!closes(p).includes("Z"));
});

test("sweep: a tab showing in a window and the browser's last tab are kept", () => {
  const recs = [rec("A", { read: true, used: T0 }), rec("B", { read: true, used: T0 + 5 })];
  assert.deepEqual(closes(plan(recs, [page("A"), page("B"), page("Z")], { active: new Set(["A"]) })), ["B"]);
  assert.deepEqual(closes(plan(recs, [page("A"), page("B")])), ["A"], "every page was closable: the most recently used is kept");
});

test("sweep: a read that was killed leaves a tab the sweep closes; a record with no tab is dropped", () => {
  const recs = [rec("A", { ephemeral: true, read: true }), rec("GONE", { read: true })];
  const p = plan(recs, [page("A"), page("Z")], { now: T0 + cfg.ephemeral });
  assert.deepEqual(closes(p), ["A"]);
  assert.deepEqual(p.drop, ["GONE"]);
});

test("identity: none without a session, and a script may name its own", () => {
  assert.equal(tabs.identity({}), null);
  assert.equal(tabs.identity({ CLAUDE_CODE_SESSION_ID: "abc-123" }).owner, "abc-123");
  assert.equal(tabs.identity({ CLAUDE_CODE_SESSION_ID: "abc-123", WSL_CDP_OWNER: "consult-7" }).owner, "consult-7");
  assert.equal(tabs.identity({ WSL_CDP_OWNER: "../etc" }), null, "an owner is a file name: nothing that could leave the directory");
  const me = tabs.identity({ WSL_CDP_OWNER: "x", WSL_CDP_OWNER_PID: String(process.pid) });
  assert.ok(tabs.ownerAlive(me));
  assert.ok(!tabs.ownerAlive({ pid: process.pid, start: "1" }), "same process id, different process");
});

test("hold patterns: temporary chats are built in, and more can be added", () => {
  assert.ok(tabs.matchesHold(HELD, tabs.holdGlobs({})));
  assert.ok(!tabs.matchesHold(U, tabs.holdGlobs({})));
  const g = tabs.holdGlobs({ WSL_CDP_TAB_HOLD: "https://bank.example/* *draft=1*" });
  assert.ok(tabs.matchesHold("https://bank.example/pay", g));
  assert.ok(tabs.matchesHold("https://site.example/x?draft=1", g));
  assert.ok(tabs.matchesHold(HELD, g), "the built-in pattern cannot be switched off");
  assert.ok(!tabs.matchesHold("https://site.example/a.b", tabs.holdGlobs({ WSL_CDP_TAB_HOLD: "https://site.example/a?b" })), "only * is a wildcard");
});

test("store: a flag can only appear, and a claim is exclusive", (t) => {
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "AB12", owner: "sess-a", url: U }, T0);
  s.mark("AB12", "driven", T0 + 1);
  s.mark("AB12", "read", T0 + 2);
  s.used("AB12", T0 + 3);
  const r = s.get("AB12");
  assert.equal(r.driven, true, "a later read cannot undo it");
  assert.equal(r.read, true);
  assert.equal(r.used, T0 + 3);
  assert.equal(s.load().get("AB12").driven, true);
  assert.equal(s.claim("AB12", T0), true);
  assert.equal(s.claim("AB12", T0 + 5), false, "taken");
  assert.equal(s.claim("AB12", T0 + 61), true, "no claim holds for more than a minute");
  s.release("AB12");
  s.drop("AB12");
  assert.equal(s.get("AB12"), null);
  assert.deepEqual(readdirSync(s.dir).filter((n) => n.startsWith("AB12")), []);
  assert.throws(() => s.create({ id: "../x", owner: "a", url: U }, T0));
});

test("store: a claim names its holder, and stops holding when that process is gone", (t) => {
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "AB12", owner: "sess-a", url: U }, T0);
  const path = join(s.dir, "AB12.claim");
  const me = `${process.pid} ${tabs.procStart(process.pid)}\n`;
  const dead = "999999999 12345\n"; // no process can have this id
  const leave = (text) => {
    writeFileSync(path, text);
    utimesSync(path, T0, T0);
  };
  assert.equal(s.claim("AB12", T0), true);
  assert.equal(readFileSync(path, "utf8"), me, "the claim says who holds it");
  assert.equal(s.claimed("AB12", T0 + 5), true);
  leave(dead);
  assert.equal(s.claimed("AB12", T0 + 5), false, "its process is gone: it holds nothing, seconds later");
  assert.equal(s.claim("AB12", T0 + 5), true, "and the next call takes the tab at once");
  assert.equal(readFileSync(path, "utf8"), me);
  // Two calls find the same dead claim. The faster one replaces it; the slower
  // one, which looked before that, must not then remove the live claim.
  leave(dead);
  const slower = s.claim("AB12", T0 + 5, () => leave(me));
  assert.equal(slower, false, "the slower caller does not get the tab");
  assert.equal(readFileSync(path, "utf8"), me, "and the faster caller's claim is still there");
  assert.deepEqual(readdirSync(s.dir).filter((n) => n.includes(".aside") || n.includes(".tmp")), [], "nothing is left lying about");
});

test("open: reading a page and opening it again later reuses the tab", async (t) => {
  const { b, at } = await rig(t);
  const first = await drive(["open", U], at(T0));
  assert.equal(first.code, 0, first.stderr);
  const id = idOf(first);
  assert.equal(first.stdout, `${id}\t${U}\n`);
  assert.equal((await drive(["text", id], at(T0 + 5))).code, 0);
  const again = await drive(["open", U], at(T0 + 900));
  assert.equal(again.stdout, `${id}\t${U}\n`, "the same one line a new tab would print");
  assert.equal(b.tabs.length, 1);
  assert.equal(b.find(id).reloads, 1, "reloaded, so the caller sees the page as it is now");
  assert.ok(b.http.some((h) => h.path === `/json/activate/${id}`), "and brought to the front, like a new tab");
});

test("open: a reused tab is handed back once its reload has taken, not when the page is done", async (t) => {
  const { b, at } = await rig(t);
  const id = idOf(await drive(["open", U], at(T0)));
  await drive(["text", id], at(T0 + 5));
  b.reloads({ finishes: false }); // a page that starts over and never finishes loading
  const again = await drive(["open", U], at(T0 + 900));
  assert.equal(again.stdout, `${id}\t${U}\n`);
  assert.equal(b.find(id).reloads, 1);
  assert.ok(again.ms < 3000, `open never waited for a page to finish, and still does not (${again.ms}ms)`);
});

test("open: a tab whose reload does not take is left, and a new tab is opened instead", async (t) => {
  const { b, at } = await rig(t);
  const id = idOf(await drive(["open", U], at(T0)));
  await drive(["text", id], at(T0 + 5));
  b.reloads({ takes: false }); // still showing the old page: a `text` would read stale words
  const again = await drive(["open", U], at(T0 + 900));
  assert.equal(again.code, 0, again.stderr);
  assert.notEqual(idOf(again), id);
  assert.equal(b.tabs.length, 2);
  assert.ok(again.ms < 8000, `and that costs a few seconds at most (${again.ms}ms)`);
  assert.equal((await drive(["text", id], at(T0 + 901))).code, 0, "the old tab is released, not left claimed");
});

test("open: a browser that stops answering the tab list does not hold open up", async (t) => {
  const { b, at } = await rig(t);
  const id = idOf(await drive(["open", U], at(T0)));
  await drive(["text", id], at(T0 + 5));
  b.hang("/json/list");
  const r = await drive(["open", U], at(T0 + 900));
  assert.equal(r.code, 0, r.stderr);
  assert.equal(r.stdout, `${idOf(r)}\t${U}\n`, "the caller still gets a tab");
  assert.notEqual(idOf(r), id, "a new one: there was no looking for one to reuse");
  assert.ok(r.ms < 9000, `within seconds, not minutes (${r.ms}ms)`);
});

test("open: a tab driven while open was looking is not reloaded", async (t) => {
  const { b, state, at } = await rig(t);
  const id = idOf(await drive(["open", U], at(T0)));
  await drive(["text", id], at(T0 + 5));
  // open reads the records, then asks for the tab list. The eval lands while
  // it waits for that answer: what open read still says "only read".
  const gate = b.hold("/json/list");
  const opening = drive(["open", U], at(T0 + 900));
  await gate.arrived;
  tabs.openStore(state, b.port).mark(id, "driven", T0 + 900);
  gate.release();
  const r = await opening;
  assert.equal(r.code, 0, r.stderr);
  assert.notEqual(idOf(r), id, "a new tab");
  assert.equal(b.find(id).reloads, 0, "the driven one was not reloaded");
});

test("a page verb waits for a reload or close that is under way on its tab", async (t) => {
  const { b, state, at } = await rig(t);
  const id = idOf(await drive(["open", U], at(T0)));
  await drive(["text", id], at(T0 + 5));
  const s = tabs.openStore(state, b.port);
  assert.equal(s.claim(id, T0 + 900), true, "another call has the tab");
  const before = b.sent(id, "Runtime.evaluate"); // the `text` above
  const evaluating = drive(["eval", "1+1", id], at(T0 + 900));
  await until("the eval's own note", () => s.get(id).driven);
  await sleep(300);
  assert.equal(await settled(evaluating), false, "it waits");
  assert.equal(b.sent(id, "Runtime.evaluate"), before, "and has sent the page nothing yet");
  s.release(id);
  const r = await evaluating;
  assert.equal(r.code, 0, r.stderr);
  assert.equal(b.sent(id, "Runtime.evaluate"), before + 1, "then goes ahead");
});

test("open: a tab that was driven is never reloaded", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0)));
  assert.equal((await drive(["eval", "1+1", a], at(T0 + 5))).code, 0);
  await drive(["text", a], at(T0 + 6));
  const second = idOf(await drive(["open", U], at(T0 + 7200)));
  assert.notEqual(second, a);
  assert.equal(b.tabs.length, 2);
  assert.equal(b.sent(a, "Page.reload"), 0);
});

test("open: a held page is never reused, reloaded or swept", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  await drive(["text", a], at(T0 + 5));
  const second = idOf(await drive(["open", HELD], at(T0 + 3600)));
  assert.notEqual(second, a, "two opens with nothing but a read between still give two tabs");
  assert.equal(b.sent(a, "Page.reload"), 0);
  b.add("https://person.example/");
  const sweep = await drive(["sweep", "--print"], at(T0 + 86400 * 30, { owner: null }));
  assert.equal(sweep.code, 0, sweep.stderr);
  assert.ok(b.find(a) && b.find(second), "thirty days on, both are still open");
});

test("open: a tab read a moment ago is not reloaded under whoever is reading it", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 1));
  await drive(["text", a], at(T0 + 70));
  const second = idOf(await drive(["open", U], at(T0 + 72)));
  assert.notEqual(second, a, "last read two seconds ago");
  assert.equal(b.sent(a, "Page.reload"), 0);
});

test("open --new always opens a tab, and reuse can be switched off", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  assert.notEqual(idOf(await drive(["open", U, "--new"], at(T0 + 900))), a);
  assert.notEqual(idOf(await drive(["open", U], at(T0 + 1800, { env: { WSL_CDP_TAB_REUSE: "0" } }))), a);
  assert.equal(b.tabs.length, 3);
});

test("open: a caller with no session identity gets a new tab and leaves nothing on disk", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0, { owner: null })));
  await drive(["text", a], at(T0 + 5, { owner: null }));
  await drive(["eval", "1", a], at(T0 + 6, { owner: null }));
  const second = idOf(await drive(["open", U], at(T0 + 900, { owner: null })));
  assert.notEqual(second, a);
  assert.equal(b.tabs.length, 2);
  assert.deepEqual(readdirSync(state), [], "no record, no directory");
});

test("open: one session never reuses another's tab", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0, { owner: "sess-a" })));
  await drive(["text", a], at(T0 + 5, { owner: "sess-a" }));
  assert.notEqual(idOf(await drive(["open", U], at(T0 + 900, { owner: "sess-b" }))), a);
  assert.equal(b.tabs.length, 2);
});

// The page verbs whose tab id may be left out (hov-stack#1387). Which tab a
// call went to is the tab its DevTools messages reached.
const pageVerbs = (dir) => [["eval", "1"], ["text"], ["screenshot", join(dir, "shot.png")], ["upload", "C:\\x.png", "#f"]];
const spoken = (b) => {
  const n = new Map();
  for (const c of b.calls) n.set(c.tab, (n.get(c.tab) || 0) + 1);
  return n;
};

test("no tab id: eval, text, screenshot and upload go to the caller's own tab, not a newer one", async (t) => {
  const { b, at } = await rig(t);
  const dir = scratch(t);
  const mine = idOf(await drive(["open", U], at(T0)));
  const theirs = idOf(await drive(["open", `${U}?b`], at(T0 + 5, { owner: "sess-b" })));
  const person = b.add("https://person.example/").id;
  assert.equal(b.ids()[0], person, "the tab the browser lists first is a person's");
  for (const args of pageVerbs(dir)) {
    const before = spoken(b);
    const r = await drive(args, at(T0 + 10));
    // The fake browser has no DOM, so upload stops after reaching the tab.
    if (args[0] !== "upload") assert.equal(r.code, 0, `${args[0]}: ${r.stderr}`);
    assert.doesNotMatch(r.stderr, /no tab id/, `${args[0]}: one tab of its own, nothing to say`);
    const after = spoken(b);
    assert.ok((after.get(mine) || 0) > (before.get(mine) || 0), `${args[0]} reached the caller's tab`);
    for (const other of [theirs, person]) assert.equal(after.get(other) || 0, before.get(other) || 0, `${args[0]} left ${other} alone`);
  }
});

test("no tab id and no tab of its own: a usage error, and no tab is spoken to", async (t) => {
  const { b, at } = await rig(t);
  const dir = scratch(t);
  await drive(["open", U], at(T0, { owner: "sess-b" }));
  b.add("https://person.example/");
  const before = b.calls.length;
  for (const args of pageVerbs(dir)) {
    const r = await drive(args, at(T0 + 5));
    assert.equal(r.code, 2, `${args[0]}: ${r.stderr}`);
    assert.match(r.stderr, new RegExp(`^wsl-cdp: ${args[0]}: no tab id given, and this session has no tab of its own open; open one with wsl-cdp open URL, or name a tab id`));
  }
  const viaCli = await drive(["text"], at(T0 + 6, { bin: CLI }));
  assert.equal(viaCli.code, 2, `through the CLI too: ${viaCli.stderr}`);
  assert.equal(b.calls.length, before, "no call reached any tab");
});

test("no tab id with two tabs of its own: the one opened last, and a note saying which", async (t) => {
  const { b, at } = await rig(t);
  const older = idOf(await drive(["open", U], at(T0)));
  const newer = idOf(await drive(["open", `${U}?2`], at(T0 + 5)));
  b.tabs.reverse();
  assert.equal(b.ids()[0], older, "the browser now lists the older tab first");
  const before = spoken(b);
  const r = await drive(["text"], at(T0 + 10));
  assert.equal(r.code, 0, r.stderr);
  assert.ok((spoken(b).get(newer) || 0) > (before.get(newer) || 0));
  assert.equal(spoken(b).get(older) || 0, before.get(older) || 0);
  assert.match(r.stderr, new RegExp(`no tab id given, so text uses your newest tab \\(${newer}\\) of the 2 you have open`));
});

// A caller with no session identity (another agent's shell, a timer, a person
// at a terminal) owns no tab, so a page verb with no tab id has nothing safe to
// pick: the tab the browser lists first is whichever was last opened or brought
// to the front, often a person's or another agent's (hov-stack#1432). It is
// refused, as click, type and key already are, and as chrome-devtools-mcp
// refuses a page tool with no pageId.
test("no tab id and no session identity: a usage error with one tab open or several, and no tab is spoken to", async (t) => {
  const { b, state, at } = await rig(t);
  const dir = scratch(t);
  const only = b.add("https://one.example/").id;
  for (const open of [1, 2]) {
    if (open === 2) b.add("https://two.example/");
    const before = b.calls.length;
    const asked = b.http.length;
    for (const args of pageVerbs(dir)) {
      const r = await drive(args, at(T0 + open, { owner: null }));
      assert.equal(r.code, 2, `${args[0]}, ${open} tab(s) open: ${r.stderr}`);
      assert.match(r.stderr, new RegExp(`^wsl-cdp: ${args[0]}: no tab id given, and this caller has no session identity to find a tab of its own by; name the tab id wsl-cdp open printed`));
      assert.equal(r.stdout, "", `${args[0]}: nothing printed as a result`);
    }
    assert.equal(b.calls.length, before, `${open} tab(s) open: no call reached any tab`);
    assert.deepEqual(b.http.slice(asked), [], `${open} tab(s) open: the browser was not even asked for its tabs`);
  }
  // Through the CLI the bridge check asks the browser for its version first;
  // no tab is listed or spoken to there either.
  const calls = b.calls.length;
  const asked = b.http.length;
  const viaCli = await drive(["text"], at(T0 + 3, { owner: null, bin: CLI }));
  assert.equal(viaCli.code, 2, `through the CLI too: ${viaCli.stderr}`);
  assert.match(viaCli.stderr, /text: no tab id given, and this caller has no session identity/);
  assert.equal(b.calls.length, calls, "through the CLI: no call reached any tab");
  assert.deepEqual(b.http.slice(asked).filter((h) => h.path !== "/json/version"), [], "through the CLI: only the bridge check reached the browser");
  // The CLI copies a Linux-side upload to the Windows side before the driver
  // runs; the refusal comes first, so nothing is copied and no "staged:" line.
  const linuxFile = join(dir, "up.txt");
  writeFileSync(linuxFile, "x");
  const up = await drive(["upload", linuxFile, "#f"], at(T0 + 3, { owner: null, bin: CLI }));
  assert.equal(up.code, 2, `upload through the CLI: ${up.stderr}`);
  assert.match(up.stderr, /^wsl-cdp: upload: no tab id given, and this caller has no session identity to find a tab of its own by; name the tab id wsl-cdp open printed/);
  assert.doesNotMatch(up.stdout, /staged:/, "refused before the file is staged");
  assert.equal(b.calls.length, calls, "upload through the CLI: no call reached any tab");
  const named = await drive(["eval", "1", only], at(T0 + 4, { owner: null }));
  assert.equal(named.code, 0, `naming a tab works as before: ${named.stderr}`);
  assert.equal(named.stdout, '"evaluated:1"\n');
  assert.deepEqual(readdirSync(state), [], "and still nothing on disk");
});

// The refusal names WSL_CDP_OWNER as the other way out; an owner with no pid
// must then be enough for the own-newest-tab default.
test("WSL_CDP_OWNER alone is a session identity: no tab id goes to its own newest tab", async (t) => {
  const { b, at } = await rig(t);
  const env = { WSL_CDP_OWNER_PID: undefined };
  const mine = idOf(await drive(["open", U], at(T0, { owner: "my-script", env })));
  const person = b.add("https://person.example/").id;
  assert.equal(b.ids()[0], person, "the tab the browser lists first is a person's");
  const before = spoken(b);
  const r = await drive(["text"], at(T0 + 5, { owner: "my-script", env }));
  assert.equal(r.code, 0, r.stderr);
  assert.ok((spoken(b).get(mine) || 0) > (before.get(mine) || 0), "its own tab");
  assert.equal(spoken(b).get(person) || 0, before.get(person) || 0, "not the person's");
});

test("a record store that cannot be written costs nobody their tab", async (t) => {
  const { b, state } = await rig(t);
  // A state directory under a regular file fails for every user, root included.
  writeFileSync(join(state, "file"), "");
  const o = { port: b.port, state: join(state, "file", "nope") };
  const first = await drive(["open", U], { ...o, now: T0 });
  assert.equal(first.code, 0, first.stderr);
  const a = idOf(first);
  assert.equal(first.stdout, `${a}\t${U}\n`);
  assert.equal((await drive(["text", a], { ...o, now: T0 + 5 })).code, 0);
  assert.equal((await drive(["eval", "1", a], { ...o, now: T0 + 6 })).stdout, '"evaluated:1"\n');
  const second = await drive(["open", U], { ...o, now: T0 + 900 });
  assert.equal(second.code, 0);
  assert.notEqual(idOf(second), a, "no record, so no reuse");
  assert.equal((await drive(["sweep", "--print"], { ...o, now: T0 + 86400 * 9 })).code, 0);
  assert.equal(b.tabs.length, 2, "and nothing is swept");
});

test("open: the browser refusing a tab is an error, not a silent success", async (t) => {
  const { b, at } = await rig(t);
  b.failNew(true);
  const r = await drive(["open", U], at(T0));
  assert.equal(r.code, 3, "its own code: the browser was asked and gave no tab");
  assert.equal(r.stdout, "");
  assert.match(r.stderr, /refused to open a tab/);
});

test("open: a tab the browser was asked for and did not give is not asked for a second time", async (t) => {
  const { b, at } = await rig(t);
  b.failNew(true);
  const r = await drive(["open", U], at(T0, { bin: CLI }));
  assert.equal(r.code, 1);
  assert.equal(r.stdout, "");
  // A browser that is only slow may still make the tab it was asked for, so a
  // second request could leave two.
  assert.equal(b.http.filter((h) => h.path.startsWith("/json/new")).length, 1);
});

test("open: a session stacking tabs on one address is told so, on stderr only", async (t) => {
  const { at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["eval", "1", a], at(T0 + 5));
  const r = await drive(["open", U], at(T0 + 900));
  assert.equal(r.stdout, `${idOf(r)}\t${U}\n`, "stdout is still the one line");
  assert.match(r.stderr, /already has 1 other tab on this address/);
  assert.match(r.stderr, new RegExp(`wsl-cdp close ${a}`));
});

test("sweep: closes what is safe, logs it, and tells the next caller where the tab went", async (t) => {
  const { b, state, at } = await rig(t);
  const person = b.add("https://person.example/inbox");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  const front = idOf(await drive(["open", "https://site.example/other"], at(T0 + 10)));

  const dry = await drive(["sweep", "--dry-run"], at(T0 + 3600));
  assert.match(dry.stdout, new RegExp(`would close\\t${a}\\tonly read`));
  assert.ok(b.find(a), "a dry run closes nothing");

  const r = await drive(["sweep", "--print"], at(T0 + 3600));
  assert.equal(r.code, 0, r.stderr);
  assert.match(r.stdout, new RegExp(`closed\\t${a}\\tonly read, unused for`));
  assert.match(r.stderr, /closed 1 of 2 recorded tabs; 1 recorded and 1 unrecorded tab stay open/);
  assert.equal(b.find(a), undefined);
  assert.ok(b.find(person.id), "a tab with no record is never closed");
  assert.ok(b.find(front), "nor the tab in front");

  const log = readFileSync(join(state, "tabs.log"), "utf8");
  assert.match(log, new RegExp(`closed\\t${a}\\tsess-a\\tonly read`));
  const late = await drive(["text", a], at(T0 + 3700));
  assert.equal(late.code, 1);
  assert.match(late.stderr, new RegExp(`no tab ${a}: wsl-cdp closed it .* ago \\(only read`));
  assert.match(late.stderr, new RegExp(`wsl-cdp open ${U}`));

  await drive(["sweep", "--print"], at(T0 + 86400 * 60));
  assert.ok(b.find(person.id), "sixty days on, the unrecorded tab is still there");
});

test("sweep: the tab showing in the window is kept, wherever it sits in the browser's list", async (t) => {
  const { b, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  // A tab made in the background leads the list but is not the one showing.
  const bg = b.add("https://site.example/background", { front: false });
  assert.equal(b.ids()[0], bg.id);
  assert.equal(b.showing(), a);
  const r = await drive(["sweep", "--print"], at(T0 + 3600));
  assert.equal(r.stdout, "", "nothing closed");
  assert.ok(b.find(a), "a person may be looking at it");

  // The same tab once the person has moved to another: closed, though it
  // would be kept if the list's first entry were taken for the tab showing.
  b.show(bg.id);
  const again = idOf(await drive(["open", "https://site.example/third"], at(T0 + 3601)));
  b.show(bg.id);
  assert.equal(b.ids()[0], again);
  const r2 = await drive(["sweep", "--print"], at(T0 + 3700));
  assert.match(r2.stdout, new RegExp(`closed\\t${a}\\tonly read`));
});

test("sweep: a browser that does not say which tab is showing keeps the first one listed", async (t) => {
  const { b, at } = await rig(t, { window: false });
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  assert.equal(b.ids()[0], a);
  const r = await drive(["sweep", "--print"], at(T0 + 3600));
  assert.equal(r.stdout, "", "first in the list: kept as the best guess");
  b.add("https://person.example/2");
  const r2 = await drive(["sweep", "--print"], at(T0 + 3600));
  assert.match(r2.stdout, new RegExp(`closed\\t${a}\\tonly read`));
});

test("sweep: a tab that is being reloaded or closed right now is left alone", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  b.add("https://person.example/2");
  const s = tabs.openStore(state, b.port);
  assert.equal(s.claim(a, T0 + 3600), true);
  await drive(["sweep", "--print"], at(T0 + 3600));
  assert.ok(b.find(a), "claimed by another call");
  s.release(a);
  await drive(["sweep", "--print"], at(T0 + 3600));
  assert.equal(b.find(a), undefined);
});

test("sweep: a tab driven between the sweep's look and its close is not closed", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  b.add("https://person.example/2");
  // The sweep reads the records, then asks for the tab list. The eval lands
  // while it waits for that answer: the sweep's plan still says "only read".
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await gate.arrived;
  tabs.openStore(state, b.port).mark(a, "driven", T0 + 3600);
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "it looked again once it had taken the tab");
});

test("sweep: a tab opened while the sweep is looking keeps its record", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  // The answer the sweep gets is the tab list from before the new tab existed.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 60));
  await gate.arrived;
  const n = idOf(await drive(["open", HELD], at(T0 + 60)));
  gate.release();
  await sweeping;
  const kept = tabs.openStore(state, b.port).get(n);
  assert.ok(kept, "a record with no place in an older list is not a closed tab's record");
  // A start page is held by the address it was opened on, which the record keeps.
  assert.equal(tabs.isHeld(kept, null, globs), true, "so the tab is still known to be one that must not be closed");
});

test("sweep: runs by itself after an open, detached, at most once a minute", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  // A second tab that only becomes closable twenty seconds after the first.
  const d = idOf(await drive(["open", "https://site.example/later"], at(T0 + 15)));
  await drive(["text", d], at(T0 + 20));
  const on = { env: { WSL_CDP_TAB_SWEEP: undefined } };
  const first = T0 + 5 + cfg.idleRead;
  const r = await drive(["open", "https://site.example/other"], at(first, on));
  assert.equal(r.stdout, `${idOf(r)}\thttps://site.example/other\n`, "the caller gets its line and nothing else");
  await until("the sweep behind that open", () => !b.find(a));
  assert.ok(b.find(d), "not idle long enough yet");
  assert.ok(existsSync(join(state, "tabs", String(b.port), "sweep.stamp")));
  // Twenty seconds on it is closable, but the last sweep was under a minute ago.
  await drive(["open", "https://site.example/third"], at(first + 20, on));
  await sleep(700);
  assert.ok(b.find(d), "a second open inside the minute starts no second sweep");
  await drive(["open", "https://site.example/fourth"], at(first + cfg.sweepEvery, on));
  await until("the next minute's sweep", () => !b.find(d));
});

test("hold: a held tab is never swept", async (t) => {
  const { b, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  b.add("https://person.example/2");
  const h = await drive(["hold", a, "FFFF"], at(T0 + 10));
  assert.match(h.stdout, new RegExp(`${a}\\theld`));
  assert.match(h.stdout, /FFFF\tno record/);
  await drive(["sweep", "--print"], at(T0 + 86400 * 30));
  assert.ok(b.find(a));
});

test("release: a temporary chat whose reply is saved closes once it has sat unused that long", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  await drive(["eval", "1", a], at(T0 + 5));
  b.add("https://person.example/");
  const r = await drive(["release", a, "--after", "600", "FFFF"], at(T0 + 10));
  assert.equal(r.code, 0, r.stderr);
  assert.match(r.stdout, new RegExp(`${a}\\treleased: closes once unused for 10m`));
  assert.match(r.stdout, /FFFF\tno record: nothing closes this tab automatically; .*wsl-cdp close FFFF/);
  const long = (await drive(["tabs", "--mine", "--long"], at(T0 + 20))).stdout;
  assert.match(long, new RegExp(`${a}\\tsess-a\\tmine\\treleased\\t`));
  // A read restarts the clock but keeps the release.
  await drive(["text", a], at(T0 + 300));
  await drive(["sweep", "--print"], at(T0 + 10 + 600));
  assert.ok(b.find(a), "600 seconds after the release, but only 310 after the read");
  const s = await drive(["sweep", "--print"], at(T0 + 300 + 600));
  assert.match(s.stdout, new RegExp(`closed\\t${a}\\treleased, unused for 10m`));
  assert.equal(b.find(a), undefined);
  assert.match(readFileSync(join(state, "tabs.log"), "utf8"), new RegExp(`closed\\t${a}\\tsess-a\\treleased`));
});

test("release: an eval, upload or hold in the tab afterwards takes the release back", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  const h = idOf(await drive(["open", HELD], at(T0 + 1)));
  const u = idOf(await drive(["open", HELD], at(T0 + 2)));
  b.add("https://person.example/");
  await drive(["release", a, h, u, "--after=60"], at(T0 + 10));
  // The follow-up lands in the same second as the release: whole-second stamps
  // could not tell these apart, so the drive deletes the marker instead.
  await drive(["eval", "1", a], at(T0 + 10));
  await drive(["hold", h], at(T0 + 11));
  // The fake page has no file input, so the upload itself fails; the release is
  // taken back before the verb touches the page.
  const up = await drive(["upload", "/nonexistent.txt", "input[type=file]", u], at(T0 + 12));
  assert.notEqual(up.code, 0);
  assert.equal(tabs.openStore(state, b.port).get(u).released, null);
  const s = await drive(["sweep", "--print"], at(T0 + 86400 * 30, { owner: null }));
  assert.equal(s.code, 0, s.stderr);
  assert.ok(b.find(a) && b.find(h) && b.find(u), "all three are held again, thirty days on");
  const rows = JSON.parse((await drive(["tabs", "--long", "--json"], at(T0 + 86400 * 30))).stdout);
  assert.deepEqual(rows.filter((x) => [a, h, u].includes(x.id)).map((x) => x.kind), ["held", "held", "held"]);
});

test("release: the window runs from the release, not from a use long before it", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.add("https://person.example/");
  // Last used at T0; the reply is saved and the tab released four hours later.
  await drive(["release", a], at(T0 + 4 * 3600));
  await drive(["sweep", "--print"], at(T0 + 4 * 3600 + 60));
  assert.ok(b.find(a), "a minute after the release it is still open");
  const s = await drive(["sweep", "--print"], at(T0 + 7 * 3600));
  assert.match(s.stdout, new RegExp(`closed\\t${a}\\treleased, unused for 3h`));
});

test("release: a drive between the sweep's look and its close keeps the tab", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.add("https://person.example/");
  await drive(["release", a, "--after", "60"], at(T0 + 5));
  // The sweep plans to close it, then waits on the tab list; the follow-up's
  // drive lands in that gap, in the same second, so `used` does not move.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await gate.arrived;
  tabs.openStore(state, b.port).clearReleased(a);
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "it looked again once it had taken the tab");
});

test("sign-in: a temporary chat sent to sign in closes ten minutes on; one held by hand, or that reached a conversation, stays", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  const h = idOf(await drive(["open", HELD], at(T0 + 1)));
  const c = idOf(await drive(["open", HELD], at(T0 + 2)));
  // An eval lands before the redirect: it must not leave a hold behind.
  await drive(["eval", "1", a], at(T0 + 3));
  b.find(a).url = SIGNIN;
  b.find(h).url = SIGNIN;
  await drive(["hold", h], at(T0 + 4));
  // This one got as far as a conversation, and a later redirect lost it.
  b.find(c).url = CONV;
  await drive(["eval", "1", c], at(T0 + 5));
  b.find(c).url = SIGNIN;
  b.add("https://person.example/");
  await drive(["sweep", "--print"], at(T0 + 3 + cfg.idleSignIn - 1));
  assert.ok(b.find(a), "inside the ten minutes");
  const s = await drive(["sweep", "--print"], at(T0 + 3 + cfg.idleSignIn));
  assert.equal(s.code, 0, s.stderr);
  assert.match(s.stdout, new RegExp(`closed\\t${a}\\ton a sign-in page, unused for 10m`));
  assert.equal(b.find(a), undefined);
  assert.ok(b.find(h) && b.find(c), "held by hand, and held since it showed a conversation");
  const rows = JSON.parse((await drive(["tabs", "--long", "--json"], at(T0 + 86400 * 30))).stdout);
  assert.deepEqual(rows.filter((x) => [h, c].includes(x.id)).map((x) => x.kind), ["held", "held"]);
});

test("sign-in: a conversation reached after the last drive keeps its hold once a sweep or a listing has seen it", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  const l = idOf(await drive(["open", HELD], at(T0 + 1)));
  // The send happens on the start page; the address changes afterwards.
  await drive(["eval", "1", a], at(T0 + 2));
  await drive(["eval", "1", l], at(T0 + 3));
  b.add("https://person.example/");
  const s = tabs.openStore(state, b.port);
  b.find(l).url = CONV;
  assert.equal((await drive(["tabs", "--long"], at(T0 + 60))).code, 0);
  assert.ok(s.get(l).held && !s.get(a).held, "the listing saw only the one conversation");
  b.find(a).url = CONV;
  await drive(["sweep", "--dry-run"], at(T0 + 61));
  assert.ok(!s.get(a).held, "a dry run writes nothing");
  await drive(["sweep"], at(T0 + 62));
  assert.ok(s.get(a).held, "the sweep saw it");
  assert.equal(s.get(a).used, T0 + 2, "and left its last use alone");
  b.find(a).url = SIGNIN;
  b.find(l).url = SIGNIN;
  const r = await drive(["sweep", "--print"], at(T0 + 3600));
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a) && b.find(l), "a conversation lost to a sign-in page is not closed unless released");
});

test("sign-in: a drive that moves a start page on to a conversation leaves the lasting hold", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.add("https://person.example/");
  const r = await drive(["eval", `location.assign(${JSON.stringify(CONV)})`, a], at(T0 + 2));
  assert.equal(r.code, 0, r.stderr);
  assert.ok(tabs.openStore(state, b.port).get(a).held, "it looked at the address after the drive");
  b.find(a).url = SIGNIN;
  await drive(["sweep", "--print"], at(T0 + 3600));
  assert.ok(b.find(a));
});

test("sign-in: a page signed through before a close for another reason is kept", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.find(a).url = SIGNIN;
  b.add("https://person.example/");
  // The sign-in wait is longer than the day's idle limit, so that limit picks the tab.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + cfg.idleMax + 60, { env: { WSL_CDP_TAB_IDLE_SIGNIN: String(2 * 86400) } }));
  await gate.arrived;
  b.find(a).url = HELD;
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "back on its start page, it is held again");
});

test("sign-in: a page signed through between the sweep's look and its close is kept", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.find(a).url = SIGNIN;
  b.add("https://person.example/");
  // The sweep's tab list is answered as the page was; the page then moves on
  // before the sweep closes it.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await gate.arrived;
  b.find(a).url = HELD;
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "it looked at the page again before closing it");
});

test("sign-in: a drive that lands while the sweep re-reads the tab list keeps the tab", async (t) => {
  const { b, state, at } = await rig(t);
  const a = idOf(await drive(["open", HELD], at(T0)));
  b.find(a).url = SIGNIN;
  b.add("https://person.example/");
  const look = b.hold("/json/list");
  const again = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await look.arrived;
  look.release();
  await again.arrived;
  // The sweep has taken the tab and compared its record; a drive notes itself
  // before it waits for the sweep to let go.
  const driving = drive(["eval", "1", a], at(T0 + 3600));
  await until("the drive's note", () => tabs.openStore(state, b.port).get(a).driven);
  again.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "the record was read again after the list");
  assert.equal((await driving).code, 0);
});

test("release: a tab back inside the count when the sweep closes is kept", async (t) => {
  const { b, state, at } = await rig(t);
  const ids = [];
  for (let i = 0; i < 3; i += 1) {
    const id = idOf(await drive(["open", HELD], at(T0 + i)));
    await drive(["release", id], at(T0 + 10 * (i + 1)));
    ids.push(id);
  }
  b.add("https://person.example/");
  // The sweep has read the records; a follow-up in the newest tab takes its
  // release back before the sweep gets to the oldest.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await gate.arrived;
  tabs.openStore(state, b.port).cancelRelease(ids[2]);
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(ids[0]), "with the newest no longer released, the oldest is one of the two");
});

test("release: a newer released tab that closed since the sweep's look no longer counts", async (t) => {
  const { b, at } = await rig(t);
  const ids = [];
  for (let i = 0; i < 3; i += 1) {
    const id = idOf(await drive(["open", HELD], at(T0 + i)));
    await drive(["release", id], at(T0 + 10 * (i + 1)));
    ids.push(id);
  }
  b.add("https://person.example/");
  // The sweep's list still shows the newest; it closes before the sweep acts.
  // Its record stays for a later sweep, as `close` leaves it.
  const gate = b.hold("/json/list");
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600));
  await gate.arrived;
  b.remove(ids[2]);
  gate.release();
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(ids[0]) && b.find(ids[1]), "two released chats are left, so both stay");
});

test("release: a session's older released tabs close once it has released two newer ones", async (t) => {
  const { b, at } = await rig(t);
  const ids = [];
  for (let i = 0; i < 3; i += 1) {
    const id = idOf(await drive(["open", HELD], at(T0 + i)));
    await drive(["eval", "1", id], at(T0 + 5 + i));
    ids.push(id);
  }
  b.add("https://person.example/");
  for (const [i, id] of ids.entries()) {
    const r = await drive(["release", id], at(T0 + 10 * (i + 1)));
    assert.match(r.stdout, /released: closes once unused for 3h, or sooner once this session has released 2 newer tabs; /);
  }
  const s = await drive(["sweep", "--print"], at(T0 + 30 + cfg.reuseFloor));
  assert.equal(s.code, 0, s.stderr);
  assert.match(s.stdout, new RegExp(`closed\\t${ids[0]}\\treleased, and its session has released 2 newer tabs since`));
  assert.deepEqual(ids.map((id) => Boolean(b.find(id))), [false, true, true]);
});

test("release: a bad window or no tab id is refused", async (t) => {
  const { at } = await rig(t);
  for (const args of [["release"], ["release", "--after", "soon", "AB12"], ["release", "AB12", "--after"], ["release", "AB12", "--keep"]]) {
    const r = await drive(args, at(T0));
    assert.equal(r.code, 1, args.join(" "));
    assert.match(r.stderr, /release/);
  }
});

test("read: prints the page from a background tab of its own and leaves nothing open", async (t) => {
  const { b, state, at } = await rig(t);
  const mine = b.add("https://person.example/typing");
  const shot = join(state, "shot.png");
  const r = await drive(["read", U, shot], at(T0, { env: { WSL_CDP_READ_SETTLE: "2" } }));
  assert.equal(r.code, 0, r.stderr);
  assert.equal(r.stdout, `text of ${U}\n`);
  assert.equal(readFileSync(shot, "utf8"), "PNG");
  assert.deepEqual(b.ids(), [mine.id], "the tab count is what it was");
  const made = b.calls.find((c) => c.method === "Target.createTarget");
  assert.equal(made.params.background, true, "never takes the front from the tab someone is typing in");
  assert.ok(!b.http.some((h) => h.path.startsWith("/json/new")));
  assert.equal(b.calls.filter((c) => c.method === "Emulation.setFocusEmulationEnabled").length, 1, "a background tab draws nothing without it");
  assert.deepEqual(readdirSync(join(state, "tabs", String(b.port))).filter((n) => n.endsWith(".json")), [], "and no record is left");
});

test("read: stopped while it is closing its tab, it finishes the close first", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const gate = b.hold("/json/close/");
  const reading = drive(["read", U], at(T0, { env: { WSL_CDP_READ_SETTLE: "1" } }));
  await gate.arrived;
  reading.child.kill("SIGTERM");
  await sleep(300);
  assert.equal(await settled(reading), false, "it does not exit over its own close");
  gate.release();
  const r = await reading;
  assert.equal(r.stdout, `text of ${U}\n`, "the page had been read in full");
  assert.equal(r.code, 0, "so the read says it succeeded");
  assert.equal(b.tabs.length, 1, "the tab is closed");
  assert.deepEqual(readdirSync(join(state, "tabs", String(b.port))).filter((n) => n.endsWith(".json")), [], "and its record is gone with it");
});

test("read: a page that cannot be loaded is an error, and its tab is still closed", async (t) => {
  const { b, at } = await rig(t);
  b.add("https://person.example/");
  const r = await drive(["read", "https://unreachable.example/"], at(T0));
  assert.equal(r.code, 1);
  assert.match(r.stderr, /could not load https:\/\/unreachable\.example\/: net::ERR_NAME_NOT_RESOLVED/);
  assert.equal(b.tabs.length, 1);
});

test("page verbs do not change how a page sees itself", async (t) => {
  const { b, at } = await rig(t);
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 1));
  await drive(["eval", "1", a], at(T0 + 2));
  await drive(["screenshot", join(scratch(t), "s.png"), a], at(T0 + 3));
  assert.equal(b.calls.filter((c) => c.method === "Emulation.setFocusEmulationEnabled").length, 0);
});

test("eval: page text that starts with dashes is still the expression", async (t) => {
  const { b, at } = await rig(t);
  const a = b.add(U).id;
  const r = await drive(["eval", "--x", a], at(T0));
  assert.equal(r.stdout, '"evaluated:--x"\n');
});

test("tabs --mine --long: a session sees its own tabs and what state each is in", async (t) => {
  const { b, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["eval", "1", a], at(T0 + 5));
  const h = idOf(await drive(["open", HELD], at(T0 + 6)));
  const mine = await drive(["tabs", "--mine", "--long"], at(T0 + 120));
  const rows = mine.stdout.trimEnd().split("\n").map((l) => l.split("\t"));
  assert.deepEqual(rows.map((r) => r[0]).sort(), [a, h].sort());
  assert.deepEqual(rows.find((r) => r[0] === a).slice(1, 4), ["sess-a", "mine", "driven"]);
  assert.equal(rows.find((r) => r[0] === h)[3], "held");
  const all = JSON.parse((await drive(["tabs", "--long", "--json"], at(T0 + 120, { owner: "sess-b" }))).stdout);
  assert.equal(all.length, 3);
  assert.equal(all.find((r) => r.id === a).state, "live");
  assert.equal(all.filter((r) => r.owner === null).length, 1);
  const none = await drive(["tabs", "--mine"], at(T0 + 120, { owner: null }));
  assert.equal(none.code, 2);
});

// A real session's calls, replayed. The fixture is one contest session's
// wsl-cdp calls on 2026-12-04 in order (addresses, tab ids and times replaced
// by stand-ins): 52 opens, 122 reads, 22 drives and no closes. The sweep that
// `open` starts is run here by hand after each open, since the detached one
// would race the count.
test("replay: a real session's calls leave a fraction of the tabs they used to", async (t) => {
  const events = JSON.parse(readFileSync(FIXTURE, "utf8"));
  const opens = events.filter((e) => e.op === "open").length;
  async function replay(env, sweep) {
    const { b, at } = await rig(t);
    b.add("https://person.example/");
    const bound = new Map(); // fixture label -> tab id in this run
    const unbound = []; // opens whose printed id the transcript did not show
    let peak = 0;
    let unknown = 0; // the transcript never showed which open this tab came from
    let closed = 0; // the session came back to a tab the sweep had closed
    for (const e of events) {
      const o = at(T0 + e.t, { env });
      if (e.op === "open") {
        const id = idOf(await drive(["open", e.url], o));
        if (e.tab) bound.set(e.tab, id);
        else unbound.push(id);
        if (sweep) await drive(["sweep"], o);
      } else {
        if (!bound.has(e.tab) && unbound.length) bound.set(e.tab, unbound.shift());
        const id = bound.get(e.tab);
        if (!id) {
          unknown += 1;
          continue;
        }
        if (!b.find(id)) {
          closed += 1;
          continue;
        }
        await drive(e.op === "drive" ? ["eval", "1", id] : ["text", id], o);
      }
      peak = Math.max(peak, b.tabs.length - 1);
    }
    const last = T0 + events[events.length - 1].t;
    if (sweep) await drive(["sweep"], at(last + 1800, { env }));
    return { end: b.tabs.length - 1, peak, unknown, closed };
  }
  const [before, after] = await Promise.all([replay({ WSL_CDP_TAB_REUSE: "0" }, false), replay({}, true)]);
  t.diagnostic(`opens ${opens}; before: ${before.end} tabs left (peak ${before.peak}); after: ${after.end} left (peak ${after.peak}); calls that came back to a tab the sweep had closed: ${after.closed} of ${events.length - opens - after.unknown} (${after.unknown} more page calls could not be tied to an open)`);
  assert.equal(before.end, opens, "before: every open is a tab that stays");
  assert.ok(after.end * 4 <= before.end, `after: at most a quarter are left (${after.end} of ${before.end})`);
  assert.ok(after.peak * 2 <= before.peak, `and never more than half as many at once (${after.peak} against ${before.peak})`);
});
