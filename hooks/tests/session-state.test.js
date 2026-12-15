'use strict';
/**
 * Tests for ../lib/session-state.js, the per-session state file and its
 * cross-process lock that loop-guard.js and peer-loop-guard.js share.
 *
 * These tests lived in fanout-admission.test.js until that hook was deleted
 * (issue #1428); the lib was extracted for it in #1284 and the review rounds
 * named below are rounds of that work (PR #1294). The unit and lock tests are
 * moved as they were. The two tests at the end used to drive the lock through
 * the deleted hook's Task path; they now call updateState() directly, with
 * the same options and the same assertions on what is recorded.
 */
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { mkTmp, rmTmp } = require('./lib/harness');
const { sessionKey, loadState, saveState, updateState, acquireLock, releaseLock, reapStaleLock } = require('../lib/session-state.js');

// session-state.js (shared lib, extracted from loop-guard.js for #1284)

test('session-state: sessionKey uses session_id, falls back to ppid when absent', () => {
  assert.strictEqual(sessionKey({ session_id: 'abc123' }), 'abc123');
  assert.strictEqual(sessionKey({}), `unknown-${process.ppid}`);
  assert.strictEqual(sessionKey(null), `unknown-${process.ppid}`);
});

test('session-state: loadState returns the default state when no file exists yet', () => {
  const dir = mkTmp('sstate-');
  try {
    const { state, file } = loadState(dir, 'fresh-sid', { defaultState: { count: 0 } });
    assert.deepStrictEqual(state, { count: 0 });
    assert.strictEqual(file, path.join(dir, 'fresh-sid.json'));
    assert.ok(fs.existsSync(dir), 'loadState must create the state dir');
  } finally {
    rmTmp(dir);
  }
});

test('session-state: saveState + loadState round-trips via atomic temp+rename', () => {
  const dir = mkTmp('sstate-');
  try {
    const { file } = loadState(dir, 'sid-a', { defaultState: {} });
    assert.strictEqual(saveState(file, { count: 7, note: 'x' }), true);
    assert.ok(!fs.existsSync(`${file}.${process.pid}.tmp`), 'temp file must be renamed away, not left behind');
    const reloaded = loadState(dir, 'sid-a', { defaultState: {} }).state;
    assert.deepStrictEqual(reloaded, { count: 7, note: 'x' });
  } finally {
    rmTmp(dir);
  }
});

test('session-state: self-reaps OTHER stale sessions but never its own file', () => {
  const dir = mkTmp('sstate-');
  try {
    const staleFile = path.join(dir, 'stale-other.json');
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(staleFile, '{}');
    const ownFile = path.join(dir, 'me.json');
    fs.writeFileSync(ownFile, JSON.stringify({ count: 42 }));
    const longAgoSec = Date.now() / 1000 - 3600;
    fs.utimesSync(staleFile, longAgoSec, longAgoSec);
    fs.utimesSync(ownFile, longAgoSec, longAgoSec); // own file has a stale mtime too
    const { state } = loadState(dir, 'me', { reapOlderThanMs: 1000, defaultState: {} });
    assert.ok(!fs.existsSync(staleFile), 'a stale OTHER session file must be reaped');
    assert.ok(fs.existsSync(ownFile), 'the live session own file must never be reaped, regardless of mtime');
    assert.strictEqual(state.count, 42, 'own state must load unchanged, not reset by the reap pass');
  } finally {
    rmTmp(dir);
  }
});

test('session-state: saveState fails closed (returns false, never throws) when the dir is gone', () => {
  const dir = mkTmp('sstate-');
  rmTmp(dir); // remove the dir out from under the write
  assert.strictEqual(saveState(path.join(dir, 'x.json'), { a: 1 }), false);
});

// Round 4 (adversarial review of PR #1294, e8d50fd) finding 1: the pre-fix
// reapStaleLock()/releaseLock() identified a lock by the lock DIRECTORY's
// mtime alone, with no way to attribute it to a specific holder. Adapted
// from the coordinator-supplied reproduction at
// tmp-scratch-1294-lockrace/steal-repro.js (a different worktree, read-only
// reference), rewritten against the REAL exported session-state.js
// functions with the fix's owner-record fencing (pid + random token).

test('round 4 finding 1: acquireLock() does not let a second caller steal a stale-mtime lock whose owner PID is still alive, and releaseLock() refuses a stale/mismatched token', () => {
  const dir = mkTmp('sstate-lockrace-sync-');
  const lockDir = path.join(dir, '.sess-steal.lock');

  // "Process A" acquires the lock normally -- its owner record's pid is
  // this very test process's own pid, which is alive for the rest of the
  // test by construction.
  const tokenA = acquireLock(lockDir);
  assert.ok(tokenA, 'A must acquire the lock and receive a fencing token');

  // Backdate the lock dir's mtime well past LOCK_STALE_MS (5000ms) while A
  // still holds it -- steal-repro.js's exact technique for simulating "A is
  // merely slow", not crashed.
  const longAgoSec = Date.now() / 1000 - 6;
  fs.utimesSync(lockDir, longAgoSec, longAgoSec);

  // On e8d50fd, reapStaleLock() reaped on this stale mtime ALONE and let a
  // second acquireLock() call steal A's still-live lock immediately. With
  // the fix, A's owner record names a live pid, so reaping must be refused
  // and this second attempt must spin out and fail.
  const tokenB = acquireLock(lockDir);
  assert.strictEqual(tokenB, null, 'a second caller must NOT be able to steal a lock whose owner pid is still alive, however stale its mtime reads');
  assert.strictEqual(fs.existsSync(lockDir), true, "A's lock must still be standing after the failed steal attempt");

  // A releases its own lock with its own token -- must succeed.
  assert.strictEqual(releaseLock(lockDir, tokenA), true);
  assert.strictEqual(fs.existsSync(lockDir), false);

  // The lock is now genuinely free. A later caller (call it C) legitimately
  // acquires a brand-new lock with its own, different token.
  const tokenC = acquireLock(lockDir);
  assert.ok(tokenC, 'C must be able to acquire the lock once it is genuinely free');
  assert.notStrictEqual(tokenC, tokenA, "C's lock must carry its OWN token, never reuse A's");

  // A's stale token (e.g. a delayed finally{} block from a caller that
  // thinks it still holds the ORIGINAL lock) must never be able to destroy
  // C's legitimately-held, unrelated current lock.
  assert.strictEqual(releaseLock(lockDir, tokenA), false, "a stale token must never release a DIFFERENT holder's current lock");
  assert.strictEqual(fs.existsSync(lockDir), true, "C's lock must still be standing after A's stale release attempt");

  assert.strictEqual(releaseLock(lockDir, tokenC), true);
  assert.strictEqual(fs.existsSync(lockDir), false);

  rmTmp(dir);
});

test('round 4 finding 1: reapStaleLock() reaps a stale-mtime lock only once its owner pid is confirmed dead', () => {
  const dir = mkTmp('sstate-lockrace-dead-');
  const lockDir = path.join(dir, '.sess-dead.lock');
  const token = acquireLock(lockDir);
  assert.ok(token);

  // A pid that is guaranteed to be dead BY THE TIME this line runs: spawnSync
  // blocks until the child has fully exited, so its pid is free again the
  // instant it returns (the standard "recently-dead pid" technique -- pid
  // reuse within a single synchronous test is not a realistic race here).
  const dead = require('node:child_process').spawnSync(process.execPath, ['-e', '']);
  const deadPid = dead.pid;
  fs.writeFileSync(path.join(lockDir, 'owner.json'), JSON.stringify({ pid: deadPid, token, acquiredAt: Date.now() }));

  const longAgoSec = Date.now() / 1000 - 6;
  fs.utimesSync(lockDir, longAgoSec, longAgoSec);

  reapStaleLock(lockDir);
  assert.strictEqual(fs.existsSync(lockDir), false, 'a stale-mtime lock whose owner pid is confirmed dead must be reaped');

  rmTmp(dir);
});

test(
  'round 4 finding 1: two REAL concurrent processes -- B does not reap A\'s live-but-mtime-stale lock, and both updates persist (no lost update), adapted from tmp-scratch-1294-lockrace/steal-repro.js',
  { timeout: 8000 },
  async () => {
    const dir = mkTmp('sstate-lockrace-real-');
    const sid = 'sess-steal-real';
    const lockDir = path.join(dir, `.${sid}.lock`);
    const signalFile = path.join(dir, 'a-locked.signal');
    const aResultFile = path.join(dir, 'a-result.json');
    const bResultFile = path.join(dir, 'b-result.json');
    const sessionStateModule = path.join(__dirname, '..', 'lib', 'session-state.js');
    const cp = require('node:child_process');

    const procAScript = `
      const { acquireLock, releaseLock, loadState, saveState } = require(${JSON.stringify(sessionStateModule)});
      const fs = require('fs');
      const token = acquireLock(${JSON.stringify(lockDir)});
      if (!token) { fs.writeFileSync(${JSON.stringify(aResultFile)}, JSON.stringify({ token: false })); process.exit(0); }
      const { state, file } = loadState(${JSON.stringify(dir)}, ${JSON.stringify(sid)}, { defaultState: { spawns: [] } });
      state.spawns.push('A');
      fs.writeFileSync(${JSON.stringify(signalFile)}, 'locked');
      // Hold the lock for 200ms while A is genuinely alive and mid-critical-section
      // -- long enough for the parent to backdate the lock's mtime and launch B.
      const until = Date.now() + 200;
      while (Date.now() < until) { /* hold */ }
      saveState(file, state);
      const released = releaseLock(${JSON.stringify(lockDir)}, token);
      fs.writeFileSync(${JSON.stringify(aResultFile)}, JSON.stringify({ token: true, released }));
    `;

    const procA = cp.spawn(process.execPath, ['-e', procAScript], { stdio: ['ignore', 'ignore', 'inherit'] });

    const waitUntil = Date.now() + 2000;
    while (!fs.existsSync(signalFile) && Date.now() < waitUntil) {
      /* bounded spin -- A should signal within milliseconds */
    }
    assert.ok(fs.existsSync(signalFile), 'process A must acquire the lock and signal within the 2s bound');

    // steal-repro.js's exact technique: backdate the lock's mtime past
    // LOCK_STALE_MS while A is still genuinely holding (and using) it.
    const longAgoSec = Date.now() / 1000 - 6;
    fs.utimesSync(lockDir, longAgoSec, longAgoSec);

    const procBScript = `
      const { acquireLock, releaseLock, loadState, saveState } = require(${JSON.stringify(sessionStateModule)});
      const fs = require('fs');
      const token = acquireLock(${JSON.stringify(lockDir)});
      const result = { gotToken: !!token };
      if (token) {
        const { state, file } = loadState(${JSON.stringify(dir)}, ${JSON.stringify(sid)}, { defaultState: { spawns: [] } });
        state.spawns.push('B');
        saveState(file, state);
        result.released = releaseLock(${JSON.stringify(lockDir)}, token);
      }
      fs.writeFileSync(${JSON.stringify(bResultFile)}, JSON.stringify(result));
    `;

    // B's own acquireLock() call spins internally for up to ~500ms -- that
    // blocks only the CHILD process, so running it via spawnSync here does
    // not block A, which is a separate, already-running process.
    cp.spawnSync(process.execPath, ['-e', procBScript], { stdio: ['ignore', 'ignore', 'inherit'] });

    await new Promise((resolve) => procA.once('exit', resolve));

    const aResult = JSON.parse(fs.readFileSync(aResultFile, 'utf8'));
    const bResult = JSON.parse(fs.readFileSync(bResultFile, 'utf8'));

    assert.strictEqual(aResult.token, true, 'A must have acquired its lock normally');
    assert.strictEqual(aResult.released, true, 'A must release its own lock with its own token');
    // The core finding 1 assertion: on e8d50fd, reapStaleLock() checked
    // mtime alone, so B's very first mkdir retry reaped and stole A's
    // still-live lock within ~10ms, long before A's 200ms hold elapsed.
    // With the fix, B's bounded spin must instead wait out A's ACTUAL
    // release and acquire its own, later, honestly-obtained lock.
    assert.strictEqual(bResult.gotToken, true, "B must eventually acquire the lock (by waiting for A's real release), not fail outright");
    assert.strictEqual(bResult.released, true);

    const finalFile = path.join(dir, `${sid}.json`);
    const final = JSON.parse(fs.readFileSync(finalFile, 'utf8'));
    assert.deepStrictEqual(
      final.spawns.slice().sort(),
      ['A', 'B'],
      "both A's and B's updates must persist -- neither is lost the way steal-repro.js demonstrated (final.spawns.length === 1)"
    );

    rmTmp(dir);
  }
);

// Round 6 (adversarial review of PR #1294, 72cb202) P2: acquireLock() does
// fs.mkdirSync(lockDir) then writeLockOwner()'s fs.writeFileSync as two
// back-to-back sync statements with nothing between them that can throw --
// the only way to land in that window is an external kill (SIGKILL/OOM/
// Ctrl-C). Pre-fix, the resulting ownerless lock dir was NEVER reapable
// (reapStaleLock()'s own comment: "wedge forever" was the accepted
// tradeoff) and loadState()'s general reap loop could not clear it either
// (fs.unlinkSync throws EISDIR on a directory, silently swallowed by the
// per-file try/catch). Neither existing lock test above constructs this
// state -- they cover "stale mtime, owner alive" and "owner confirmed
// dead", never "owner record never existed".

test('round 6 P2: reapStaleLock() reaps a stale-mtime lock whose owner record was never written (crash between mkdir and writeLockOwner)', () => {
  const dir = mkTmp('sstate-lockrace-noowner-');
  const lockDir = path.join(dir, '.sess-noowner.lock');
  // Simulate the exact on-disk state a crash lands in during acquireLock()'s
  // momentary mkdir-then-write-owner window: a lock dir exists with no
  // owner.json at all.
  fs.mkdirSync(lockDir);
  assert.strictEqual(fs.existsSync(path.join(lockDir, 'owner.json')), false, 'precondition: no owner record on disk');

  const longAgoSec = Date.now() / 1000 - 6; // past LOCK_STALE_MS (5000ms)
  fs.utimesSync(lockDir, longAgoSec, longAgoSec);

  reapStaleLock(lockDir);
  assert.strictEqual(fs.existsSync(lockDir), false, 'an old ownerless lock dir (a crash remnant) must now be reapable, not wedged forever');

  rmTmp(dir);
});

test('round 6 P2: reapStaleLock() does NOT reap a fresh ownerless lock dir -- the age gate is what keeps this safe, not the owner check', () => {
  const dir = mkTmp('sstate-lockrace-noowner-fresh-');
  const lockDir = path.join(dir, '.sess-noowner-fresh.lock');
  fs.mkdirSync(lockDir); // fresh mtime, no owner.json yet -- acquireLock()'s momentary window, caught mid-flight
  reapStaleLock(lockDir);
  assert.strictEqual(fs.existsSync(lockDir), true, 'a lock dir younger than LOCK_STALE_MS must never be reaped, ownerless or not -- age is the only thing that can distinguish a crash remnant from a live acquire truly in progress');
  rmTmp(dir);
});

test("round 6 P2: loadState()'s general reap loop removes a stale ownerless lock DIRECTORY instead of silently swallowing EISDIR", () => {
  const dir = mkTmp('sstate-reaploop-lockdir-');
  const lockDir = path.join(dir, '.orphan-sid.lock');
  fs.mkdirSync(lockDir); // ownerless -- the session that made it crashed and never comes back to retry this exact lock
  const longAgoSec = Date.now() / 1000 - 6;
  fs.utimesSync(lockDir, longAgoSec, longAgoSec);

  const ownFile = path.join(dir, 'me.json');
  fs.writeFileSync(ownFile, JSON.stringify({ count: 1 }));

  // Pre-fix: readdirSync sees the lock dir, the general reap loop tries
  // fs.unlinkSync on it, gets EISDIR, and the per-file try/catch swallows it
  // silently -- the directory survives forever, with no error surfaced.
  const { state } = loadState(dir, 'me', { reapOlderThanMs: 1000, defaultState: {} });

  assert.strictEqual(fs.existsSync(lockDir), false, "loadState()'s own general reap pass must be able to clear a stale ownerless lock dir left over from a session that crashed and never retries the lock");
  assert.strictEqual(state.count, 1, 'own state must still load unchanged alongside the directory reap');

  rmTmp(dir);
});

test("round 6 P2: loadState()'s general reap loop does not steal a lock whose owner pid is still alive, even past the caller's (much larger) reapOlderThanMs", () => {
  const dir = mkTmp('sstate-reaploop-livelock-');
  const lockDir = path.join(dir, '.live-sid.lock');
  const token = acquireLock(lockDir);
  assert.ok(token, 'precondition: lock genuinely acquired, owner is this live test process');

  const longAgoSec = Date.now() / 1000 - 6;
  fs.utimesSync(lockDir, longAgoSec, longAgoSec);

  loadState(dir, 'someone-else', { reapOlderThanMs: 1000, defaultState: {} });

  assert.strictEqual(fs.existsSync(lockDir), true, "a live owner's lock dir must survive loadState()'s general reap pass even when its mtime alone looks old past the caller's reapOlderThanMs");

  releaseLock(lockDir, token);
  rmTmp(dir);
});


// Round 2 finding 7 (adversarial review of PR #1294): updateState()'s own
// fs.mkdirSync(stateDir, {recursive: true}) was the one unguarded call left
// in the module -- on EACCES (e.g. an unwritable parent dir, state dir not
// yet created) it threw straight through its caller: exit 1, empty stdout,
// no decision, a hook crash rather than a fail-open pass-through. Reproduced
// with a state dir whose PARENT is chmod 0500 and which does not exist yet
// (unwritable-dir coverage that pre-creates the state dir before chmodding
// it never reaches this line).

test("round 2 finding 7: updateState() survives (does not throw) when the state dir's PARENT is unwritable and the dir does not exist yet", () => {
  const home = mkTmp('sstate-r2f7-');
  const parent = path.join(home, '.claude');
  try {
    fs.mkdirSync(parent, { recursive: true });
    fs.chmodSync(parent, 0o500); // r-x: updateState's own mkdirSync(stateDir) must fail here
    let unwritable = true;
    try {
      fs.accessSync(parent, fs.constants.W_OK); // root ignores the mode bits
      unwritable = false;
    } catch {
      /* the usual case */
    }
    const stateDir = path.join(parent, '.state');
    let result;
    assert.doesNotThrow(() => {
      result = updateState(stateDir, 'sess-r2-f7', { defaultState: { spawns: [] } }, (state) => {
        state.spawns.push(1);
        return state;
      });
    }, 'no exception may escape updateState()');
    assert.deepStrictEqual(result.state.spawns, [1], 'the caller still gets its mutated state back');
    if (unwritable) assert.strictEqual(result.persisted, false, 'nothing can have been written under an unwritable parent');
  } finally {
    fs.chmodSync(parent, 0o700); // restore so cleanup can remove it
    rmTmp(home);
  }
});

// P2 regression (adversarial review of PR #1294, reproduced live against
// ce0af4f): a read-modify-write across SEPARATE hook processes (one node
// process per tool call, exactly how Claude Code invokes PreToolUse hooks)
// lost updates under real concurrency -- 20 concurrent processes against
// ce0af4f's plain loadState()+saveState() pair were measured at 10-17 of 20
// recorded, not 20, across 3 repeated runs. Fixed via updateState(), a
// cross-process mkdir-based exclusive lock. Spawns 20 REAL child processes
// (not 20 in-process calls, which would never exercise the race) against one
// shared session id and state dir, each doing what the deleted hook's Task
// path did (push one entry onto state.spawns), then reads the persisted state
// file directly to assert every one of the 20 was recorded.

test('P2: 20 concurrent updateState() calls (separate processes, one session id) are all recorded, none lost to the race', async () => {
  const home = mkTmp('sstate-p2-');
  try {
    const stateDir = path.join(home, '.claude', '.state');
    const sid = 'sess-p2-concurrent';
    const sessionStateModule = path.join(__dirname, '..', 'lib', 'session-state.js');
    const cp = require('node:child_process');
    const N = 20;
    const goFile = path.join(home, 'go');
    const readyDir = path.join(home, 'ready');
    fs.mkdirSync(readyDir);
    // Each process loads the module, reports ready, then waits for one shared
    // start time, so all N reach updateState() together. Left to start when
    // node happens to finish loading, they overlap too rarely to test the lock.
    // The waits sleep rather than spin: N spinning processes starve each other
    // on a small runner until the lock's own 500ms wait budget runs out.
    const workerScript = `
      const fs = require('fs');
      const { updateState } = require(${JSON.stringify(sessionStateModule)});
      const nap = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
      fs.writeFileSync(${JSON.stringify(readyDir)} + '/' + process.pid, '');
      const giveUp = Date.now() + 30000;
      let startAt = 0;
      while (!startAt && Date.now() < giveUp) {
        try { startAt = Number(fs.readFileSync(${JSON.stringify(goFile)}, 'utf8')) || 0; } catch { /* not yet */ }
        if (!startAt) nap(2);
      }
      if (!startAt) process.exit(4);
      const hold = startAt - Date.now();
      if (hold > 0) nap(hold);
      const now = Date.now();
      const result = updateState(
        ${JSON.stringify(stateDir)},
        ${JSON.stringify(sid)},
        { reapOlderThanMs: 3600000, defaultState: { spawns: [] }, now },
        (state) => {
          const spawns = Array.isArray(state.spawns) ? state.spawns : [];
          spawns.push(process.pid);
          state.spawns = spawns;
          return state;
        }
      );
      process.exit(result.persisted ? 0 : 3);
    `;
    const exits = Array.from({ length: N }, () => new Promise((resolve) => {
      const child = cp.spawn(process.execPath, ['-e', workerScript], { stdio: ['ignore', 'ignore', 'inherit'] });
      child.once('exit', (code) => resolve(code));
    }));
    const readyBy = Date.now() + 25000;
    while (fs.readdirSync(readyDir).length < N && Date.now() < readyBy) {
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    assert.strictEqual(fs.readdirSync(readyDir).length, N, `all ${N} processes must report ready within the bound`);
    // Written whole under another name first: a process must never read a half-written start time.
    fs.writeFileSync(`${goFile}.tmp`, String(Date.now() + 150));
    fs.renameSync(`${goFile}.tmp`, goFile);
    const codes = await Promise.all(exits);
    assert.deepStrictEqual(codes, Array(N).fill(0), 'every process must persist its own update (exit 3: not persisted, 4: never saw the start time)');
    const stateFile = path.join(stateDir, `${sid}.json`);
    const state = JSON.parse(fs.readFileSync(stateFile, 'utf8'));
    assert.strictEqual(state.spawns.length, N, `expected all ${N} concurrent updates recorded, got ${state.spawns.length}`);
    assert.strictEqual(new Set(state.spawns).size, N, 'each of the 20 processes must appear once');
  } finally {
    rmTmp(home);
  }
});
