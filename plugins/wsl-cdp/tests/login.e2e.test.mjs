// wsl-cdp login against a real browser: a throwaway headless Chrome and sign-in
// pages served here, under made-up host names that Chrome is told to look up on
// this machine. The login program is a script made here with made-up logins. It
// starts no Windows browser and never touches a real site or a real login.
import { test, before, after } from "node:test";
import assert from "node:assert";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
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
const posts = [];

const page = (body) => `<!doctype html><meta charset="utf-8"><title>site</title>${body}`;
const form = (action, body) => page(`<form method="post" action="${action}">${body}<button>Go</button></form>`);
const PAGES = {
  // Name, password and "remember me" on one page, with a decoy no person sees.
  "/one": form("/one", '<input type="password" name="trap" style="display:none"><label>User <input name="user"></label><input type="password" name="pw"><label><input type="checkbox" name="remember"> Remember me</label>'),
  // Name first, then the password, then a code in one field.
  "/steps": form("/steps", '<input type="email" name="email" value="old@example.com">'),
  "/steps2": form("/steps2", '<input type="password" name="pw">'),
  "/steps3": form("/steps3", '<input name="otp" autocomplete="one-time-code" inputmode="numeric">'),
  // A code in six boxes that sends itself at the last digit.
  "/boxes": form("/boxes", '<input type="password" name="pw">'),
  "/boxes2": page(`<form method="post" action="/boxes2" id="f">${[0, 1, 2, 3, 4, 5].map((i) => `<input name="d${i}" maxlength="1" size="1" aria-label="Verification code digit ${i + 1}">`).join("")}</form>
    <script>const b=[...document.querySelectorAll("input")];b.forEach((e,i)=>e.addEventListener("input",()=>i<5?b[i+1].focus():document.getElementById("f").submit()))</script>`),
  "/refuses": form("/refuses", '<input name="user"><input type="password" name="pw">'),
  // Refuses without loading a new page, as most sites built on script do.
  "/quiet": page('<form onsubmit="window.tries=(window.tries||0)+1;return false"><input name="user"><input type="password" name="pw" id="pw"><button>Go</button></form>'),
  "/signup": form("/signup", '<input name="user"><input type="password" name="pw"><input type="password" name="again">'),
  "/plain": page("<p>nothing to sign in to"),
  "/in": page("<h1>welcome"),
};
const NEXT = { "/one": "/in", "/steps": "/steps2", "/steps2": "/steps3", "/steps3": "/in", "/boxes": "/boxes2", "/boxes2": "/in", "/refuses": "/refuses", "/signup": "/in" };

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
async function open(url) {
  const r = await cli(["open", "--new", url]);
  assert.strictEqual(r.code, 0, r.err);
  return r.out.split("\t")[0].trim();
}
const sentTo = (p) => posts.filter((x) => x.path === p).map((x) => x.body);
async function login(url, flags = [], extra = {}) {
  const tab = await open(url);
  const r = await cli(["login", ...flags, tab], extra);
  assert.ok(!(r.out + r.err).includes("Str0ng") && !(r.out + r.err).includes(CODE), `nothing secret is printed: ${r.out}${r.err}`);
  return { ...r, tab };
}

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
  const calls = path.join(root, "calls");
  const prog = path.join(root, "logins");
  fs.writeFileSync(path.join(root, "login.json"), JSON.stringify({ username: "will@example.com", password: PASSWORD, totp: CODE }));
  fs.writeFileSync(prog, `#!/bin/sh\necho "$1 $2" >> '${calls}'\ncase "$2" in 127.0.0.1|localhost|plain.test) exec cat '${path.join(root, "login.json")}';; esac\nexit 3\n`, { mode: 0o755 });
  site = http.createServer((req, res) => {
    const { pathname } = new URL(req.url, "http://x");
    let body = "";
    req.on("data", (d) => (body += d));
    req.on("end", () => {
      if (req.method === "POST") {
        posts.push({ path: pathname, body: Object.fromEntries(new URLSearchParams(body)) });
        res.writeHead(303, { location: NEXT[pathname] });
        return res.end();
      }
      res.setHeader("content-type", "text/html");
      return res.end(PAGES[pathname] || "");
    });
  });
  await new Promise((r) => site.listen(0, "127.0.0.1", r));
  at = site.address().port;
  browser = spawn(
    CHROME,
    ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${path.join(root, "profile")}`, "--window-size=1000,800", "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--no-sandbox", "--disable-extensions", "--disable-background-networking", "--disable-sync", "--host-resolver-rules=MAP *.test 127.0.0.1", "about:blank"],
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

after(() => {
  if (browser) browser.kill("SIGKILL");
  if (site) {
    site.closeAllConnections();
    site.close();
  }
  if (root) fs.rmSync(root, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
});

test("login", { skip, concurrency: 8 }, async (t) => {
  const local = `http://127.0.0.1:${at}`;
  const cases = {
    async "one page: name, password, remember me, and the hidden decoy left alone"() {
      const r = await login(`${local}/one`);
      assert.strictEqual(r.code, 0, r.err);
      assert.ok(r.out.includes(`now at ${local}/in:`), r.out);
      assert.deepStrictEqual(sentTo("/one"), [{ trap: "", user: "will@example.com", pw: PASSWORD, remember: "on" }]);
    },
    async "three pages: the name replaces what the field held, then password, then code"() {
      const r = await login(`${local}/steps`);
      assert.strictEqual(r.code, 0, r.err);
      assert.deepStrictEqual([sentTo("/steps"), sentTo("/steps2"), sentTo("/steps3")], [[{ email: "will@example.com" }], [{ pw: PASSWORD }], [{ otp: CODE }]]);
    },
    async "a code in six boxes that sends itself goes in once"() {
      const r = await login(`${local}/boxes`);
      assert.strictEqual(r.code, 0, r.err);
      assert.deepStrictEqual(sentTo("/boxes2"), [Object.fromEntries([...CODE].map((d, i) => [`d${i}`, d]))]);
    },
    async "a refused password is tried once, and not again until --retry"() {
      // Its own host, so the refusal does not stop the other cases.
      const url = `http://localhost:${at}/refuses`;
      const r = await login(url);
      assert.strictEqual(r.code, 1);
      assert.match(r.err, /localhost did not take the saved password\. Ask the person/);
      const again = await login(url);
      assert.strictEqual(again.code, 1);
      assert.match(again.err, /refused the saved password at .* login --retry/);
      assert.strictEqual(sentTo("/refuses").length, 1, "the second call sent nothing");
      await login(url, ["--retry"]);
      assert.strictEqual(sentTo("/refuses").length, 2, "--retry sends it again");
    },
    async "refused without a new page: tried once, and the password is taken out of the field"() {
      const r = await login(`${local}/quiet`, [], { WSL_CDP_STATE: path.join(root, "state-quiet") });
      assert.strictEqual(r.code, 1);
      assert.match(r.err, /did not go on after the password/);
      const left = await cli(["eval", "[window.tries, document.getElementById('pw').value]", r.tab]);
      assert.deepStrictEqual(JSON.parse(left.out), [1, ""]);
    },
    async "a host with nothing saved, and a page over plain http, get nothing"() {
      const none = path.join(root, "none");
      fs.writeFileSync(none, "#!/bin/sh\nexit 3\n", { mode: 0o755 });
      const [other, plain] = await Promise.all([login(`${local}/one?none`, [], { WSL_CDP_LOGIN_CMD: none }), login(`http://plain.test:${at}/one`)]);
      assert.deepStrictEqual([other.code, plain.code], [1, 1]);
      assert.match(other.err, /no login is saved for 127\.0\.0\.1/);
      assert.match(plain.err, /not an https page, so nothing was typed/);
      assert.ok(!fs.readFileSync(path.join(root, "calls"), "utf8").includes(".test"), "the login program is not even asked");
    },
    async "a sign-up form and a page with no form get nothing"() {
      const [signup, plain] = await Promise.all([login(`${local}/signup`), login(`${local}/plain`)]);
      assert.match(signup.err, /makes an account or changes a password/);
      assert.match(plain.err, /no sign-in form is showing/);
      assert.deepStrictEqual([signup.code, plain.code, sentTo("/signup").length], [1, 1, 0]);
    },
    async "with no login program set, it says to ask the person"() {
      const tab = await open(`${local}/one?off`);
      const r = await cli(["login", tab], { WSL_CDP_LOGIN_CMD: "" });
      assert.strictEqual(r.code, 1);
      assert.match(r.err, /no saved logins are set up on this machine/);
    },
  };
  await Promise.all(Object.entries(cases).map(([name, fn]) => t.test(name, fn)));
  const log = fs.readFileSync(path.join(root, "state", "logins.log"), "utf8");
  assert.ok(!log.includes("Str0ng") && !log.includes("will@example.com") && !log.includes(CODE), "the log holds no part of a login");
});
