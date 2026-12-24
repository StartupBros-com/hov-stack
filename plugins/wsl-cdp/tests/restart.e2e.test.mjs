// Does a login survive a browser restart? Many sites sign you in with a cookie
// that has no expiry date, and a browser started again after a normal close
// deletes those unless wsl-cdp's launch switches say otherwise. This starts a
// throwaway headless Chrome with the switches `wsl-cdp print-launch` prints,
// signs in to a page made here, closes it normally, starts it again and looks
// at what the browser sends. The control does the same without the switches, so
// the test fails if it ever stops measuring anything.
//
// Brave needs a second switch, which no CI runner can show: cli.test.sh checks
// that it is passed. It starts no Windows browser and never touches a real one.
import { test } from "node:test";
import assert from "node:assert";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

const CLI = new URL("../wsl-cdp", import.meta.url).pathname;

function findChrome() {
  if (process.env.WSL_CDP_TEST_CHROME) return process.env.WSL_CDP_TEST_CHROME;
  for (const name of ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]) {
    for (const dir of (process.env.PATH || "").split(":")) {
      // A snap build cannot read a profile under /tmp, so it is passed over.
      if (dir.startsWith("/snap/")) continue;
      const p = path.join(dir, name);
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
const IN_CI = !!process.env.GITHUB_ACTIONS;
const skip = CHROME || IN_CI ? false : "no Chrome or Chromium found (set WSL_CDP_TEST_CHROME to run this test)";

async function waitFor(fn, ms, what) {
  const end = Date.now() + ms;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 100));
  }
}

// The switches `up` launches with, less the port and profile, which each run
// here sets for itself.
function launchSwitches(root) {
  const exe = path.join(root, "browser.exe");
  fs.writeFileSync(exe, "", { mode: 0o755 });
  fs.mkdirSync(path.join(root, "users", "test"), { recursive: true });
  const r = spawnSync(CLI, ["print-launch"], {
    env: { ...process.env, HOME: root, WSL_CDP_USERS_ROOT: path.join(root, "users"), WSL_CDP_WINUSER: "test", WSL_CDP_BROWSER: exe },
    encoding: "utf8",
    timeout: 60000,
  });
  assert.strictEqual(r.status, 0, r.stderr);
  const found = r.stdout.trim().split(/\s+/).filter((a) => a.startsWith("--") && !/^--(remote-debugging-port|user-data-dir|remote-allow-origins)=/.test(a));
  assert.ok(found.length > 3, `print-launch printed its switches: ${r.stdout}`);
  return found;
}

async function start(profile, switches) {
  const portFile = path.join(profile, "DevToolsActivePort");
  fs.rmSync(portFile, { force: true });
  const child = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-sandbox", "--disable-gpu", "--password-store=basic", ...switches], { stdio: "ignore" });
  const gone = new Promise((r) => child.once("exit", r));
  const port = await waitFor(() => {
    try {
      return fs.readFileSync(portFile, "utf8").split("\n")[0].trim() || null;
    } catch {
      return null;
    }
  }, 30000, "Chrome's DevToolsActivePort").catch((e) => {
    // Left running, it would keep the whole test run from ending.
    child.kill("SIGKILL");
    throw e;
  });
  const base = `http://127.0.0.1:${port}`;
  return {
    child,
    visit: (url) => fetch(`${base}/json/new?${encodeURIComponent(url)}`, { method: "PUT" }),
    // A normal close, as when a person closes the window.
    async close() {
      const { webSocketDebuggerUrl } = await (await fetch(`${base}/json/version`)).json();
      const ws = new WebSocket(webSocketDebuggerUrl);
      await new Promise((ok, no) => ((ws.onopen = ok), (ws.onerror = no)));
      ws.send(JSON.stringify({ id: 1, method: "Browser.close" }));
      const late = setTimeout(() => child.kill("SIGKILL"), 20000);
      const code = await gone;
      clearTimeout(late);
      assert.strictEqual(code, 0, "Chrome closed normally");
    },
  };
}

// The cookies the site gets from the browser after it was closed and reopened.
async function cookiesAfterRestart(root, name, switches) {
  const profile = path.join(root, name);
  fs.mkdirSync(profile);
  const seen = {};
  const site = http.createServer((req, res) => {
    // The switches may bring the login tab back, so only the first counts.
    if (!(req.url in seen)) seen[req.url] = req.headers.cookie || "";
    if (req.url === "/login") res.setHeader("set-cookie", ["login=1; HttpOnly; Path=/", "dated=1; Max-Age=86400; Path=/"]);
    res.setHeader("content-type", "text/html");
    res.end("<title>site</title>ok");
  });
  await new Promise((r) => site.listen(0, "127.0.0.1", r));
  const at = `http://127.0.0.1:${site.address().port}`;
  let browser;
  try {
    browser = await start(profile, switches);
    await browser.visit(`${at}/login`);
    await waitFor(() => "/login" in seen, 15000, "the login page to be asked for");
    await new Promise((r) => setTimeout(r, 500));
    await browser.close();
    browser = await start(profile, switches);
    await browser.visit(`${at}/account`);
    await waitFor(() => "/account" in seen, 15000, "the account page to be asked for");
    // Closed, not killed: a killed Chrome's helpers go on writing to the
    // profile while it is being deleted, and leave part of it behind.
    await browser.close();
    return seen["/account"].split("; ").sort();
  } finally {
    if (browser) browser.child.kill("SIGKILL");
    site.closeAllConnections();
    site.close();
  }
}

test("a login held in a cookie with no expiry date survives a restart", { skip }, async () => {
  if (!CHROME) throw new Error("::error::no Chrome or Chromium on this CI runner; the restart test may not skip in CI");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "wslcdp-restart-"));
  try {
    const switches = launchSwitches(root);
    const without = switches.filter((a) => !/^--(restore-last-session|disable-features=)/.test(a));
    assert.ok(without.length < switches.length, "the switches under test are in the launch line");
    // Both are over before the folder goes, even when one fails.
    const runs = await Promise.allSettled([cookiesAfterRestart(root, "kept", switches), cookiesAfterRestart(root, "control", without)]);
    for (const r of runs) if (r.status === "rejected") throw r.reason;
    const [kept, control] = runs.map((r) => r.value);
    assert.deepStrictEqual(control, ["dated=1"], "control: without the switches the login is gone");
    assert.deepStrictEqual(kept, ["dated=1", "login=1"], "with them it is still there");
  } finally {
    fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  }
});
