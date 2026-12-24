// wsl-cdp 0.7.0: tabs the browser discards, idle held tabs saved and closed,
// and a second sign that a session is still running. Same harness as
// tabs.test.mjs: every run names its own owner, state directory and clock, and
// ignores whatever tab settings the machine running the suite exports.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import * as tabs from "../wsl-cdp-tabs.mjs";
import { startBrowser } from "./fake-browser.mjs";

// The rules called directly read the session registry too: point it nowhere.
process.env.WSL_CDP_SESSIONS_DIR = "";
const DRIVE = fileURLToPath(new URL("../wsl-cdp-drive.mjs", import.meta.url));
const T0 = 1_800_000_000;
const U = "https://site.example/board";
const HELD = "https://chat.example/?temporary-chat=true";
const CONV = "https://chatgpt.com/c/6b13-test?temporary-chat=true";

function scratch(t) {
  const dir = mkdtempSync(join(tmpdir(), "wslcdp-discard-"));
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
function drive(args, { port, state, owner = "sess-a", now = T0, env = {} }) {
  const ambient = Object.fromEntries(Object.entries(process.env).filter(([k]) => !k.startsWith("WSL_CDP_TAB_")));
  const e = { ...ambient, WSL_CDP_SESSIONS_DIR: "", WSL_CDP_PORT: String(port), WSL_CDP_STATE: state, WSL_CDP_TAB_NOW: String(now), WSL_CDP_TAB_SWEEP: "0" };
  for (const k of ["CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"]) delete e[k];
  e.WSL_CDP_OWNER = owner;
  e.WSL_CDP_OWNER_PID = String(process.pid);
  for (const [k, v] of Object.entries(env)) {
    if (v === undefined) delete e[k];
    else e[k] = v;
  }
  const p = spawn("node", [DRIVE, ...args], { env: e });
  return new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    p.stdout.on("data", (d) => (stdout += d));
    p.stderr.on("data", (d) => (stderr += d));
    p.on("close", (code) => resolve({ code, stdout, stderr }));
  });
}
const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
async function until(what, cond, ms = 5000) {
  const end = Date.now() + ms;
  while (!cond()) {
    assert.ok(Date.now() < end, `timed out waiting for ${what}`);
    await sleep(20);
  }
}
const idOf = (r) => r.stdout.trimEnd().split("\n").pop().split("\t")[0];
async function rig(t, opts) {
  const b = await startBrowser(opts);
  t.after(() => b.close());
  const state = scratch(t);
  return { b, state, at: (now, extra = {}) => ({ port: b.port, state, now, ...extra }) };
}
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// Short waits, so a silent tab costs the suite a fraction of a second.
const quick = (extra = {}) => ({ WSL_CDP_PROBE_MS: "300", WSL_CDP_SAVE_GAP_MS: "200", WSL_CDP_SAVE_READ_MS: "2000", ...extra });

const cfg = tabs.config({});
const globs = tabs.holdGlobs({});
const rec = (id, o = {}) => ({ id, owner: "sess-a", url: U, opened: T0, used: T0, read: false, driven: false, held: false, ephemeral: false, landed: null, relinked: null, ...o });
const page = (id, url = U) => [id, { id, url, title: "" }];
const plan = (recs, pages, o = {}) =>
  tabs.sweepPlan({ recs: new Map(recs.map((r) => [r.id, r])), pages: new Map(pages), owners: new Map(), now: T0 + 86400 * 3, cfg, globs, alive: () => true, ...o });
const closes = (p) => p.close.map((c) => c.id).sort();
const look = (pages) => ({ at: T0, pages: Object.fromEntries(pages.map(([id, url]) => [id, { url, title: "" }])) });
const groups = (recs, pages, prev) => tabs.relinkGroups({ recs: new Map(recs.map((r) => [r.id, r])), pages: new Map(pages), look: prev });

test("relink: a missing record is matched to the pages new since the last look that show its last address", () => {
  const prev = look([["A", CONV], ["P", U]]);
  const got = groups([rec("A", { url: HELD })], [page("N", CONV), page("P", U)], prev);
  assert.deepEqual(got.map((g) => [g.from, g.to]), [["A", ["N"]]], "by the address the tab last showed, not the one it was opened on");
  assert.deepEqual(groups([rec("A")], [page("N", CONV)], null), [], "no look yet: nothing to match against");
  assert.deepEqual(groups([rec("A")], [page("N", CONV)], look([["B", CONV]])), [], "a record the last look did not see");
  assert.deepEqual(groups([rec("A")], [page("P", CONV)], look([["A", CONV], ["P", CONV]])), [], "a page the last look already saw is not new");
  assert.deepEqual(groups([rec("A"), rec("N")], [page("N", CONV)], prev), [], "a page with a record of its own");
  assert.deepEqual(groups([rec("A"), rec("B")], [page("N", HELD)], look([["A", HELD], ["B", HELD]])), [], "two missing records on one address");
  assert.deepEqual(groups([rec("A", { ephemeral: true })], [page("N", CONV)], prev), [], "a read's own tab");
  assert.deepEqual(groups([rec("A")], [page("N", CONV), page("M", CONV)], prev)[0].to.sort(), ["M", "N"], "several candidates go to the caller to tell apart");
  assert.deepEqual(groups([rec("A")], [page("N", CONV)], look([["A", CONV], ["P", CONV]])), [], "a page with no record on that address is gone too: either could be the silent one");
  assert.deepEqual(groups([rec("A"), rec("E", { ephemeral: true })], [page("N", CONV)], look([["A", CONV], ["E", CONV]])), [], "so is a read's own tab");
  assert.equal(groups([rec("A")], [page("N", CONV)], look([["A", CONV], ["P", U]])).length, 1, "one gone elsewhere is no matter");
});

test("relink: a person's tab on the same address, gone at the same time, is never taken for the record's", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  const p = b.add(U, { front: false });
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  b.remove(a);
  const n = b.discard(p.id).id;
  const r = await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  assert.equal(r.code, 0, r.stderr);
  assert.doesNotMatch(r.stdout, /relinked/);
  const s = tabs.openStore(state, b.port);
  assert.equal(s.get(n), null, "the person's tab stays without a record");
  assert.equal(s.get(a), null, "and the closed tab's record is dropped as before");
  await drive(["sweep", "--print"], at(T0 + 20 + cfg.idleRead, { env: quick() }));
  assert.ok(b.find(n), "so no rule closes it");
});

test("relink: a tab the sweep closed itself is not counted as gone at its address", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const person = b.add("https://person.example/2").id;
  const x = idOf(await drive(["open", U], at(T0)));
  await drive(["text", x], at(T0));
  const a = idOf(await drive(["open", U], at(T0 + 1, { owner: "sess-b" })));
  await drive(["eval", "1", a], at(T0 + cfg.idleRead, { owner: "sess-b" }));
  // The person looks at their own tab: a showing tab keeps every page at its
  // address and title, so a showing `a` would keep `x` open too.
  b.show(person);
  const r1 = await drive(["sweep", "--print"], at(T0 + cfg.idleRead + 10, { env: quick() }));
  assert.match(r1.stdout, new RegExp(`^closed\\t${x}\\t`, "m"), `the read tab closes\n${r1.stdout}\n${r1.stderr}`);
  assert.ok(b.find(a), "the driven one on the same address stays");
  const n = b.discard(a).id;
  const r2 = await drive(["sweep", "--print"], at(T0 + cfg.idleRead + 20, { env: quick() }));
  assert.match(r2.stdout, new RegExp(`^relinked\\t${a}\\t${n}\\t`, "m"));
});

test("relink: a tab opened while the sweep waits on its probes keeps its record", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", CONV], at(T0)));
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const n = b.discard(a).id;
  const sweeping = drive(["sweep", "--print"], at(T0 + 20, { env: quick({ WSL_CDP_PROBE_MS: "1500" }) }));
  await until("the probe", () => b.calls.some((c) => c.tab === n && c.method === "Runtime.evaluate"));
  const c = idOf(await drive(["open", "https://chatgpt.com/c/during?temporary-chat=true"], at(T0 + 21)));
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.match(r.stdout, new RegExp(`^relinked\\t${a}\\t${n}\\t`, "m"));
  const s = tabs.openStore(state, b.port);
  assert.ok(s.get(c), "the record made meanwhile is not dropped as a closed tab's");
  assert.ok(s.get(c).held, "with its markers");
});

test("relink: a group that could not be asked is tried again by the next sweep", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", CONV], at(T0)));
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const n = b.discard(a).id;
  b.refuse(n);
  const r1 = await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  assert.equal(r1.code, 0, r1.stderr);
  assert.doesNotMatch(r1.stdout, /relinked/);
  const s = tabs.openStore(state, b.port);
  assert.ok(s.get(a), "kept while its group is unsettled");
  b.allow(n);
  const r2 = await drive(["sweep", "--print"], at(T0 + 30, { env: quick() }));
  assert.match(r2.stdout, new RegExp(`^relinked\\t${a}\\t${n}\\t`, "m"));
});

test("relink: open does not reuse a tab the browser discarded since its last use", () => {
  const pick = (r) => tabs.pickReuse({ recs: new Map([[r.id, r]]), pages: new Map([page(r.id)]), owner: "sess-a", url: U, now: T0 + 600, cfg, globs });
  assert.equal(pick(rec("A", { read: true, relinked: { from: "OLD", at: T0 + 10 } })), null);
  assert.equal(pick(rec("A", { read: true, used: T0 + 20, relinked: { from: "OLD", at: T0 + 10 } })).id, "A", "read again since: it answers");
});

test("store: a relink moves the record, its markers and its last use, and never over a record already there", (t) => {
  const s = tabs.openStore(scratch(t), 9);
  s.ensure();
  s.create({ id: "A", owner: "sess-a", url: HELD, held: true }, T0);
  s.mark("A", "driven", T0 + 5);
  s.setLanded("A", CONV);
  s.markReleased("A", 600, T0 + 7);
  assert.equal(s.relink("A", "N", T0 + 100), true);
  assert.equal(s.get("A"), null, "the old id has nothing left");
  const n = s.get("N");
  assert.deepEqual([n.id, n.owner, n.url], ["N", "sess-a", HELD]);
  assert.deepEqual([n.held, n.driven, n.released, n.landed], [true, true, 600, CONV]);
  assert.equal(n.used, T0 + 7, "a discard is not a use");
  assert.deepEqual(n.relinked, { from: "A", at: T0 + 100 });
  s.create({ id: "B", owner: "sess-b", url: U }, T0);
  s.create({ id: "M", owner: "sess-c", url: U }, T0);
  assert.equal(s.relink("B", "M", T0 + 100), false, "M has a record of its own");
  assert.equal(s.get("M").owner, "sess-c");
  assert.ok(s.get("B"), "and B is left as it was");
});

test("sweep: an idle held tab is offered for a save and close only when WSL_CDP_TAB_SAVE_IDLE is set", () => {
  const on = { ...cfg, saveIdle: 3 * 3600 };
  const recs = [rec("A", { driven: true, url: HELD, held: true }), rec("B", { driven: true, url: HELD, held: true, used: T0 + 60 })];
  const pages = [page("A", HELD), page("B", HELD), page("Z")];
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 86400 * 30 })), [], "off unless set");
  const p = plan(recs, pages, { now: T0 + 3 * 3600, cfg: on });
  assert.deepEqual(closes(p), ["A"], "B was used a minute later");
  assert.equal(p.close[0].save, true, "the caller saves it first");
  assert.match(p.close[0].reason, /^held, unused for 3h; its text was saved first$/);
  assert.equal(p.kept.held, 1);
  assert.deepEqual(closes(plan(recs, pages, { now: T0 + 86400, cfg: on, active: new Set(["A", "B"]) })), [], "not while showing in a window");
  assert.deepEqual(closes(plan([recs[0]], [page("A", HELD)], { now: T0 + 86400, cfg: on })), [], "nor the browser's last tab");
  assert.equal(tabs.config({ WSL_CDP_TAB_SAVE_IDLE: "10800" }).saveIdle, 10800);
  assert.equal(tabs.config({}).saveIdle, 0);
});

test("liveness: a session whose process changed is still alive while its registry entry names a running process", (t) => {
  const dir = scratch(t);
  const start = tabs.procStart(process.pid);
  writeFileSync(join(dir, `${process.pid}.json`), JSON.stringify({ pid: process.pid, sessionId: "sess-live", procStart: start }));
  writeFileSync(join(dir, `${process.ppid}.json`), JSON.stringify({ pid: process.ppid, sessionId: "sess-reused", procStart: "1" }));
  writeFileSync(join(dir, "999999999.json"), JSON.stringify({ pid: 999999999, sessionId: "sess-ended", procStart: "1" }));
  const env = { WSL_CDP_SESSIONS_DIR: dir };
  const dead = { pid: 999999999, start: "1", at: T0 };
  assert.equal(tabs.ownerAlive(dead, "sess-live", env), true);
  assert.equal(tabs.ownerAlive(dead, "sess-reused", env), false, "the process id is running but under another start time");
  assert.equal(tabs.ownerAlive(dead, "sess-ended", env), false);
  assert.equal(tabs.ownerAlive({ pid: process.pid, start, at: T0 }, "sess-ended", env), true, "the first check alone still counts");
  assert.equal(tabs.ownerAlive(dead, "sess-live", { WSL_CDP_SESSIONS_DIR: "" }), false, "no registry");
});

test("relink: a recorded tab the browser discards is followed to its new id, with its markers and last use", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", CONV], at(T0)));
  await drive(["eval", "1", a], at(T0 + 5));
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const n = b.discard(a).id;
  const r = await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  assert.equal(r.code, 0, r.stderr);
  assert.match(r.stdout, new RegExp(`^relinked\\t${a}\\t${n}\\t`, "m"));
  assert.match(r.stderr, /followed 1 tab the browser discarded/);
  const s = tabs.openStore(state, b.port);
  assert.equal(s.get(a), null);
  const moved = s.get(n);
  assert.deepEqual([moved.held, moved.driven, moved.used, moved.relinked.from], [true, true, T0 + 5, a]);
  assert.match(readFileSync(join(state, "tabs.log"), "utf8"), new RegExp(`relinked\\t${a}->${n}\\tsess-a\\t`));
  const late = await drive(["text", a], at(T0 + 30));
  assert.equal(late.code, 1);
  assert.match(late.stderr, new RegExp(`no tab ${a}: the browser discarded it .* it is now tab ${n}`));
  const long = (await drive(["tabs", "--long"], at(T0 + 30))).stdout;
  assert.match(long, new RegExp(`^${n}\\tsess-a\\tmine\\theld\\t`, "m"), "the tab is listed under its record again");
});

test("relink: a live page someone opened on the address is not taken for the closed tab", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  b.remove(a);
  const fresh = b.add(U);
  const r = await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  assert.equal(r.code, 0, r.stderr);
  assert.doesNotMatch(r.stdout, /relinked/);
  const s = tabs.openStore(state, b.port);
  assert.equal(s.get(fresh.id), null, "the new page answered: a person's, not the discarded tab");
  assert.equal(s.get(a), null, "the record of a closed tab is dropped as before");
});

test("relink: with no look to go by nothing moves; a dry run says what it would move and writes no look", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", CONV], at(T0)));
  const n = b.discard(a).id;
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const s = tabs.openStore(state, b.port);
  assert.equal(s.get(n), null, "no sweep saw the tab before it was discarded");
  const c = idOf(await drive(["open", "https://chatgpt.com/c/other?temporary-chat=true"], at(T0 + 20)));
  await drive(["sweep", "--print"], at(T0 + 30, { env: quick() }));
  const m = b.discard(c).id;
  const lookBefore = readFileSync(join(s.dir, "look.json"), "utf8");
  const dry = await drive(["sweep", "--dry-run"], at(T0 + 40, { env: quick() }));
  assert.match(dry.stdout, new RegExp(`^would relink\\t${c}\\t${m}\\t`, "m"));
  assert.equal(readFileSync(join(s.dir, "look.json"), "utf8"), lookBefore, "the look is still the last real sweep's");
  assert.ok(s.get(c) && !s.get(m), "and the record has not moved");
  await drive(["sweep", "--print"], at(T0 + 50, { env: quick() }));
  assert.ok(s.get(m) && !s.get(c), "the next real sweep moves it");
});

test("save: an idle held tab's text is saved, read twice the same, and then it closes; the old id says where", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const person = b.add("https://person.example/2");
  const a = idOf(await drive(["open", CONV], at(T0)));
  await drive(["eval", "1", a], at(T0 + 5));
  b.show(person.id); // a tab showing in a window is never closed
  const on = { env: quick({ WSL_CDP_TAB_SAVE_IDLE: "10800" }) };
  await drive(["sweep", "--print"], at(T0 + 5 + 10800 - 1, on));
  assert.ok(b.find(a), "a second short");
  const r = await drive(["sweep", "--print"], at(T0 + 5 + 10800, on));
  assert.equal(r.code, 0, r.stderr);
  assert.equal(b.find(a), undefined);
  const saved = join(state, "tabs", String(b.port), "saved", `${a}.txt`);
  assert.match(r.stdout, new RegExp(`^closed\\t${a}\\theld, unused for 3h; its text was saved first: ${esc(saved)}`, "m"));
  const body = readFileSync(saved, "utf8");
  assert.match(body, new RegExp(`^# tab: ${a}$`, "m"));
  assert.match(body, /^# owner: sess-a$/m);
  assert.match(body, new RegExp(`text of ${esc(CONV)}`));
  assert.equal(statSync(saved).mode & 0o777, 0o600, "readable by this user only");
  assert.ok(existsSync(saved.replace(/\.txt$/, ".html")), "the page's HTML too");
  const late = await drive(["text", a], at(T0 + 5 + 10900));
  assert.match(late.stderr, new RegExp(`Its text was saved first: ${esc(saved)}`));
  assert.match(readFileSync(join(state, "tabs.log"), "utf8"), new RegExp(`closed\\t${a}\\tsess-a\\theld, unused for 3h`));
});

test("save: a page still changing, or one that does not answer and was never discarded, is kept", async (t) => {
  let n = 0;
  const { b, at } = await rig(t, { text: (tab) => (tab.url.includes("busy") ? `still writing ${(n += 1)}` : `text of ${tab.url}`) });
  b.add("https://person.example/");
  const busy = idOf(await drive(["open", "https://chatgpt.com/c/busy?temporary-chat=true"], at(T0)));
  const mute = idOf(await drive(["open", CONV], at(T0)));
  b.find(mute).discarded = true; // silent under its own id: not what a discard does
  const r = await drive(["sweep", "--print"], at(T0 + 3600, { env: quick({ WSL_CDP_TAB_SAVE_IDLE: "600" }) }));
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(busy), "two reads did not agree");
  assert.ok(b.find(mute), "a silent tab is only taken for discarded when the sweep followed it from another id");
});

test("save: a drive between the two reads keeps the tab", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const person = b.add("https://person.example/2");
  const a = idOf(await drive(["open", CONV], at(T0)));
  b.show(person.id);
  const sweeping = drive(["sweep", "--print"], at(T0 + 3600, { env: quick({ WSL_CDP_TAB_SAVE_IDLE: "600", WSL_CDP_SAVE_GAP_MS: "1500" }) }));
  await until("the first read", () => b.calls.some((c) => c.tab === a && c.method === "Runtime.evaluate" && /innerText/.test(c.params.expression)));
  tabs.openStore(state, b.port).mark(a, "driven", T0 + 3600);
  const r = await sweeping;
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(a), "it looked at the record again before closing");
});

test("save: a tab followed from a discard closes with a note of its address, and one a person brought back is read", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", CONV], at(T0)));
  const a2 = idOf(await drive(["open", "https://chatgpt.com/c/woken?temporary-chat=true"], at(T0)));
  b.show(b.add("https://person.example/2").id);
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const n = b.discard(a).id;
  const n2 = b.discard(a2).id;
  const r1 = await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  assert.match(r1.stderr, /followed 2 tabs/);
  b.wake(n2);
  const r = await drive(["sweep", "--print"], at(T0 + 4000, { env: quick({ WSL_CDP_TAB_SAVE_IDLE: "600" }) }));
  assert.equal(r.code, 0, r.stderr);
  assert.equal(b.find(n), undefined);
  assert.equal(b.find(n2), undefined);
  const dir = join(state, "tabs", String(b.port), "saved");
  assert.match(readFileSync(join(dir, `${n}.txt`), "utf8"), /the browser had discarded this tab, so nothing of the page was in memory/);
  assert.ok(!b.calls.some((c) => c.tab === n && /innerText/.test(c.params?.expression || "")), "the silent one was never read");
  assert.match(readFileSync(join(dir, `${n2}.txt`), "utf8"), /text of https:\/\/chatgpt\.com\/c\/woken/, "shown again, it answered, and its text was read");
});

test("save: a tab followed from a discard and used since is kept when it goes silent, not closed with a note", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  const person = b.add("https://person.example/2").id;
  const a = idOf(await drive(["open", CONV], at(T0)));
  b.show(person); // a showing tab is never saved and closed: keep `a` in the background
  await drive(["sweep", "--print"], at(T0 + 10, { env: quick() }));
  const n = b.discard(a).id;
  await drive(["sweep", "--print"], at(T0 + 20, { env: quick() }));
  b.wake(n);
  assert.equal((await drive(["eval", "1", n], at(T0 + 30))).code, 0);
  b.find(n).discarded = true; // silent again under the same id: a dialog, say
  const r = await drive(["sweep", "--print"], at(T0 + 4000, { env: quick({ WSL_CDP_TAB_SAVE_IDLE: "600" }) }));
  assert.equal(r.code, 0, r.stderr);
  assert.ok(b.find(n), "kept: once used, its silence is not a discard");
  assert.equal(existsSync(join(state, "tabs", String(b.port), "saved", `${n}.txt`)), false);
});

test("sweep: a dry run deletes no saved text and no closed tab's note; a real one prunes them", async (t) => {
  const { b, state, at } = await rig(t);
  b.add("https://person.example/");
  idOf(await drive(["open", U], at(T0)));
  const dir = join(state, "tabs", String(b.port));
  const old = T0 - 86400 * 60;
  const files = [join(dir, "saved", "OLD.txt"), join(dir, "closed", "OLD.json")];
  for (const f of files) {
    mkdirSync(join(f, ".."), { recursive: true });
    writeFileSync(f, "{}");
    utimesSync(f, old, old);
  }
  const dry = await drive(["sweep", "--dry-run"], at(T0 + 10));
  assert.equal(dry.code, 0, dry.stderr);
  for (const f of files) assert.ok(existsSync(f), `${f} kept by a dry run`);
  await drive(["sweep"], at(T0 + 20));
  for (const f of files) assert.equal(existsSync(f), false, `${f} pruned by a real sweep`);
});

test("sweep: page verbs start it too once there is a record store, and never make one", async (t) => {
  const { b, state, at } = await rig(t);
  const person = b.add("https://person.example/");
  const on = { env: { WSL_CDP_TAB_SWEEP: undefined } };
  await drive(["text", person.id], at(T0, on));
  await drive(["eval", "1", person.id], at(T0, on));
  await sleep(300);
  assert.equal(existsSync(join(state, "tabs")), false, "no store, no sweep, nothing on disk");
  const a = idOf(await drive(["open", U], at(T0)));
  await drive(["text", a], at(T0 + 5));
  b.show(person.id);
  await drive(["text", person.id], at(T0 + 5 + cfg.idleRead, on));
  await until("the sweep behind that text", () => !b.find(a));
});

test("tabs --long and the sweep tell a person what a tab with no record is, on stderr only", async (t) => {
  const { b, at } = await rig(t);
  b.add("https://person.example/");
  const a = idOf(await drive(["open", U], at(T0)));
  const long = await drive(["tabs", "--long"], at(T0 + 5));
  assert.match(long.stderr, /a tab with no record is never closed automatically.*chrome:\/\/discards/);
  assert.doesNotMatch(long.stdout, /chrome:\/\/discards/);
  const json = await drive(["tabs", "--long", "--json"], at(T0 + 5));
  assert.equal(JSON.parse(json.stdout).length, 2, "the JSON listing parses as before");
  const mine = await drive(["tabs", "--mine", "--long"], at(T0 + 5));
  assert.doesNotMatch(mine.stderr, /no record/, "a session listing its own tabs has none to explain");
  const s = await drive(["sweep", "--print"], at(T0 + 10));
  assert.match(s.stderr, /chrome:\/\/discards/);
  assert.ok(b.find(a));
});
