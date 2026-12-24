// wsl-cdp login against a real browser: a throwaway headless Chrome and sign-in
// pages served here over https, each case under its own made-up host name, which
// Chrome is told to look up on this machine. The login program is a script made
// here with a made-up login. It starts no Windows browser and never touches a
// real site or a real login.
import { test, before, after } from "node:test";
import assert from "node:assert";
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import https from "node:https";
import os from "node:os";
import path from "node:path";

const CLI = new URL("../wsl-cdp", import.meta.url).pathname;
const PASSWORD = "Str0ng-pass \"quoted\" & <odd>";
const CODE = "491736";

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

let browser;
let root;
let site;
let at;
let env;
const seen = []; // every request: { host, method, url, body }

const page = (body) => `<!doctype html><meta charset="utf-8"><title>site</title>${body}`;
const form = (body, button = "Sign in", attrs = 'method="post"') => page(`<form ${attrs}>${body}<button>${button}</button></form>`);
const USER = '<label>User <input name="user"></label>';
const PW = '<input type="password" name="pw" id="pw">';
const HOME = page('<h1>welcome</h1><a href="/logout">Sign out</a>');
// A script-driven form: it asks the server, then does `then`.
const app = (then, { fields = USER + PW, button = "Sign in" } = {}) => page(`<div id="app"><form onsubmit="event.preventDefault(); go(this)">${fields}<button>${button}</button></form></div>
  <script>const app = document.getElementById("app"); const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  async function go(f) { await fetch("/api", { method: "POST", body: new URLSearchParams(new FormData(f)) }); ${then} }</script>`);

// What each host serves by path, and where its forms lead. "/" when not named.
const SITES = {
  one: { "/login": form(`<input type="password" name="trap" style="display:none">${USER}${PW}<label><input type="checkbox" name="remember"> Remember me</label>`, "Submit"), next: { "/login": "/home" } },
  steps: {
    "/login": form('<input type="email" name="email" value="old@example.com" autocomplete="username">', "Continue"),
    "/password": form(PW, "Continue"),
    "/code": form('<input name="otp" autocomplete="one-time-code" inputmode="numeric">', "Verify"),
    next: { "/login": "/password", "/password": "/code", "/code": "/home" },
  },
  boxes: {
    "/login": form(USER + PW),
    "/code": page(`<form method="post" id="f">${[0, 1, 2, 3, 4, 5].map((i) => `<input name="d${i}" maxlength="1" size="1" aria-label="Verification code digit ${i + 1}">`).join("")}</form>
      <script>const b = [...document.querySelectorAll("input")]; b.forEach((e, i) => e.addEventListener("input", () => (i < 5 ? b[i + 1].focus() : document.getElementById("f").submit())))</script>`),
    next: { "/login": "/code", "/code": "/home" },
  },
  samepage: { "/login": form(`${USER}${PW}<input name="otp" aria-label="One-time code">`), next: { "/login": "/home" } },
  bare: { "/": page(`${USER}${PW}<div role="button" tabindex="0" onclick="fetch('/api', { method: 'POST', body: document.getElementById('pw').value }).then(() => (location = '/home'))">Log in</div>`) },
  social: { "/login": form(`<button name="via" value="google">Sign in with Google</button>${USER}${PW}`), next: { "/login": "/home" } },
  noget: { "/login": form(USER + PW, "Sign in", ""), next: { "/login": "/home" } },
  noget2: { "/login": page(`<form>${USER}${PW}<button type="button" onclick="this.form.submit()">Sign in</button></form>`), next: { "/login": "/home" } },
  noget3: { "/login": page(`<form onsubmit="event.stopPropagation()">${USER}${PW}<button formmethod="get">Sign in</button></form>`), next: { "/login": "/home" } },
  // Signed in already, so the user name is enough; and a page that only looks so.
  already: { "/login": form('<h1>Sign in</h1><input type="email" name="email">', "Next"), "/account": page('<h1>Your account</h1><a href="/logout" style="display:none">Sign out</a>'), next: { "/login": "/account" } },
  already2: { "/login": form('<h1>Sign in</h1><input type="email" name="email">', "Next"), "/land": page('<h1>Welcome</h1><a href="/login">Sign in</a><a href="/logout" style="display:none">Sign out</a>'), next: { "/login": "/land" } },
  guest: { "/start": page(`<form method="post" action="/guest">${USER}${PW}<button type="button" onclick="this.form.action = '/in'; this.form.submit()">Log in</button><button>Continue as guest</button></form>`), next: { "/in": "/home" } },
  // The code box comes up beside the password, on an address that says nothing.
  beside: { "/start": app("if (f.otp) location = '/home'; else { f.insertAdjacentHTML('beforeend', '<input name=otp autocomplete=one-time-code>'); f.querySelector('button').innerText = 'Verify'; }", { button: "Log in" }) },
  notice: { "/login": app("f.insertAdjacentHTML('afterend', '<p>Signing you in. Your password locks after 5 incorrect attempts.</p>'); await wait(3000); location = '/home';") },
  // Microsoft's way: a code offered first, the password two clicks away, then a
  // question, and an account page whose sign-out is inside a closed menu.
  asks: {
    "/login": form('<h1>Sign in</h1><input type="email" name="loginfmt">', "Next"),
    "/first": page(`<h1>Get a code to sign in</h1><form method="post"><button>Send code</button></form><div id="ways"><span role="button" tabindex="0" onclick="ways.innerHTML = '<div role=button tabindex=0>Email a code</div><div role=button tabindex=0 onclick=&quot;location=\\'/password\\'&quot;>Use your password</div>'">Other ways to sign in</span></div>`),
    "/password": form(PW, "Next"),
    "/stay": page('<form method="post"><div role="heading">Stay signed in?</div><button name="keep" value="no">No</button><input type="submit" name="keep" value="Yes"></form>'),
    "/account": page('<h1>Your account</h1><a href="/logout" style="display:none">Sign out</a>'),
    next: { "/login": "/first", "/password": "/stay", "/stay": "/account" },
  },
  asks2: { "/login": form(USER + PW), "/stay": page('<form method="post"><h1>Stay signed in?</h1><button>Yes</button></form>'), "/wait": page("<p>Check your email to approve this device."), next: { "/login": "/stay", "/stay": "/wait" } },
  asks4: { "/login": form(USER + PW), "/stay": page('<form method="post"><h1>Stay signed in?</h1><button>Yes</button></form>'), "/more": page('<h1>More information required</h1><a href="/logout" style="display:none">Sign out</a>'), next: { "/login": "/stay", "/stay": "/more" } },
  asks5: { "/login": form(USER + PW), "/stay": page('<form method="post"><h1>Stay signed in?</h1><button>Yes</button></form>'), "/oops": page("<h1>Something went wrong</h1>"), next: { "/login": "/stay", "/stay": "/oops" } },
  faq: { "/login": form(USER + PW), "/help": page('<section><h2>Stay signed in?</h2><button>Read more</button></section><form method="post">Was this helpful? <button>Yes</button></form>'), next: { "/login": "/help" } },
  faq2: { "/login": form(USER + PW), "/help": page('<a href="/logout">Sign out</a><form method="post"><h2>Stay signed in?</h2><button>Yes</button></form>'), next: { "/login": "/help" } },
  late: {
    "/login": page(`<h1>Sign in</h1><div id="app"><form onsubmit="event.preventDefault(); setTimeout(() => { location = '/password'; }, 3500)"><input type="email" name="email"><button>Next</button></form></div><a href="/recover">Try another way</a>`),
    "/password": form(PW), "/recover": page("recover your account"), next: { "/password": "/home" },
  },
  asks3: { "/login": form(USER + PW), "/keep": page('<form method="post"><h1>Delete old files?</h1><button>Yes</button></form>'), next: { "/login": "/keep" } },
  stuck: { "/login": form(`<h1>Sign in</h1>${USER}`, "Next"), "/first": page('<button type="button">Use your password</button>'), next: { "/login": "/first" } },
  receipts: { "/login": form(USER + PW), "/more": page('<h1>Where should receipts go?</h1><form method="post"><input type="email" name="email"><button>Continue</button></form>'), next: { "/login": "/more" } },
  vault: { "/login": form(USER + PW), "/more": page(`<h1>Unlock your vault</h1><form method="post">${PW}<button>Continue</button></form>`), next: { "/login": "/more" } },
  // Refusals, in the shapes sites give them.
  // Microsoft's: "Sign-in options" beside Next, then a password page that never
  // says "sign in", and answers on the spot.
  options: {
    "/start": page('<form method="post"><div role="heading">Sign in</div><div role="button" tabindex="0" onclick="location=\'/passkey\'">Sign-in options</div><input type="email" name="loginfmt"><input type="submit" value="Next"></form>'),
    "/pw": app("document.getElementById('say').innerText = 'That password is incorrect for your account.'", { fields: `<h1>Enter your password</h1>${PW}<p id="say"></p>`, button: "Next" }),
    "/passkey": page("<h1>Face, fingerprint or security key</h1>"), next: { "/start": "/pw" },
  },
  refused: { "/login": form(USER + PW), next: { "/login": "/login" } },
  quiet: { "/login": app("") },
  back: { "/login": form(`<h1>Sign in</h1>${USER}`, "Next"), "/password": form(PW), next: { "/login": "/password", "/password": "/login" } },
  slow: { "/login": app("const all = f.querySelectorAll('input,button'); all.forEach((e) => (e.disabled = true)); await wait(3000); all.forEach((e) => (e.disabled = false));") },
  spinner: { "/login": app("const was = app.innerHTML; app.innerHTML = 'one moment'; await wait(2500); app.innerHTML = was + 'Wrong password';") },
  vague: { "/login": form(USER + PW), "/no": page("Incorrect password"), next: { "/login": "/no" } },
  approve: { "/login": form(USER + PW), "/wait": page('<p>Check your email to approve this device.</p><a href="/logout">Log out</a>'), next: { "/login": "/wait" } },
  hidden: { "/login": form(USER + PW), "/no": page('<p>We could not let you in</p><a href="/logout" style="display:none">Sign out</a>'), next: { "/login": "/no" } },
  wrong: { "/login": form(USER + PW), "/no": page('<p>Wrong password</p><a href="/logout">Sign out</a>'), next: { "/login": "/no" } },
  wrong2: { "/login": form(USER + PW), "/no": page('<p>Your password is incorrect.</p><a href="/logout">Sign out</a>'), next: { "/login": "/no" } },
  approve2: { "/login": form(USER + PW), "/wait": page('<p>Approve sign-in to continue</p><a href="/logout">Log out</a>'), next: { "/login": "/wait" } },
  setup: { "/login": form(USER + PW), "/dash": page('<a href="/logout">Sign out</a><h2>Two-factor</h2><form method="post"><input name="c" aria-label="Verification code"><button>Verify</button></form>'), next: { "/login": "/dash", "/dash": "/home" } },
  setup2: { "/login": form(USER + PW), "/dash": page('<h2>Two-factor</h2><form method="post"><input name="c" aria-label="Verification code"><button>Enable</button></form>'), next: { "/login": "/dash", "/dash": "/home" } },
  race: { "/login": form(USER + PW), next: { "/login": "/login" } },
  // Nothing may be sent on these.
  signup: { "/": form(USER + PW + '<input type="password" name="again">', "Go") },
  signup1: { "/login": form(`<h2>Create your account</h2>${USER}${PW}`, "Continue") },
  signup2: { "/login": form(USER + '<input type="password" name="pw" autocomplete="new-password">') },
  join: { "/login": form(`<h2>Join Acme</h2>${USER}${PW}`, "Continue") },
  start: { "/login": form(USER + PW, "Get started") },
  expired: { "/login/expired": form(PW, "Continue") },
  renew: { "/login": page(`<h2>Set a new password</h2><form method="post">${PW}<button>Continue</button></form>`) },
  renew2: { "/login": form('<label>New password <input type="password" name="pw"></label>', "Continue") },
  social2: { "/login": page('<button>Sign in with Google</button><form method="post"><input type="email" name="email" placeholder="Your email"><button>Go</button></form>') },
  social3: { "/login": page('<button>Sign in with Google</button><form method="post"><input name="user" placeholder="Find a user"><button>Go</button></form>') },
  news: { "/login": form('<input type="email" name="email">', "Subscribe") },
  find: { "/": form('<input name="user" placeholder="Search users">', "Go") },
  remove: { "/": page(`<a href="/logout">Log out</a><form method="post">${PW}<button>Confirm</button></form>`) },
  smtp: { "/settings/mail": form(USER + PW, "Save") },
  pay: { "/login": form(`${USER}${PW}<input name="cvc" aria-label="Security code">`, "Pay now") },
  robot: { "/login": form(`${USER}${PW}<input type="hidden" name="cf-turnstile-response">`) },
  dead: { "/login": page(`<form method="post">${USER}${PW}<button type="button">Sign in</button></form>`) },
  none: { "/login": form(USER + PW) },
  broken: { "/login": form(USER + PW) },
  // Its button stays off, so login is waiting for it when the other site loads.
  moves: { "/login": page(`<form method="post">${USER}${PW}<button disabled>Sign in</button></form><script>document.getElementById("pw").addEventListener("input", () => setTimeout(() => { location = "https://moved.test:" + location.port + "/login"; }, 700))</script>`) },
  moved: { "/login": form(USER + PW) },
  plain: { "/": page("<p>nothing to sign in to") },
  cut: { "/login": form(`${USER}<input type="password" name="pw" maxlength="5">`) },
};

function cli(args, extra = {}) {
  return new Promise((done) => {
    const p = spawn(CLI, args, { env: { ...env, ...extra } });
    let out = "";
    let err = "";
    p.stdout.on("data", (d) => (out += d));
    p.stderr.on("data", (d) => (err += d));
    p.on("close", (code) => done({ code, out, err }));
  });
}
const PATHS = (name) => Object.keys(SITES[name]).find((k) => k !== "next");
async function open(name) {
  const r = await cli(["open", "--new", `https://${name}.test:${at}${PATHS(name)}`]);
  assert.strictEqual(r.code, 0, r.err);
  return r.out.split("\t")[0].trim();
}
async function login(name, flags = [], extra = {}) {
  const tab = await open(name);
  const r = await cli(["login", ...flags, tab], extra);
  assert.ok(!(r.out + r.err).includes("Str0ng") && !(r.out + r.err).includes(CODE), `nothing secret is printed: ${r.out}${r.err}`);
  return { ...r, tab };
}
// What reached a host by POST, by path, and which of it held the password.
const posts = (name) => seen.filter((x) => x.host === `${name}.test:${at}` && x.method === "POST").map((x) => [x.url, Object.fromEntries(new URLSearchParams(x.body))]);
const passwords = (name) => seen.filter((x) => x.host === `${name}.test:${at}` && (x.body + decodeURIComponent(x.url)).includes("Str0ng")).length;
const outcomes = (name) => fs.readFileSync(path.join(root, "state", "logins.log"), "utf8").trim().split("\n").map((l) => JSON.parse(l)).filter((x) => x.host === `${name}.test:${at}`).map((x) => x.outcome);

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
  if (!CHROME && IN_CI) throw new Error("::error::no Chrome or Chromium on this CI runner; the login test may not skip in CI");
  if (!CHROME) return;
  root = fs.mkdtempSync(path.join(os.tmpdir(), "wslcdp-login-"));
  const made = spawnSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=test", "-keyout", path.join(root, "key"), "-out", path.join(root, "cert")], { encoding: "utf8" });
  assert.strictEqual(made.status, 0, `openssl made a certificate: ${made.stderr}`);
  const prog = path.join(root, "logins");
  fs.writeFileSync(path.join(root, "login.json"), JSON.stringify({ username: "will@example.com", password: PASSWORD, totp: CODE }));
  fs.writeFileSync(prog, `#!/bin/sh\necho "$1 $2" >> '${path.join(root, "calls")}'\ncase "$2" in none.test:*) exit 3;; broken.test:*) cat '${path.join(root, "login.json")}' >&2; exit 4;; esac\nexec cat '${path.join(root, "login.json")}'\n`, { mode: 0o755 });
  site = https.createServer({ key: fs.readFileSync(path.join(root, "key")), cert: fs.readFileSync(path.join(root, "cert")) }, (req, res) => {
    const { host } = req.headers;
    const { pathname } = new URL(req.url, "https://x");
    const pages = SITES[host.split(".")[0]] || {};
    let body = "";
    req.on("data", (d) => (body += d));
    req.on("end", () => {
      seen.push({ host, method: req.method, url: req.url, body });
      if (req.method === "POST" && pathname !== "/api") {
        res.writeHead(303, { location: (pages.next && pages.next[pathname]) || "/home" });
        return res.end();
      }
      res.setHeader("content-type", "text/html");
      return res.end(pathname === "/api" ? "" : pathname === "/home" ? HOME : pages[pathname] || "");
    });
  });
  await new Promise((r) => site.listen(0, "127.0.0.1", r));
  at = site.address().port;
  browser = spawn(
    CHROME,
    ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${path.join(root, "profile")}`, "--window-size=1000,800", "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--no-sandbox", "--disable-extensions", "--disable-background-networking", "--disable-sync", "--ignore-certificate-errors", "--host-resolver-rules=MAP *.test 127.0.0.1", "about:blank"],
    { stdio: "ignore" },
  );
  const port = await waitFor(() => {
    try {
      return fs.readFileSync(path.join(root, "profile", "DevToolsActivePort"), "utf8").split("\n")[0].trim() || null;
    } catch {
      return null;
    }
  }, 30000, "Chrome's DevToolsActivePort");
  env = { ...process.env, WSL_CDP_PORT: port, WSL_CDP_STATE: path.join(root, "state"), WSL_CDP_OWNER: "login-e2e", WSL_CDP_LOGIN_CMD: prog };
});

after(async () => {
  if (browser && env) {
    // Closed, not killed, so that nothing still writes to the profile below.
    const gone = new Promise((r) => browser.once("exit", r));
    const late = setTimeout(() => browser.kill("SIGKILL"), 10000);
    const { webSocketDebuggerUrl } = await (await fetch(`http://127.0.0.1:${env.WSL_CDP_PORT}/json/version`)).json();
    const ws = new WebSocket(webSocketDebuggerUrl);
    ws.onopen = () => ws.send(JSON.stringify({ id: 1, method: "Browser.close" }));
    await gone;
    clearTimeout(late);
  } else if (browser) browser.kill("SIGKILL");
  if (site) {
    site.closeAllConnections();
    site.close();
  }
  if (root) fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
});

const both = { user: "will@example.com", pw: PASSWORD };
const signsIn = (name, want) => async () => {
  const r = await login(name);
  assert.strictEqual(r.code, 0, r.err);
  assert.ok(r.out.includes(`now at https://${name}.test:${at}/home`), r.out);
  assert.deepStrictEqual(posts(name), want);
  assert.deepStrictEqual(outcomes(name), ["sent", "signed-in"]);
};
// The password goes out once, and the next call does not send it again.
const onceOnly = (name, says, outcome, times = 1) => async () => {
  const r = await login(name);
  assert.strictEqual(r.code, 1, r.out);
  assert.match(r.err, says);
  const again = await login(name);
  assert.strictEqual(again.code, 1, again.out);
  assert.match(again.err, /not sent again/);
  assert.deepStrictEqual([passwords(name), outcomes(name)], [times, outcome]);
  assert.ok(!seen.some((x) => x.host.startsWith(`${name}.`) && x.body.includes(CODE)), "no code was sent");
};
// The password was right, so a later call may send it again; it is no success.
const notIn = (name) => async () => {
  const r = await login(name);
  assert.strictEqual(r.code, 1, r.out);
  assert.match(r.err, /took the saved login and was told to stay signed in, but nothing on the page shows/);
  assert.deepStrictEqual(outcomes(name), ["sent", "accepted"]);
  assert.doesNotMatch((await login(name)).err, /not sent again/);
};
const leavesAlone = (name, says) => async () => {
  const r = await login(name);
  assert.strictEqual(r.code, 1, r.out);
  assert.match(r.err, says);
  assert.deepStrictEqual(posts(name), []);
  assert.strictEqual(passwords(name), 0);
  const held = await cli(["eval", "[...document.querySelectorAll('input[type=password]')].map((e) => e.value).join('')", r.tab]);
  assert.strictEqual(held.out.trim(), '""', "no password is left in the page");
};

const CASES = {
  "one page, remember me ticked, the hidden decoy left alone": signsIn("one", [["/login", { trap: "", ...both, remember: "on" }]]),
  "name, password and code on three pages": signsIn("steps", [["/login", { email: both.user }], ["/password", { pw: PASSWORD }], ["/code", { otp: CODE }]]),
  "a code in six boxes that sends itself goes in once": signsIn("boxes", [["/login", both], ["/code", Object.fromEntries([...CODE].map((d, i) => [`d${i}`, d]))]]),
  "a code on the same page as the password": signsIn("samepage", [["/login", { ...both, otp: CODE }]]),
  "no form, only a button": signsIn("bare", [["/api", { [PASSWORD.split("&")[0]]: "", [PASSWORD.split("&")[1]]: "" }]]),
  "the form's own button, not Sign in with Google above it": signsIn("social", [["/login", both]]),
  "a form with no method keeps the password out of the address": signsIn("noget", [["/login", both]]),
  "so does one that a script sends": signsIn("noget2", [["/login", both]]),
  "and one that hides its submit event": signsIn("noget3", [["/login", both]]),
  async "a code offered first, the password two clicks away, then Stay signed in?"() {
    const r = await login("asks");
    assert.strictEqual(r.code, 0, r.err);
    assert.match(r.out, /\/account and has a sign-out in its menu/);
    assert.deepStrictEqual(posts("asks"), [["/login", { loginfmt: both.user }], ["/password", { pw: PASSWORD }], ["/stay", { keep: "Yes" }]]);
    assert.deepStrictEqual(outcomes("asks"), ["sent", "accepted", "signed-in"]);
  },
  "signed in already, so the user name is enough": async () => {
    const r = await login("already");
    assert.strictEqual(r.code, 0, r.err);
    assert.deepStrictEqual([posts("already"), outcomes("already")], [[["/login", { email: both.user }]], []]);
  },
  "no password asked for, on a page that still offers to sign in": async () => {
    const r = await login("already2");
    assert.strictEqual(r.code, 1, r.out);
    assert.match(r.err, /no password field after the user name\. It may have let you in without one/);
  },
  "its own Log in button, not a submit button for guests": signsIn("guest", [["/in", both]]),
  "a code box that comes up beside the password": signsIn("beside", [["/api", both], ["/api", { ...both, otp: CODE }]]),
  "a notice about wrong passwords while it signs in": signsIn("notice", [["/api", both]]),
  "a question about something else after the password": onceOnly("receipts", /nothing on the page shows that you are signed in/, ["sent"]),
  "a second password for something else": onceOnly("vault", /nothing on the page shows that you are signed in/, ["sent"]),
  "an approval still to give after Stay signed in?": notIn("asks2"),
  "more asked for after Stay signed in?, with a sign-out in a closed menu": notIn("asks4"),
  "an error after Stay signed in?": notIn("asks5"),
  "a Yes near Stay signed in? that answers something else": async () => {
    await onceOnly("faq", /nothing on the page shows that you are signed in/, ["sent"])();
    assert.deepStrictEqual(posts("faq"), [["/login", both]]);
  },
  "a page that shows you signed in is asked nothing more": async () => {
    assert.strictEqual((await login("faq2")).code, 0);
    assert.deepStrictEqual([posts("faq2"), outcomes("faq2")], [[["/login", both]], ["sent", "signed-in"]]);
  },
  "a user name still on its way, beside Try another way": async () => {
    const r = await login("late");
    assert.strictEqual(r.code, 0, r.err);
    assert.ok(!seen.some((x) => x.host.startsWith("late.") && x.url === "/recover"), "the link was not pressed");
  },
  async "a Yes to some other question is not pressed"() {
    await onceOnly("asks3", /nothing on the page shows that you are signed in/, ["sent"])();
    assert.deepStrictEqual(posts("asks3"), [["/login", both]]);
  },
  async "a way to the password that leads nowhere"() {
    const r = await login("stuck");
    assert.strictEqual(r.code, 1, r.out);
    assert.match(r.err, /stuck\.test:\d+ did not go on after "Use your password"/);
    assert.strictEqual(passwords("stuck"), 0);
  },
  "a button after which nothing is seen to happen": onceOnly("dead", /did not go on after the password/, ["sent", "refused"], 0),
  "a page that waits for an approval, with a sign-out link": onceOnly("approve", /nothing on the page shows that you are signed in/, ["sent"]),
  "a sign-out link that is not showing": onceOnly("hidden", /nothing on the page shows that you are signed in/, ["sent"]),
  "a page that says the password is wrong, with a sign-out link": onceOnly("wrong", /nothing on the page shows that you are signed in/, ["sent"]),
  "a page that says so the other way round": onceOnly("wrong2", /nothing on the page shows that you are signed in/, ["sent"]),
  "a page that waits for the sign-in to be approved": onceOnly("approve2", /nothing on the page shows that you are signed in/, ["sent"]),
  "a code asked for by a settings form after signing in": onceOnly("setup", /nothing on the page shows that you are signed in/, ["sent"]),
  "a code that would switch something on": onceOnly("setup2", /nothing on the page shows that you are signed in/, ["sent"]),
  "refused by the same page again": onceOnly("refused", /did not take the saved login/, ["sent", "refused"]),
  "refused on the spot, by a page that never says sign in": async () => {
    await onceOnly("options", /did not take the saved login: it says the user name or password is wrong/, ["sent", "refused"])();
    assert.ok(!seen.some((x) => x.host.startsWith("options.") && x.url === "/passkey"), "Sign-in options was not pressed");
  },
  "refused with no new page": onceOnly("quiet", /did not go on after the password/, ["sent", "refused"]),
  "refused by going back to the user name": onceOnly("back", /did not take the saved login/, ["sent", "refused"]),
  "refused after the fields were switched off for a while": onceOnly("slow", /did not go on after the password/, ["sent", "refused"]),
  "refused after a spinner took the form's place": onceOnly("spinner", /did not take the saved login|did not go on/, ["sent", "refused"]),
  "a page with no form and no sign-out is not called a sign-in": onceOnly("vague", /nothing on the page shows that you are signed in/, ["sent"]),
  "a sign-up form with two password fields": leavesAlone("signup", /makes an account or changes a password/),
  "a sign-up form known by its heading": leavesAlone("signup1", /for something else, by its heading/),
  "a sign-up form known by its field": leavesAlone("signup2", /makes an account or changes a password/),
  "a newsletter box on a sign-in address": leavesAlone("news", /for something else, by its button/),
  "a search box for users": leavesAlone("find", /no sign-in form is showing/),
  "a password asked for on a page already signed in to": leavesAlone("remove", /does not say that it signs you in|signed in already/),
  "a settings form with a user and a password": leavesAlone("smtp", /for something else/),
  "a form with a card's security code": leavesAlone("pay", /payment card/),
  "a test for a person": leavesAlone("robot", /proof that a person is there, so nothing was typed/),
  "a form for a new account, by its heading alone": leavesAlone("join", /for something else, by its heading/),
  "a form for a new account, by its button alone": leavesAlone("start", /does not say that it signs you in/),
  "a new password, by the address": leavesAlone("expired", /for something else, by its address/),
  "a new password, by the heading above the form": leavesAlone("renew", /for something else, by its heading/),
  "a new password, by the field": leavesAlone("renew2", /makes an account or changes a password/),
  "an email box on a page that signs in with Google": leavesAlone("social2", /does not say that it signs you in/),
  "a user search on a page that signs in with Google": leavesAlone("social3", /does not say that it signs you in/),
  "a host with nothing saved": leavesAlone("none", /no login is saved for none\.test/),
  "a login program that fails, and complains with the password": leavesAlone("broken", /login program .* failed \(exit 4\)/),
  "a field that cuts the password short": leavesAlone("cut", /did not go into its field whole/),
  "a page with no form": leavesAlone("plain", /no sign-in form is showing/),
  async "a page that turns into another site half way"() {
    const r = await login("moves");
    assert.strictEqual(r.code, 1, r.out);
    assert.match(r.err, /the page changed while signing in/);
    assert.deepStrictEqual([posts("moves"), posts("moved")], [[], []]);
  },
  async "four sessions at once send a refused password once, and --retry sends it again"() {
    const runs = await Promise.all([1, 2, 3, 4].map(() => login("race")));
    assert.deepStrictEqual(runs.map((r) => r.code), [1, 1, 1, 1]);
    assert.strictEqual(passwords("race"), 1);
    await login("race", ["--retry"]);
    assert.strictEqual(passwords("race"), 2);
  },
  async "with no login program set, it says to ask the person"() {
    const r = await cli(["login", await open("plain")], { WSL_CDP_LOGIN_CMD: "" });
    assert.strictEqual(r.code, 1);
    assert.match(r.err, /no saved logins are set up on this machine/);
  },
};

// Ten at a time: every case is a few processes and a tab.
test("login", { skip, concurrency: 10 }, async (t) => {
  const todo = Object.entries(CASES);
  await Promise.all(Array.from({ length: 10 }, async () => {
    for (let next; (next = todo.shift()); ) await t.test(...next);
  }));
  await t.test("plain http gets nothing, and the login program is not even asked", async () => {
    const http = await import("node:http");
    const plain = http.createServer((_, res) => res.setHeader("content-type", "text/html").end(SITES.one["/login"]));
    await new Promise((r) => plain.listen(0, "127.0.0.1", r));
    const o = await cli(["open", "--new", `http://127.0.0.1:${plain.address().port}/login`]);
    const r = await cli(["login", o.out.split("\t")[0]]);
    plain.closeAllConnections();
    plain.close();
    assert.match(r.err, /not an https page, so nothing was typed/);
    assert.ok(!fs.readFileSync(path.join(root, "calls"), "utf8").includes("127.0.0.1"));
  });
  const log = fs.readFileSync(path.join(root, "state", "logins.log"), "utf8");
  assert.ok(!log.includes("Str0ng") && !log.includes("will@example.com") && !log.includes(CODE), "the log holds no part of a login");
  assert.deepStrictEqual(fs.readdirSync(path.join(root, "state")).filter((f) => f.endsWith(".lock")), [], "no lock is left");
});
