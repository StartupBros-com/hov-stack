// wsl-cdp-tabs: who opened which tab, and what may be done to it.
//
// The agent browser is shared by every session on the machine, and the browser
// itself keeps no note of who opened a tab. Without one, nothing can tell a tab
// a session is done with from a tab another session is in the middle of, so
// nothing was ever reused or closed and tabs piled up by the hundred.
//
// This module keeps that note, under <state>/tabs/<port>/, and holds the rules
// that read it as plain functions so the tests can drive them directly:
//
//   pickReuse   which of the caller's own tabs `open URL` may reload instead of
//               opening another
//   sweepPlan   which recorded tabs are safe to close, and why
//   nudge       the note `open` prints when a session is stacking tabs up
//
// Measured on the shared browser, 2026-12-04: 144 tabs, 86 of them tied to a
// session that was still running and none to one that had ended. One session
// had opened the same leaderboard 24 times and the same upload page 12 times.
// So the rules act on live sessions' own repeats, not only on what the dead
// leave behind.
//
// Two rules hold everywhere. A tab with no record is never touched: it belongs
// to a person, or to a tool that knows nothing of these files. And a tab that
// was driven (eval, upload) is never reloaded, because the page may hold
// something that exists nowhere else, such as a chat whose reply has not been
// read yet.
//
// On disk, per tab:
//   <id>.json     written once by `open`: owner, address, when. Its mtime is
//                 when the tab was last used through the CLI.
//   <id>.read     the tab's text or picture has been taken
//   <id>.driven   an eval or upload has run in it
//   <id>.held     never close automatically: written by `hold`, and by any
//                 call that finds the tab on a conversation page (see
//                 lastingHoldGlobs). A hold pattern alone writes nothing.
//   <id>.released what the page holds is saved elsewhere: close it once it has
//                 sat unused for the number of seconds written in it, held or not
//   <id>.landed   the address seen on the first read (a redirect on the way in)
//   <id>.cancel   a fresh token from the last drive or `hold`, written before it
//                 deletes `released`, so a release being made at that moment
//                 sees the token change and withdraws itself
//   <id>.claim    an `open` is reloading it, or a sweep is closing it, right now
//   <id>.relinked the browser discarded the tab and it came back under this id
//                 (see relinkPlan): the id it had before, and when
// And per store:
//   look.json     every page the last sweep saw, id -> address and title: the
//                 evidence a discarded tab is matched by
//   saved/<id>.txt the text of a held tab saved before an idle close
//   closed/<id>.json what happened to a tab that is gone, for whoever still
//                 holds its id
// The flags are separate files because several calls can touch one tab at the
// same moment. A flag file can only appear, so no call can undo another's:
// rewriting one shared file could lose "driven", and a tab that lost it would
// look safe to reload. `released` is the one marker that is taken away: a drive
// or a `hold` deletes it. Losing it can only keep a tab open, never close one.
//
// Everything here is bookkeeping around the real work, so nothing in it may
// fail a verb: callers wrap it, and a record that cannot be written leaves the
// tab untouchable rather than half-described.
import {
  appendFileSync,
  closeSync,
  linkSync,
  mkdirSync,
  openSync,
  readFileSync,
  readdirSync,
  renameSync,
  statSync,
  unlinkSync,
  utimesSync,
  writeFileSync,
} from "node:fs";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";

// Seconds. Each can be set from the environment (WSL_CDP_TAB_<NAME>).
export const DEFAULTS = {
  // A tab used this recently may be mid-read by a sibling: subagents share
  // their parent's session id, so `open` must not reload it under them. A
  // minute is longer than a `read` can take and costs the measured workload
  // nothing: that session's repeat opens of one address came either within 30
  // seconds (a retry, which gets a new tab that the sweep closes later) or more
  // than 12 minutes apart.
  reuseFloor: 60,
  // A tab that was only read, and still shows the page it was opened on, can
  // be had again by opening the same address: close it once it has sat unused.
  idleRead: 30 * 60,
  // A session whose process is gone and which has not called the CLI for this
  // long is not coming back for its tabs. Long, because a session can be
  // relaunched under a new process id.
  ownerGrace: 6 * 3600,
  // Nobody has touched the tab through the CLI for a day.
  idleMax: 24 * 3600,
  // A `read` that was killed before it could close its own tab.
  ephemeral: 5 * 60,
  // How long a tab given `release` (with no --after) may sit unused before it
  // is closed. A choice, not a measurement: the three follow-ups seen in
  // released-style chats came 7 minutes, 47 minutes and just over 2 hours after
  // the reply was saved, and a follow-up's drive cancels the release anyway.
  idleReleased: 3 * 3600,
  // A count, not seconds: how many released tabs a session keeps open for
  // follow-ups. Its older released tabs close at the next sweep, whatever
  // window they were given. A small sample: the saved replies of 2026-12-05
  // cover 61 temporary chats, and the seven follow-ups among them all came
  // from one session, 27 to 91 minutes after the reply before, each into one
  // of that session's two newest chats. A follow-up's drive takes its tab's
  // release back first, so the tab it lands in is never one of these.
  keepReleased: 2,
  // A tab left on a sign-in page holds nothing: wsl-cdp never signs in, and
  // a person signing in is looking at the tab, which keeps it. On 2026-12-05,
  // 7 of 34 open tabs were ChatGPT sign-in pages, held because the address
  // they were opened on was a temporary chat's.
  idleSignIn: 10 * 60,
  // The automatic sweep runs at most this often.
  sweepEvery: 60,
  // Off unless set. A held tab that nobody has used through the CLI for this
  // long has its text saved under <state>/tabs/<port>/saved/ and is then
  // closed. Held tabs otherwise stay until someone releases them, and on
  // 2026-12-05 sessions that ended or forgot left them open by the dozen.
  // Keyed on time unused alone: the session may still be running, so the text
  // is saved first, and only when two reads a few seconds apart agree.
  saveIdle: 0,
};

const ENV_NAMES = {
  reuseFloor: "WSL_CDP_TAB_REUSE_FLOOR",
  idleRead: "WSL_CDP_TAB_IDLE_READ",
  ownerGrace: "WSL_CDP_TAB_OWNER_GRACE",
  idleMax: "WSL_CDP_TAB_IDLE_MAX",
  ephemeral: "WSL_CDP_TAB_EPHEMERAL",
  idleReleased: "WSL_CDP_TAB_IDLE_RELEASED",
  keepReleased: "WSL_CDP_TAB_KEEP_RELEASED",
  idleSignIn: "WSL_CDP_TAB_IDLE_SIGNIN",
  sweepEvery: "WSL_CDP_TAB_SWEEP_EVERY",
  saveIdle: "WSL_CDP_TAB_SAVE_IDLE",
};

export function config(env = process.env) {
  const cfg = { ...DEFAULTS };
  for (const [key, name] of Object.entries(ENV_NAMES)) {
    const raw = env[name];
    if (raw !== undefined && /^[0-9]{1,9}$/.test(raw)) cfg[key] = Number(raw);
  }
  cfg.reuse = env.WSL_CDP_TAB_REUSE !== "0";
  cfg.sweep = env.WSL_CDP_TAB_SWEEP !== "0";
  return cfg;
}

// Pages that are lost for good when their tab reloads or closes. A ChatGPT
// temporary chat is the known case: its address stops resolving once the tab
// is gone and history never lists it. WSL_CDP_TAB_HOLD adds patterns (`*` is
// the only wildcard); the built-in one cannot be switched off.
//
// A pattern holds a tab while either the page it shows or the address it was
// opened on matches, so a start page that already has a message pasted into
// it is kept before its address changes. That is decided afresh on every
// look, not written down (see isHeld).
const BUILT_IN_HOLD = ["*temporary-chat=true*"];
function appendGlobs(base, raw) {
  const out = [...base];
  for (const part of String(raw || "").split(/[\s,]+/)) {
    if (part) out.push(part);
  }
  return out;
}
export function holdGlobs(env = process.env) {
  return appendGlobs(BUILT_IN_HOLD, env.WSL_CDP_TAB_HOLD);
}
// Where a held page has something in it that nothing else has: a temporary
// chat with a conversation. A tab seen on one of these gets the lasting `held`
// flag, which stays whatever the page does next. A start page does not: an
// eval that lands before a redirect to sign-in would otherwise leave a hold on
// an empty page for good. WSL_CDP_TAB_HOLD patterns are lasting too, as they
// always were.
const BUILT_IN_LASTING = ["https://chatgpt.com/c/*temporary-chat=true*"];
export function lastingHoldGlobs(env = process.env) {
  return appendGlobs(BUILT_IN_LASTING, env.WSL_CDP_TAB_HOLD);
}

// Recorded tabs showing a page that leaves a lasting hold but without the flag
// yet. The first message is often sent by an eval on the start page, and
// nothing may touch the tab again before a redirect to sign-in, so whatever
// reads the browser's list writes the flag. Released tabs are left as they are.
export function unmarkedLasting(recs, pages, lasting = BUILT_IN_LASTING) {
  const ids = [];
  for (const rec of recs.values()) {
    const page = pages.get(rec.id);
    if (page && !rec.held && !isReleased(rec) && matchesHold(page.url, lasting)) ids.push(rec.id);
  }
  return ids;
}
// Sign-in pages. A tab showing one holds nothing of the session's: whatever it
// was opened for never loaded. WSL_CDP_TAB_SIGNIN adds patterns. Each is
// anchored on scheme and host; the built-in one is the address ChatGPT sent
// agent tabs to on 2026-12-05.
const BUILT_IN_SIGNIN = ["https://chatgpt.com/auth/*"];
export function signInGlobs(env = process.env) {
  return appendGlobs(BUILT_IN_SIGNIN, env.WSL_CDP_TAB_SIGNIN);
}
function globToRegExp(glob) {
  const escaped = glob.split("*").map((part) => part.replace(/[.+?^${}()|[\]\\]/g, "\\$&"));
  return new RegExp(`^${escaped.join(".*")}$`);
}
export function matchesHold(url, globs) {
  const u = String(url || "");
  return globs.some((g) => globToRegExp(g).test(u));
}
// Is this tab held right now? Every rule that asks goes through here: the
// sweep, the nudge and the `tabs` listing. A `held` flag (from `hold`, or a
// conversation page seen earlier) always holds. A pattern holds while the page
// or the address the tab was opened on matches, except while the page is a
// sign-in page: then nothing the tab was opened for is in it.
export function isHeld(rec, page, globs, signIn = BUILT_IN_SIGNIN) {
  if (rec.held) return true;
  if (page && matchesHold(page.url, signIn)) return false;
  return matchesHold(page ? page.url : "", globs) || matchesHold(rec.url, globs);
}

// The session a call is made for. WSL_CDP_OWNER lets a script name its own
// owner; otherwise it is the agent session the shell belongs to. A caller with
// neither (a person at a terminal, a timer unit) has no identity, and `open`
// then behaves as it always did: a new tab, no record.
const OWNER_RE = /^[A-Za-z0-9._-]{1,80}$/;
const TAB_RE = /^[A-Za-z0-9-]{1,64}$/;
export function identity(env = process.env) {
  const owner = env.WSL_CDP_OWNER || env.CLAUDE_CODE_SESSION_ID || "";
  if (!OWNER_RE.test(owner)) return null;
  const pidRaw = env.WSL_CDP_OWNER_PID || env.CLAUDE_PID || "";
  const pid = /^[1-9][0-9]{0,8}$/.test(pidRaw) ? Number(pidRaw) : null;
  return { owner, pid, start: pid ? procStart(pid) : null };
}

// A process id is reused once its process exits, so liveness is the pair of
// the id and the kernel's start time for it (field 22 of /proc/<pid>/stat).
// The command name is field 2 and may itself hold spaces and brackets, so the
// fields are counted from the last ")".
export function procStart(pid) {
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, "utf8");
    return stat.slice(stat.lastIndexOf(")") + 2).split(" ")[19] || null;
  } catch {
    return null;
  }
}
// Is the session behind these tabs still running? First by the process seen at
// its last call. That alone reads a session as gone once its process changes,
// as it does on a resume, so a running session's own registry entry counts
// too: Claude Code writes <config>/sessions/<pid>.json with the session id and
// the process's start time. This can only ever find a session alive that the
// first check missed, never the other way round.
export function ownerAlive(o, owner = null, env = process.env) {
  if (o && o.pid && o.start && procStart(o.pid) === o.start) return true;
  return Boolean(owner) && runningSessions(sessionsDir(env)).has(owner);
}
export function sessionsDir(env = process.env) {
  if (env.WSL_CDP_SESSIONS_DIR !== undefined) return env.WSL_CDP_SESSIONS_DIR;
  return join(env.CLAUDE_CONFIG_DIR || join(homedir(), ".claude"), "sessions");
}
// The session ids whose registry entry names a process that is running now,
// read once per directory per call: a sweep asks for every record. Only the
// entries of running processes are opened, out of hundreds left behind.
const sessionCache = new Map();
export function runningSessions(dir) {
  if (!dir) return new Set();
  if (sessionCache.has(dir)) return sessionCache.get(dir);
  const live = new Set();
  let names = [];
  try {
    names = readdirSync(dir);
  } catch {
    names = [];
  }
  for (const name of names) {
    const m = /^([1-9][0-9]{0,8})\.json$/.exec(name);
    if (!m) continue;
    const start = procStart(Number(m[1]));
    if (!start) continue;
    const s = readJson(join(dir, name));
    if (s && typeof s.sessionId === "string" && String(s.procStart) === start && Number(s.pid) === Number(m[1])) live.add(s.sessionId);
  }
  sessionCache.set(dir, live);
  return live;
}

export function stateRoot(env = process.env) {
  return env.WSL_CDP_STATE || join(homedir(), ".local", "state", "wsl-cdp");
}

export function nowSeconds(env = process.env) {
  // WSL_CDP_TAB_NOW lets a test place a call at a chosen moment.
  const raw = env.WSL_CDP_TAB_NOW;
  return raw !== undefined && /^[0-9]{1,12}$/.test(raw) ? Number(raw) : Math.floor(Date.now() / 1000);
}

function writeAtomic(path, text) {
  const tmp = `${path}.${process.pid}.tmp`;
  writeFileSync(tmp, text);
  renameSync(tmp, path);
}
function readJson(path) {
  try {
    const v = JSON.parse(readFileSync(path, "utf8"));
    return v && typeof v === "object" ? v : null;
  } catch {
    return null;
  }
}
function mtime(path) {
  try {
    return Math.floor(statSync(path).mtimeMs / 1000);
  } catch {
    return null;
  }
}
function remove(path) {
  try {
    unlinkSync(path);
  } catch {
    // Not there.
  }
}
function touchFile(path, now) {
  closeSync(openSync(path, "a"));
  utimesSync(path, now, now);
}

// A claim is the pid and start time of the call that took the tab. It holds
// for a minute at most (a reload or a close takes seconds), and stops holding
// the moment its process is gone, so a call that was killed part-way does not
// make every later call on that tab wait out the minute.
function readClaim(path) {
  try {
    return { text: readFileSync(path, "utf8"), at: Math.floor(statSync(path).mtimeMs / 1000) };
  } catch {
    return null;
  }
}
function claimHolds(seen, now) {
  if (Math.abs(now - seen.at) >= 60) return false;
  const m = /^([1-9][0-9]{0,8}) ([0-9]+)$/.exec(seen.text.trim());
  return m ? procStart(Number(m[1])) === m[2] : true;
}
// Remove a claim nobody holds any more. Two calls can get here at the same
// moment, and the slower must not remove the claim the faster has just made in
// its place. So the file is moved aside first, and only thrown away if it is
// still the dead one; a live one is put straight back.
function clearDeadClaim(path, deadText) {
  const aside = `${path}.${process.pid}.aside`;
  try {
    renameSync(path, aside);
  } catch {
    return true; // already gone
  }
  let text = null;
  try {
    text = readFileSync(aside, "utf8");
  } catch {
    // Unreadable: treated as not the dead one.
  }
  if (text !== deadText) {
    try {
      linkSync(aside, path);
    } catch {
      // Claimed again in between: that claim stands.
    }
  }
  remove(aside);
  return text === deadText;
}

const FLAGS = ["read", "driven", "held"];

// Has someone said this tab's content is saved (see `released` above)?
export const isReleased = (rec) => Number.isInteger(rec.released);

// One store per bridge port: two bridges are two browsers, and their tab ids
// are unrelated.
export function openStore(root, port) {
  const dir = join(root, "tabs", String(port));
  const ownersDir = join(dir, "owners");
  const file = (id, ext) => join(dir, `${id}.${ext}`);
  const okId = (id) => TAB_RE.test(String(id));
  // `has` answers "is this file there": a name set when a whole directory was
  // listed, a stat otherwise.
  const assemble = (id, has) => {
    const rec = readJson(file(id, "json"));
    const used = mtime(file(id, "json"));
    if (!rec || rec.id !== id || typeof rec.owner !== "string" || typeof rec.url !== "string" || used === null) return null;
    for (const flag of FLAGS) rec[flag] = has(`${id}.${flag}`);
    rec.used = used;
    // Seconds the tab may sit unused once released, or null. A marker that
    // cannot be read, or holds anything but a number, counts as no release:
    // the tab stays.
    rec.released = null;
    if (has(`${id}.released`)) {
      try {
        const raw = readFileSync(file(id, "released"), "utf8").trim();
        if (/^[0-9]{1,9}$/.test(raw)) rec.released = Number(raw);
      } catch {
        // Unreadable: not released.
      }
    }
    rec.landed = null;
    if (has(`${id}.landed`)) {
      try {
        rec.landed = readFileSync(file(id, "landed"), "utf8").trim() || null;
      } catch {
        // Unreadable: treated as not recorded.
      }
    }
    // The id the tab had before the browser discarded it, and when the sweep
    // followed it here.
    rec.relinked = null;
    if (has(`${id}.relinked`)) {
      try {
        const m = /^([A-Za-z0-9-]{1,64}) ([0-9]{1,12})$/.exec(readFileSync(file(id, "relinked"), "utf8").trim());
        if (m) rec.relinked = { from: m[1], at: Number(m[2]) };
      } catch {
        // Unreadable: treated as never relinked.
      }
    }
    return rec;
  };
  // Throws when the marker is there and cannot be removed (see clearReleased).
  const unlinkReleased = (id) => {
    try {
      unlinkSync(file(id, "released"));
    } catch (e) {
      if (e.code !== "ENOENT") throw e;
    }
  };
  const cancelToken = (id) => {
    try {
      return readFileSync(file(id, "cancel"), "utf8").trim();
    } catch {
      return "";
    }
  };
  return {
    dir,
    // Throws when the state directory cannot be written. Callers treat that as
    // "no bookkeeping this call": no reuse and no sweep, since both act on
    // records this process could then not correct. Only the verbs that make a
    // record call this, so a caller that never opens a tab through the CLI
    // leaves nothing on disk.
    ensure() {
      mkdirSync(ownersDir, { recursive: true });
      const probe = join(dir, `.probe.${process.pid}`);
      writeFileSync(probe, "");
      unlinkSync(probe);
    },
    load() {
      const recs = new Map();
      let names;
      try {
        names = new Set(readdirSync(dir));
      } catch {
        return recs;
      }
      for (const name of names) {
        if (!name.endsWith(".json")) continue;
        const id = name.slice(0, -5);
        if (!okId(id)) continue;
        const rec = assemble(id, (n) => names.has(n));
        if (rec) recs.set(id, rec);
      }
      return recs;
    },
    get(id) {
      if (!okId(id)) return null;
      return assemble(id, (n) => mtime(join(dir, n)) !== null);
    },
    // The record `open` makes. Flags given here (a held address, a `read`'s
    // own tab) are set before the record exists, so no sweep can see the tab
    // without them.
    create({ id, owner, url, ephemeral = false, read = false, held = false }, now) {
      if (!okId(id)) throw new Error(`not a tab id: ${id}`);
      if (read) touchFile(file(id, "read"), now);
      if (held) touchFile(file(id, "held"), now);
      writeAtomic(file(id, "json"), `${JSON.stringify({ v: 1, id, owner, url, opened: now, ephemeral: Boolean(ephemeral) })}\n`);
      utimesSync(file(id, "json"), now, now);
    },
    // Set a flag. It can only be set, never cleared.
    mark(id, flag, now) {
      if (!okId(id) || !FLAGS.includes(flag)) return;
      touchFile(file(id, flag), now);
    },
    // The caller has saved what the page holds: the tab may be closed once it
    // has sat unused for `after` seconds.
    setReleased(id, after) {
      if (!okId(id) || !Number.isInteger(after) || after < 0 || after > 999_999_999) return;
      writeAtomic(file(id, "released"), `${after}\n`);
    },
    // A drive or a `hold` takes a release back. This throws when the marker is
    // there and cannot be removed, so a drive that cannot cancel the release
    // drops the whole record instead (see touch in wsl-cdp-drive.mjs): the tab
    // is then never closed automatically, rather than closed with a follow-up
    // in it that nothing saved.
    clearReleased(id) {
      if (okId(id)) unlinkReleased(id);
    },
    // A drive or `hold` takes a release back in two steps: a fresh token first,
    // then the marker removed. markReleased reads the token before publishing
    // its marker and again after, so a drive that began in between, even one
    // whose removal ran before the marker existed, is still seen.
    cancelRelease(id) {
      if (!okId(id)) return;
      writeAtomic(file(id, "cancel"), `${randomUUID()}\n`);
      unlinkReleased(id);
    },
    // Release a tab. The clock restarts before the marker is visible, so no
    // sweep sees an old use together with a new release; a sweep that read the
    // old use first finds it changed when it looks again after claiming the
    // tab. True when the release stands, false when a drive or hold began while
    // it was being made and it was withdrawn. `beforePublish` runs just before
    // the marker is written, so a test can stand in for a drive at that moment.
    markReleased(id, after, now, beforePublish = () => {}) {
      if (!okId(id) || !Number.isInteger(after) || after < 0 || after > 999_999_999) return false;
      const token = cancelToken(id);
      utimesSync(file(id, "json"), now, now);
      beforePublish();
      writeAtomic(file(id, "released"), `${after}\n`);
      if (cancelToken(id) === token) return true;
      unlinkReleased(id);
      return false;
    },
    setLanded(id, url) {
      if (!okId(id) || !url) return;
      try {
        writeFileSync(file(id, "landed"), `${String(url).slice(0, 4000)}\n`, { flag: "wx" });
      } catch {
        // Already recorded: the first read's answer stands.
      }
    },
    // The tab was just used through the CLI.
    used(id, now) {
      if (okId(id)) utimesSync(file(id, "json"), now, now);
    },
    drop(id) {
      if (!okId(id)) return;
      for (const ext of ["json", ...FLAGS, "released", "cancel", "landed", "relinked", "claim"]) remove(file(id, ext));
    },
    // Move a record to the id its tab came back under after the browser
    // discarded it (see relinkPlan). The caller holds a claim on `to`. The new
    // record is created only if `to` has none, so a record `open` made for a
    // tab of its own in the meantime stands. Its last use is the old one's: a
    // discard is not a use. Then the markers follow, then the old record goes.
    // True when moved.
    relink(from, to, at) {
      if (!okId(from) || !okId(to) || from === to) return false;
      const rec = readJson(file(from, "json"));
      const used = mtime(file(from, "json"));
      if (!rec || rec.id !== from || used === null) return false;
      const target = file(to, "json");
      const tmp = `${target}.${process.pid}.tmp`;
      try {
        writeFileSync(tmp, `${JSON.stringify({ ...rec, id: to })}\n`);
        utimesSync(tmp, used, used);
        linkSync(tmp, target); // fails when `to` already has a record
      } catch {
        return false;
      } finally {
        remove(tmp);
      }
      for (const flag of FLAGS) {
        const at0 = mtime(file(from, flag));
        if (at0 !== null) touchFile(file(to, flag), at0);
      }
      for (const ext of ["released", "landed", "cancel"]) {
        try {
          writeAtomic(file(to, ext), readFileSync(file(from, ext), "utf8"));
        } catch {
          // Not there.
        }
      }
      writeAtomic(file(to, "relinked"), `${from} ${at}\n`);
      this.drop(from);
      return true;
    },
    // What the last sweep saw: { at, pages: { id: { url, title } } }, or null.
    look() {
      const v = readJson(join(dir, "look.json"));
      return v && v.pages && typeof v.pages === "object" ? v : null;
    },
    writeLook(look) {
      writeAtomic(join(dir, "look.json"), `${JSON.stringify(look)}\n`);
    },
    // Take a tab for the length of one reload or close, so two calls made at
    // the same moment cannot both act on it. The claim appears whole, with its
    // holder's name in it, or not at all. `afterLook` runs between finding a
    // dead claim and removing it, so a test can stand in for a second caller.
    claim(id, now, afterLook = () => {}) {
      if (!okId(id)) return false;
      const path = file(id, "claim");
      const tmp = `${path}.${process.pid}.tmp`;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          writeFileSync(tmp, `${process.pid} ${procStart(process.pid) || "-"}\n`);
          utimesSync(tmp, now, now);
          linkSync(tmp, path); // fails when a claim is already there
          return true;
        } catch {
          const seen = readClaim(path);
          if (!seen) continue; // released between the two calls: try once more
          if (claimHolds(seen, now)) return false;
          afterLook();
          if (!clearDeadClaim(path, seen.text)) return false;
        } finally {
          remove(tmp);
        }
      }
      return false;
    },
    claimed(id, now) {
      const seen = okId(id) ? readClaim(file(id, "claim")) : null;
      return Boolean(seen) && claimHolds(seen, now);
    },
    release(id) {
      if (okId(id)) remove(file(id, "claim"));
    },
    owners() {
      const owners = new Map();
      let names = [];
      try {
        names = readdirSync(ownersDir);
      } catch {
        return owners;
      }
      for (const name of names) {
        if (!name.endsWith(".json")) continue;
        const o = readJson(join(ownersDir, name));
        if (o && typeof o.at === "number") owners.set(name.slice(0, -5), o);
      }
      return owners;
    },
    // A session's calls refresh its entry, so "has not called for six hours"
    // can be told apart from "its process id changed". At most once a minute.
    beat(ident, now) {
      const path = join(ownersDir, `${ident.owner}.json`);
      const cur = readJson(path);
      if (cur && cur.pid === ident.pid && cur.start === ident.start && Math.abs(now - cur.at) < 60) return;
      writeAtomic(path, `${JSON.stringify({ pid: ident.pid, start: ident.start, at: now })}\n`);
    },
    // True when no sweep has run within `every` seconds; claims the turn.
    sweepDue(now, every) {
      const stamp = join(dir, "sweep.stamp");
      const at = mtime(stamp);
      if (at !== null && Math.abs(now - at) < every) return false;
      touchFile(stamp, now);
      return true;
    },
    log(line) {
      appendFileSync(join(root, "tabs.log"), `${new Date().toISOString()} ${line}\n`);
    },
  };
}

// One tab-separated line per automatic close or reuse, so "where did my tab
// go" has an answer: what was done, the tab, its owner, why, its address and
// its title. Tabs and newlines are squeezed out of the free-text fields.
export function logLine(action, { id, owner, reason, url, title }) {
  return [action, id, owner || "-", cleanLine(reason), cleanLine(url), cleanLine(title)].join("\t");
}
// One line of free text from a page (an address, a title) for a log or a
// file header: no tabs, line breaks or other control characters, at most 300.
export function cleanLine(s) {
  return String(s ?? "")
    .replace(/[\x00-\x1F\x7F]+/g, " ")
    .slice(0, 300);
}

function sameUrl(a, b) {
  if (!a || !b) return false;
  return a === b || `${a}/` === b || a === `${b}/`;
}
// Does the tab still show the page it was opened on? `landed` is the address
// seen the first time the tab was read, which covers a redirect on the way in.
// A page that has since gone somewhere else was taken there by someone, and is
// no longer "the page at this address".
export function atOpenedUrl(rec, page) {
  return sameUrl(page.url, rec.url) || sameUrl(page.url, rec.landed);
}

// Which of the caller's own tabs may `open URL` reload instead of opening a new
// one? Only a tab this owner opened on this very address, that the CLI has
// read and never driven, is not held, still shows that page, and has been left
// alone for a moment. The most recently used wins. A tab that was opened and
// never read through the CLI is left out: something else may be driving it.
export function pickReuse({ recs, pages, owner, url, now, cfg, globs }) {
  if (!cfg.reuse || matchesHold(url, globs)) return null;
  let best = null;
  for (const rec of recs.values()) {
    if (rec.owner !== owner || !rec.read || rec.driven || rec.held || rec.ephemeral) continue;
    // A tab the browser discarded since its last use answers nothing until a
    // person brings it back, so a reload in it would only use up open's wait.
    if (stillDiscarded(rec)) continue;
    if (!sameUrl(rec.url, url)) continue;
    const page = pages.get(rec.id);
    if (!page || !atOpenedUrl(rec, page) || matchesHold(page.url, globs)) continue;
    if (now - rec.used < cfg.reuseFloor) continue;
    if (!best || rec.used > best.used) best = rec;
  }
  return best;
}

// Which tab do eval, text, screenshot and upload act in when the caller names
// none? It used to be the first page in /json/list, the tab last opened or brought
// to the front by anyone: one session's call moved into another's tab the
// moment that tab opened (measured 2026-12-14, hov-stack#1387). Now it is the caller's own
// newest tab: one it opened through the CLI that is still open, never a
// `read`'s own tab, which closes when the read ends. `pages` is in /json/list
// order, which settles a tie. Returns the page and how many of the caller's
// tabs are open, or null when none is.
export function pickDefault({ recs, pages, owner }) {
  let best = null;
  let count = 0;
  for (const page of pages) {
    const rec = recs.get(page.id);
    if (!rec || rec.owner !== owner || rec.ephemeral) continue;
    count += 1;
    if (!best || rec.opened > best.rec.opened) best = { page, rec };
  }
  return best ? { page: best.page, count } : null;
}

// A tab the browser discards to save memory comes back under a new id, showing
// the same address and title, and answers nothing until a person shows it
// again (measured on Chrome, 2026-12-05). Its old id is gone from the list, so
// its record would be dropped as a closed tab's, and the tab, with no record,
// would never be closed by any rule. On 2026-12-05 that was 12 of 26 open tabs.
//
// Each group is one missing record and the pages it may have become: pages
// with no record that the last sweep did not see, showing the address the
// record's tab showed in that look. A record that was not in the look is left
// out, and is dropped as before. So is one whose address in the look was also
// shown by any other page that is gone now, with a record or without: a
// person's tab there, discarded at the same time, would come back just as
// silent, and nothing would say which was which. Which page, if any, is the
// discarded tab is the caller's to find out by asking each one, since nothing
// in the list says.
export function relinkGroups({ recs, pages, look }) {
  const prev = look && look.pages && typeof look.pages === "object" ? look.pages : null;
  if (!prev) return [];
  const gone = new Map();
  for (const [id, seen] of Object.entries(prev)) {
    if (pages.has(id) || !seen || typeof seen.url !== "string" || !seen.url) continue;
    gone.set(seen.url, (gone.get(seen.url) || 0) + 1);
  }
  const byUrl = new Map();
  for (const rec of recs.values()) {
    if (pages.has(rec.id) || rec.ephemeral) continue;
    const seen = prev[rec.id];
    if (!seen || typeof seen.url !== "string" || !seen.url) continue;
    if (!byUrl.has(seen.url)) byUrl.set(seen.url, { url: seen.url, from: [], to: [] });
    byUrl.get(seen.url).from.push(rec.id);
  }
  for (const [id, page] of pages) {
    if (recs.has(id) || prev[id]) continue;
    const g = byUrl.get(page.url);
    if (g) g.to.push(id);
  }
  return [...byUrl.values()]
    .filter((g) => g.from.length === 1 && gone.get(g.url) === 1 && g.to.length > 0)
    .map((g) => ({ url: g.url, from: g.from[0], to: g.to, seen: prev[g.from[0]] }));
}

// Whether a record the sweep followed from a discarded id has stayed unused
// since: then its tab is still discarded, as far as anything here knows, and
// answers nothing. Once used through the CLI it was shown and answered, and a
// later silence is something else (a page blocked on a dialog does that too).
export function stillDiscarded(rec) {
  return Boolean(rec && rec.relinked) && rec.relinked.at >= rec.used;
}

// Which recorded tabs are safe to close, and why. Records whose tab is already
// gone are returned in `drop`.
//
//   read        only ever read, still on the page it was opened on, unused for
//               idleRead: opening the address again gets the same thing
//   superseded  used, still on the page it was opened on, and its session has
//               since opened that address in a newer tab and left this one
//               unused for idleRead. This is the driven tab of a round of work
//               that is over: the session took a fresh one for the next round.
//   gone        its session's process is gone and has not called for ownerGrace
//   stale       nobody has used it through the CLI for idleMax
//   released    someone said what it holds is saved (`release`), and it has sat
//               unused for the seconds they gave, or its session has released
//               keepReleased newer tabs since and this one has sat unused for
//               reuseFloor. This is the only way a held tab is ever closed
//               automatically. Until then a released held tab is kept, as if
//               held; a released tab that is not held can still go earlier
//               under the rules above.
//   sign-in     showing a sign-in page, unused for idleSignIn, and not held:
//               no pattern holds a sign-in page (see isHeld), only `hold` or a
//               conversation seen in the tab earlier
//   saved       held and not released, unused for saveIdle, when that is set:
//               the caller saves the page's text first, and keeps the tab if
//               it cannot (`save: true`)
//
// Never offered: a held tab that is not released, whoever owns it and however
// long it has sat, unless saveIdle is set; a tab in `active`, the ones showing in a browser window
// right now (a person may be looking at them); and the browser's last page tab
// (closing it can exit the browser). `kept.heldGone` counts the held tabs whose
// session is gone, so a person can be told they exist. Closing those is a
// person's call.
//
// A close of a tab showing a sign-in page carries `signIn: true`, whatever its
// reason: no pattern held it only because of that page, and the page can move
// on between this look and the close, so the caller looks at it once more. A
// close for the released count carries `capped: true`: a newer released tab
// may since have closed or had its release taken back, either of which can
// bring this one back inside the count, so the caller counts again.
export function sweepPlan({ recs, pages, owners, now, cfg, globs, signIn = BUILT_IN_SIGNIN, active = new Set(), alive = ownerAlive }) {
  const drop = [];
  let close = [];
  const kept = { held: 0, heldGone: 0 };
  const key = (rec) => `${rec.owner}\n${rec.url}`;
  const newest = new Map(); // owner + address -> when that owner last opened it
  for (const rec of recs.values()) {
    if (!pages.has(rec.id) || rec.ephemeral) continue;
    if (!newest.has(key(rec)) || rec.opened > newest.get(key(rec))) newest.set(key(rec), rec.opened);
  }
  const surplus = surplusReleased({ recs, pages, cfg, globs, signIn });
  const gone = (rec, idle) => {
    if (idle < cfg.ownerGrace) return null;
    const o = owners.get(rec.owner);
    const lastCall = o ? o.at : rec.used;
    return now - lastCall >= cfg.ownerGrace && !alive(o, rec.owner) ? `its session is gone (no call for ${fmtAge(now - lastCall)})` : null;
  };
  for (const rec of recs.values()) {
    const page = pages.get(rec.id);
    if (!page) {
      drop.push(rec.id);
      continue;
    }
    const idle = now - rec.used;
    const held = isHeld(rec, page, globs, signIn);
    const released = isReleased(rec);
    if (held && !released) {
      if (cfg.saveIdle > 0 && idle >= cfg.saveIdle && !active.has(rec.id)) {
        close.push({ id: rec.id, reason: `held, unused for ${fmtAge(idle)}; its text was saved first`, idle, rec, page, signIn: false, capped: false, save: true });
        continue;
      }
      kept.held += 1;
      if (gone(rec, idle)) kept.heldGone += 1;
      continue;
    }
    if (active.has(rec.id)) continue;
    let reason = null;
    let capped = false;
    const onSignIn = matchesHold(page.url, signIn);
    if (released && idle >= rec.released) {
      reason = `released, unused for ${fmtAge(idle)}`;
    } else if (released && surplus.has(rec.id) && idle >= cfg.reuseFloor) {
      reason = `released, and its session has released ${cfg.keepReleased} newer tab${cfg.keepReleased === 1 ? "" : "s"} since`;
      capped = true;
    } else if (held) {
      // Released, but not unused for long enough yet.
      continue;
    } else if (rec.ephemeral) {
      if (idle >= cfg.ephemeral) reason = "left behind by a read that was interrupted";
    } else if (onSignIn) {
      if (idle >= cfg.idleSignIn) reason = `on a sign-in page, unused for ${fmtAge(idle)}`;
    } else if (idle >= cfg.idleRead && atOpenedUrl(rec, page)) {
      if (rec.read && !rec.driven) reason = `only read, unused for ${fmtAge(idle)}`;
      else if ((rec.read || rec.driven) && newest.get(key(rec)) > rec.opened) {
        reason = `its session opened this address again since, unused for ${fmtAge(idle)}`;
      }
    }
    if (!reason) reason = gone(rec, idle);
    if (!reason && idle >= cfg.idleMax) reason = `unused for ${fmtAge(idle)}`;
    if (reason) close.push({ id: rec.id, reason, idle, rec, page, signIn: onSignIn, capped });
  }
  if (close.length && close.length >= pages.size) {
    // Keep the one used most recently.
    const keep = close.reduce((a, b) => (a.rec.used >= b.rec.used ? a : b));
    close = close.filter((c) => c !== keep);
  }
  return { drop, close, kept };
}

// The released tabs past each session's newest keepReleased, by last use. Only
// held released tabs are counted, the chats a follow-up could go into: a
// released page of any other kind closes under the other rules, and counting
// it would push a saved chat out early.
export function surplusReleased({ recs, pages, cfg, globs, signIn = BUILT_IN_SIGNIN }) {
  const byOwner = new Map();
  for (const rec of recs.values()) {
    const page = pages.get(rec.id);
    if (!page || !isReleased(rec) || !isHeld(rec, page, globs, signIn)) continue;
    byOwner.set(rec.owner, [...(byOwner.get(rec.owner) || []), rec]);
  }
  const surplus = new Set();
  for (const list of byOwner.values()) {
    list.sort((a, b) => b.used - a.used || b.opened - a.opened);
    for (const rec of list.slice(cfg.keepReleased)) surplus.add(rec.id);
  }
  return surplus;
}

// The note `open` writes to stderr when a session is stacking tabs up. Agents
// read what the commands they run print, so this reaches them at the moment
// they open one more.
export function nudge({ recs, pages, owner, url, now, newId, globs = holdGlobs({}), signIn = BUILT_IN_SIGNIN, saveIdle = 0 }) {
  // A released tab is already on its way out, so it is not counted.
  const live = [...recs.values()].filter((r) => r.owner === owner && r.id !== newId && pages.has(r.id) && !r.ephemeral && !isReleased(r));
  const heldNow = (r) => isHeld(r, pages.get(r.id), globs, signIn);
  const mine = live.filter((r) => !heldNow(r));
  const describe = (r) => `${r.id} (${r.driven ? "driven" : r.read ? "read" : "opened"}, unused ${fmtAge(now - r.used)})`;
  const oldestFirst = (a, b) => a.used - b.used;
  const same = mine.filter((r) => sameUrl(r.url, url)).sort(oldestFirst);
  if (same.length) {
    const shown = same.slice(0, 5);
    const more = same.length > shown.length ? ` and ${same.length - shown.length} more` : "";
    return (
      `wsl-cdp: this session already has ${same.length} other tab${same.length === 1 ? "" : "s"} on this address: ${shown.map(describe).join(", ")}${more}\n` +
      `wsl-cdp: close the ones it is done with: wsl-cdp close ${shown.map((r) => r.id).join(" ")}`
    );
  }
  if (mine.length + 1 >= 12) {
    const shown = [...mine].sort(oldestFirst).slice(0, 5);
    return (
      `wsl-cdp: this session now has ${mine.length + 1} tabs open (list: wsl-cdp tabs --mine --long)\n` +
      `wsl-cdp: close the ones it is done with, oldest first: wsl-cdp close ${shown.map((r) => r.id).join(" ")}`
    );
  }
  // Held tabs are not closed for the session unless it releases them (or, where
  // WSL_CDP_TAB_SAVE_IDLE is set, they sit unused that long), so past a
  // handful it is told how many of its own it is keeping. Whether one is
  // finished with is its call.
  const heldMine = live.filter(heldNow).sort(oldestFirst);
  if (heldMine.length + 1 >= 8) {
    const why = saveIdle > 0
      ? `pages that are lost when closed: nothing closes them for you until unused for ${fmtAge(saveIdle)}, and then their text is saved first`
      : "pages that are lost when closed, so nothing closes them for you";
    return (
      `wsl-cdp: this session is keeping ${heldMine.length + 1} held tabs open (${why})\n` +
      `wsl-cdp: when what you need from one is saved, close it (wsl-cdp close ID), or let it close once unused for ${fmtAge(DEFAULTS.idleReleased)} (wsl-cdp release ID). Oldest: ${heldMine.slice(0, 5).map(describe).join(", ")}`
    );
  }
  return null;
}

export function fmtAge(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 90) return `${s}s`;
  if (s < 90 * 60) return `${Math.round(s / 60)}m`;
  if (s < 48 * 3600) return `${Math.round(s / 3600)}h`;
  return `${Math.round(s / 86400)}d`;
}
