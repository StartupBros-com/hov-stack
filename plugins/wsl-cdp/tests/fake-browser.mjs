// A stand-in for a browser's DevTools endpoint, for the tab tests: the HTTP
// tab verbs (/json/list, /json/new, /json/close, /json/activate, /json/version)
// and the handful of WebSocket commands the driver sends. node:http and
// node:crypto only, mirroring the driver's own zero-dependency rule.
//
// It behaves like the real thing where the tests lean on it: a tab opened over
// HTTP takes the front and one made in the background does not, the tab
// showing is marked active in the browser-level target list, a reload fires
// Page.frameNavigated when it takes and Page.loadEventFired when the page is
// done, and closing a tab drops any socket attached to it. Every command it
// receives is kept in `calls`, so a test can assert what was and was not sent
// to a tab.
//
// A test can also make it slow, the way the shared browser gets: `hold` keeps
// one answer back until the test lets it go, `hang` never answers, and
// `reloads` says how far a reload gets.
import http from "node:http";
import crypto from "node:crypto";

function wsAccept(key) {
  return crypto.createHash("sha1").update(`${key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`).digest("base64");
}
function decodeFrame(buf) {
  if (buf.length < 2) return null;
  const masked = (buf[1] & 0x80) !== 0;
  let len = buf[1] & 0x7f;
  let off = 2;
  if (len === 126) {
    if (buf.length < 4) return null;
    len = buf.readUInt16BE(2);
    off = 4;
  } else if (len === 127) {
    if (buf.length < 10) return null;
    len = Number(buf.readBigUInt64BE(2));
    off = 10;
  }
  if (buf.length < off + (masked ? 4 : 0) + len) return null;
  let payload;
  if (masked) {
    const mask = buf.subarray(off, off + 4);
    off += 4;
    payload = Buffer.alloc(len);
    for (let i = 0; i < len; i += 1) payload[i] = buf[off + i] ^ mask[i & 3];
  } else {
    payload = buf.subarray(off, off + len);
  }
  return { opcode: buf[0] & 0x0f, payload, rest: buf.subarray(off + len) };
}
function encodeFrame(str) {
  const p = Buffer.from(str, "utf8");
  let header;
  if (p.length < 126) header = Buffer.from([0x81, p.length]);
  else if (p.length < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(p.length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(p.length), 2);
  }
  return Buffer.concat([header, p]);
}

// `window: false` is a headless browser: it has no window, so its target list
// says nothing about which tab is showing.
export async function startBrowser({ text = (tab) => `text of ${tab.url}`, window = true } = {}) {
  const tabs = []; // in /json/list order: newest or last activated first
  const calls = []; // { tab, method, params }
  const http_ = []; // { method, path }
  const sockets = new Map(); // tab id -> Set(socket)
  let seq = 0;
  let failNew = false;
  let reload = { takes: true, finishes: true };
  const gates = []; // { prefix, used, arrive, released, hang }
  let showing = null; // id of the tab a person sees in the window
  const refused = new Set(); // tab ids whose DevTools connection fails
  const newId = () => {
    seq += 1;
    return `${seq.toString(16).toUpperCase().padStart(4, "0")}${"A".repeat(28)}`;
  };
  // As measured on a headed browser: a new tab leads /json/list even when it
  // was made in the background. Only a fronted one becomes the tab showing.
  const add = (url, { front = true } = {}) => {
    const tab = { id: newId(), url, title: `title of ${url}`, reloads: 0 };
    tabs.unshift(tab);
    if (front || showing === null) showing = tab.id;
    return tab;
  };
  const find = (id) => tabs.find((t) => t.id === id);
  // As measured on Chrome: a tab the browser discards to save memory comes back
  // under a new id with the same address and title, in the same place, and its
  // socket opens but answers nothing until a person shows the tab again.
  const discard = (id) => {
    const i = tabs.findIndex((t) => t.id === id);
    if (i < 0) return null;
    const old = tabs[i];
    const tab = { ...old, id: newId(), discarded: true };
    tabs.splice(i, 1, tab);
    if (showing === id) showing = tab.id;
    for (const s of sockets.get(id) || []) s.destroy();
    sockets.delete(id);
    return tab;
  };
  const remove = (id) => {
    const i = tabs.findIndex((t) => t.id === id);
    if (i < 0) return false;
    tabs.splice(i, 1);
    if (showing === id) showing = tabs.length ? tabs[0].id : null;
    for (const s of sockets.get(id) || []) s.destroy();
    sockets.delete(id);
    return true;
  };

  const server = http.createServer((req, res) => {
    const gate = gates.find((g) => !g.used && req.url.startsWith(g.prefix));
    if (!gate) return handle(req, res);
    gate.used = true;
    if (gate.hang) {
      http_.push({ method: req.method, path: req.url });
      return gate.arrive();
    }
    // The answer is worked out now and sent when the test lets it go: what the
    // caller gets is the browser as it was when it asked.
    const end = res.end.bind(res);
    res.end = (...a) => {
      gate.released.then(() => end(...a));
      return res;
    };
    handle(req, res);
    return gate.arrive();
  });
  function handle(req, res) {
    const { port } = server.address();
    http_.push({ method: req.method, path: req.url });
    const json = (body) => {
      res.setHeader("content-type", "application/json");
      res.end(JSON.stringify(body));
    };
    const describe = (t) => ({ id: t.id, type: "page", url: t.url, title: t.title, webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/page/${t.id}` });
    if (req.url === "/json/version") return json({ Browser: "Fake/1.0", webSocketDebuggerUrl: `ws://127.0.0.1:${port}/devtools/browser/fake` });
    if (req.url === "/json/list") {
      // A real browser lists workers and frames too; the CLI must skip them.
      return json([{ id: "W1", type: "service_worker", url: "https://example.test/sw.js" }, ...tabs.map(describe)]);
    }
    if (req.url.startsWith("/json/new?")) {
      if (req.method !== "PUT") {
        res.statusCode = 405;
        return res.end("Using unsafe HTTP verb GET to invoke /json/new. This action supports only PUT verb.");
      }
      if (failNew) {
        res.statusCode = 500;
        return res.end("no");
      }
      return json(describe(add(decodeURIComponent(req.url.slice("/json/new?".length)))));
    }
    if (req.url.startsWith("/json/close/")) {
      if (remove(req.url.slice("/json/close/".length))) return res.end("Target is closing");
      res.statusCode = 404;
      return res.end("No such target id");
    }
    if (req.url.startsWith("/json/activate/")) {
      const tab = find(req.url.slice("/json/activate/".length));
      if (!tab) {
        res.statusCode = 404;
        return res.end("No such target id");
      }
      tabs.splice(tabs.indexOf(tab), 1);
      tabs.unshift(tab);
      showing = tab.id;
      return res.end("Target activated");
    }
    res.statusCode = 404;
    return res.end();
  }

  server.on("upgrade", (req, socket) => {
    // A tab whose DevTools connection fails outright (refuse): it cannot be
    // asked anything, which is not the same as asked and silent.
    if (refused.has(req.url.slice("/devtools/page/".length))) return void socket.destroy();
    socket.write(
      "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
        `Sec-WebSocket-Accept: ${wsAccept(req.headers["sec-websocket-key"])}\r\n\r\n`,
    );
    const isBrowser = req.url.startsWith("/devtools/browser/");
    const tabId = isBrowser ? null : req.url.slice("/devtools/page/".length);
    if (tabId) {
      if (!sockets.has(tabId)) sockets.set(tabId, new Set());
      sockets.get(tabId).add(socket);
    }
    socket.on("error", () => {});
    const send = (obj) => socket.write(encodeFrame(JSON.stringify(obj)));
    let buf = Buffer.alloc(0);
    socket.on("data", (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      let f;
      while ((f = decodeFrame(buf))) {
        buf = f.rest;
        if (f.opcode === 8) return void socket.end();
        if (f.opcode !== 1) continue;
        const msg = JSON.parse(f.payload.toString("utf8"));
        calls.push({ tab: tabId, method: msg.method, params: msg.params });
        const tab = tabId ? find(tabId) : null;
        if (tab && tab.discarded) continue;
        const reply = (result) => send({ id: msg.id, result });
        if (msg.method === "Target.getTargets") {
          // As a headed browser answers: for each page, a "page" target under
          // the page's id and a "tab" target under an id of its own, the tab
          // one saying whether it is showing. Nothing links the two.
          const want = new Set((msg.params?.filter || [{ type: "page" }]).map((f) => f.type));
          const infos = [];
          for (const [i, t] of tabs.entries()) {
            if (want.has("tab")) {
              const tabInfo = { targetId: `TAB-${t.id}`, type: "tab", url: t.url, title: t.title };
              if (window) tabInfo.embedderData = { tabActive: t.id === showing, tabStripIndex: i };
              infos.push(tabInfo);
            }
            if (want.has("page")) infos.push({ targetId: t.id, type: "page", url: t.url, title: t.title });
          }
          reply({ targetInfos: infos });
        } else if (msg.method === "Target.createTarget") {
          reply({ targetId: add(msg.params.url, { front: !msg.params.background }).id });
        } else if (msg.method === "Page.reload") {
          reply({});
          if (reload.takes) {
            if (tab) tab.reloads += 1;
            // A frame inside the page navigating is not the page reloading.
            send({ method: "Page.frameNavigated", params: { frame: { id: "SUB", parentId: "F", url: "about:blank" } } });
            send({ method: "Page.frameNavigated", params: { frame: { id: "F", url: tab ? tab.url : "" } } });
            if (reload.finishes) send({ method: "Page.loadEventFired", params: { timestamp: 1 } });
          }
        } else if (msg.method === "Page.navigate") {
          if (/unreachable/.test(msg.params.url)) {
            reply({ frameId: "F", errorText: "net::ERR_NAME_NOT_RESOLVED" });
          } else {
            if (tab) tab.url = msg.params.url;
            reply({ frameId: "F" });
            send({ method: "Page.loadEventFired", params: { timestamp: 1 } });
          }
        } else if (msg.method === "Runtime.evaluate") {
          const expr = msg.params.expression;
          let value;
          const goes = /^location\.assign\(("[^"]*")\)$/.exec(expr);
          if (expr === "location.href") value = tab ? tab.url : "";
          // A page script that moves the page on, as a sent first message does.
          else if (goes) {
            if (tab) tab.url = JSON.parse(goes[1]);
            value = null;
          }
          else if (expr.includes("innerText.length")) value = tab ? text(tab).length : 0;
          else if (expr.includes("innerText")) value = tab ? text(tab) : "";
          else if (expr.includes("outerHTML")) value = tab ? `<html><body>${text(tab)}</body></html>` : "";
          else value = `evaluated:${expr}`;
          reply({ result: { type: typeof value, value } });
        } else if (msg.method === "Page.captureScreenshot") {
          reply({ data: Buffer.from("PNG").toString("base64") });
        } else {
          reply({});
        }
      }
    });
  });

  await new Promise((res) => server.listen(0, "127.0.0.1", res));
  return {
    port: server.address().port,
    tabs,
    calls,
    http: http_,
    add,
    find,
    remove,
    discard,
    refuse: (id) => refused.add(id),
    allow: (id) => refused.delete(id),
    // A person showing a discarded tab: it loads again, under the same id.
    wake: (id) => {
      const tab = find(id);
      if (tab) tab.discarded = false;
    },
    ids: () => tabs.map((t) => t.id),
    showing: () => showing,
    // A person clicking a tab: it shows, and the list order does not move.
    show: (id) => {
      showing = id;
    },
    failNew: (v) => {
      failNew = v;
    },
    // How far a reload gets: `takes: false` is a page that never starts over,
    // `finishes: false` one that starts over and never finishes loading.
    reloads: (v) => {
      reload = { ...reload, ...v };
    },
    // Keep the answer to the next request for `prefix` back. `arrived`
    // resolves when the request is in; `release()` sends the answer.
    hold: (prefix) => {
      const g = { prefix, used: false, hang: false };
      g.arrived = new Promise((res) => (g.arrive = res));
      g.released = new Promise((res) => (g.release = res));
      gates.push(g);
      return { arrived: g.arrived, release: g.release };
    },
    // Never answer the next request for `prefix`.
    hang: (prefix) => {
      const g = { prefix, used: false, hang: true };
      g.arrived = new Promise((res) => (g.arrive = res));
      gates.push(g);
      return { arrived: g.arrived };
    },
    sent: (id, method) => calls.filter((c) => c.tab === id && c.method === method).length,
    close: () =>
      new Promise((res) => {
        for (const set of sockets.values()) for (const s of set) s.destroy();
        server.closeAllConnections?.();
        server.close(() => res());
      }),
  };
}

// Run the fake as its own process for the shell tests: prints its port, then
// serves until killed.
if (process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href) {
  const b = await startBrowser();
  console.log(b.port);
}
