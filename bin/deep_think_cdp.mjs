#!/usr/bin/env node
/**
 * Native Chrome DevTools Protocol (CDP) driver for Gemini 4 Ultra web DOM.
 *
 * Zero third-party dependencies (requires Node >= 22 built-in fetch + WebSocket).
 * Guarantees:
 * - Always creates and closes its own dedicated Chrome tab via Target.createTarget /
 *   Target.closeTarget; never navigates, types into, reloads, or closes existing user tabs.
 * - Auto-discovers (or targets explicit --account-index) the signed-in Google AI Ultra
 *   `/u/N/app` session and fails closed (blocked) when signed out or wrong tier.
 * - Explicitly selects AND independently re-verifies both model (Carbon/Neon/Hydrogen)
 *   and thinking level (High/Medium/Low) via aria-label + aria-checked="true" before typing.
 * - Never prints or persists account email PII into logs or receipts.
 */

import fs from "node:fs";
import process from "node:process";

const MODEL_SPECS = {
  carbon: {
    id: "gemini-4-carbon",
    radioNeedle: "carbon",
    pickerNeedle: "currently carbon",
    displayName: "4 Carbon",
  },
  neon: {
    id: "gemini-4-neon",
    radioNeedle: "neon",
    pickerNeedle: "currently neon",
    displayName: "4 Neon",
  },
  hydrogen: {
    id: "gemini-4-hydrogen",
    radioNeedle: "hydrogen",
    pickerNeedle: "currently hydrogen",
    displayName: "4 Hydrogen",
  },
};

const THINKING_SPECS = {
  high: { radioPrefix: "high", displayName: "High" },
  medium: { radioPrefix: "medium", displayName: "Medium" },
  low: { radioPrefix: "low", displayName: "Low" },
};

function parseArgs(argv) {
  const opts = {
    host: "127.0.0.1",
    port: 9223,
    promptFile: null,
    resultFile: null,
    model: "carbon",
    thinking: "high",
    timeout: 900,
    accountIndex: null,
    temporary: true,
    requireUltra: true,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    const next = () => {
      if (i + 1 >= argv.length) throw new Error(`missing value for ${a}`);
      i += 1;
      return argv[i];
    };
    switch (a) {
      case "--host":
        opts.host = next();
        break;
      case "--port":
        opts.port = Number(next());
        break;
      case "--prompt-file":
        opts.promptFile = next();
        break;
      case "--result-file":
        opts.resultFile = next();
        break;
      case "--model":
        opts.model = next().toLowerCase();
        break;
      case "--thinking":
        opts.thinking = next().toLowerCase();
        break;
      case "--timeout":
        opts.timeout = Number(next());
        break;
      case "--account-index": {
        const raw = next();
        if (raw !== "" && raw !== "auto") {
          opts.accountIndex = Number(raw);
        }
        break;
      }
      case "--temporary":
        opts.temporary = true;
        break;
      case "--no-temporary":
        opts.temporary = false;
        break;
      case "--require-ultra":
        opts.requireUltra = true;
        break;
      case "--allow-any-tier":
        opts.requireUltra = false;
        break;
      default:
        throw new Error(`unknown argument: ${a}`);
    }
  }
  if (!opts.promptFile || !opts.resultFile) {
    throw new Error("--prompt-file and --result-file are required");
  }
  if (!MODEL_SPECS[opts.model]) {
    throw new Error(`unsupported --model: ${opts.model}`);
  }
  if (!THINKING_SPECS[opts.thinking]) {
    throw new Error(`unsupported --thinking: ${opts.thinking}`);
  }
  return opts;
}

function log(msg) {
  console.log(`[gemini-cdp] ${msg}`);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

class CDPClient {
  constructor(ws) {
    this.ws = ws;
    this.nextId = 1;
    this.pending = new Map();
    this.closed = false;

    ws.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(typeof event.data === "string" ? event.data : String(event.data));
      } catch {
        return;
      }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) {
          reject(new Error(`CDP ${msg.error.code ?? ""}: ${msg.error.message ?? JSON.stringify(msg.error)}`));
        } else {
          resolve(msg.result ?? {});
        }
      }
    });

    ws.addEventListener("close", () => {
      this.closed = true;
      for (const [, entry] of this.pending) {
        clearTimeout(entry.timer);
        entry.reject(new Error("CDP WebSocket closed unexpectedly"));
      }
      this.pending.clear();
    });
  }

  static async connect(wsUrl, timeoutMs = 15_000) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(wsUrl);
      const timer = setTimeout(() => {
        try {
          ws.close();
        } catch {
          // ignore
        }
        reject(new Error(`CDP WebSocket connect timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve(new CDPClient(ws));
      });
      ws.addEventListener("error", (err) => {
        clearTimeout(timer);
        reject(new Error(`CDP WebSocket error: ${err?.message ?? "connection failed"}`));
      });
    });
  }

  send(method, params = {}, sessionId = undefined, timeoutMs = 30_000) {
    if (this.closed) {
      return Promise.reject(new Error(`cannot send ${method}: CDP socket already closed`));
    }
    const id = this.nextId;
    this.nextId += 1;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP call ${method} timed out after ${timeoutMs}ms`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify(payload));
    });
  }

  async evalJson(sessionId, expression, timeoutMs = 30_000) {
    const res = await this.send(
      "Runtime.evaluate",
      {
        expression,
        awaitPromise: true,
        returnByValue: true,
      },
      sessionId,
      timeoutMs,
    );
    if (res.exceptionDetails) {
      const desc =
        res.exceptionDetails.exception?.description ||
        res.exceptionDetails.text ||
        "Runtime.evaluate exception";
      throw new Error(desc);
    }
    return res.result?.value;
  }

  close() {
    if (!this.closed) {
      this.closed = true;
      try {
        this.ws.close();
      } catch {
        // ignore
      }
    }
  }
}

async function probeAccountOnPage(cdp, sessionId, url, waitMs = 18_000) {
  await cdp.send("Page.navigate", { url }, sessionId);
  const deadline = Date.now() + waitMs;
  let editorSeenAt = 0;

  while (Date.now() < deadline) {
    const state = await cdp.evalJson(
      sessionId,
      `(() => {
        const href = location.href || "";
        const ready = document.readyState || "";
        const editor = Boolean(document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i]'));
        const modeBtn = document.querySelector('button[aria-label*="mode picker" i]');
        const signInBtn = Array.from(document.querySelectorAll('a, button')).some((el) => {
          const txt = (el.innerText || el.textContent || "").trim().toLowerCase();
          return txt === "sign in" && el instanceof HTMLElement && el.offsetParent !== null;
        });
        const signOutLinks = Array.from(document.querySelectorAll('a[href*="SignOutOptions"], a[aria-label*="Google Account"]'));
        const signedIn = signOutLinks.length > 0 && !signInBtn;
        const sidebar = document.querySelector('[aria-label="Side Navigation"], .mavatar-footer-left, side-navigation-v2');
        const tierBlob = (
          signOutLinks.map((a) => (a.innerText || a.textContent || "")).join(" ") +
          " " +
          (sidebar ? (sidebar.innerText || "") : "")
        );
        let tier = "Unknown";
        if (/\\bultra\\b/i.test(tierBlob)) tier = "Ultra";
        else if (/\\bpro\\b|\\badvanced\\b/i.test(tierBlob)) tier = "Pro";
        else if (signedIn && tierBlob.trim().length > 0) tier = "Standard";
        const authRedirect = href.includes("accounts.google.com");
        const uMatch = href.match(/\\/u\\/(\\d+)\\//);
        const resolvedIndex = uMatch ? Number(uMatch[1]) : 0;
        return {
          href,
          ready,
          editor,
          hasModeBtn: Boolean(modeBtn),
          signInBtn,
          signedIn,
          tier,
          authRedirect,
          resolvedIndex,
        };
      })()`,
    );

    if (state?.authRedirect) {
      return state;
    }
    if (state?.signInBtn && state?.editor) {
      return state;
    }
    if (state?.editor && state?.signedIn) {
      if (!editorSeenAt) editorSeenAt = Date.now();
      // Give the sidebar/mode picker up to 3.5s after editor mounts to hydrate Ultra badge + mode picker.
      if ((state.tier === "Ultra" && state.hasModeBtn) || Date.now() - editorSeenAt >= 3500) {
        return state;
      }
    }
    await sleep(400);
  }

  return await cdp.evalJson(
    sessionId,
    `(() => ({
      href: location.href || "",
      editor: Boolean(document.querySelector('rich-textarea .ql-editor')),
      hasModeBtn: Boolean(document.querySelector('button[aria-label*="mode picker" i]')),
      signInBtn: Array.from(document.querySelectorAll('a, button')).some((el) => (el.innerText || "").trim().toLowerCase() === "sign in"),
      signedIn: document.querySelectorAll('a[href*="SignOutOptions"]').length > 0,
      tier: "Unknown",
      authRedirect: (location.href || "").includes("accounts.google.com"),
      resolvedIndex: (() => { const m = (location.href || "").match(/\\/u\\/(\\d+)\\//); return m ? Number(m[1]) : 0; })(),
    }))()`,
  );
}

async function selectAndVerifyMode(cdp, sessionId, modelKey, thinkingKey, temporaryChat) {
  const modelSpec = MODEL_SPECS[modelKey];
  const thinkingSpec = THINKING_SPECS[thinkingKey];

  return await cdp.evalJson(
    sessionId,
    `(async () => {
      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
      const esc = async () => {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        await sleep(150);
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        await sleep(150);
      };
      const getModeBtn = () =>
        Array.from(document.querySelectorAll("button")).find((b) =>
          (b.getAttribute("aria-label") || "").toLowerCase().includes("mode picker"),
        );

      let tempActivated = false;
      if (${JSON.stringify(Boolean(temporaryChat))}) {
        const tempBtn = Array.from(document.querySelectorAll("button")).find((b) => {
          const lbl = ((b.getAttribute("aria-label") || "") + " " + (b.innerText || "")).toLowerCase();
          return lbl.includes("temporary chat") && b instanceof HTMLElement && b.offsetParent !== null;
        });
        if (tempBtn) {
          const beforeLbl = (tempBtn.getAttribute("aria-label") || tempBtn.innerText || "").toLowerCase();
          if (beforeLbl.includes("turn off")) {
            tempActivated = true;
          } else {
            tempBtn.click();
            await sleep(700);
            const afterBtn = Array.from(document.querySelectorAll("button")).find((b) =>
              ((b.getAttribute("aria-label") || "") + " " + (b.innerText || "")).toLowerCase().includes("temporary chat"),
            );
            const afterLbl = ((afterBtn?.getAttribute("aria-label") || "") + " " + (afterBtn?.innerText || "")).toLowerCase();
            tempActivated =
              afterBtn?.getAttribute("aria-pressed") === "true" ||
              afterLbl.includes("turn off") ||
              (document.body?.innerText || "").toLowerCase().includes("temporary chat");
          }
        }
      }

      // Wait briefly for mode picker after optional temporary-chat toggle.
      let modeBtn = getModeBtn();
      for (let i = 0; i < 15 && !modeBtn; i += 1) {
        await sleep(250);
        modeBtn = getModeBtn();
      }
      if (!modeBtn) {
        return {
          ok: false,
          category: "mode_picker_unavailable",
          reason: "Gemini mode picker button not found in DOM",
          temporaryChat: tempActivated,
        };
      }

      // Step 1: Select requested Gemini 4 model.
      modeBtn.click();
      await sleep(350);
      const modelNeedle = ${JSON.stringify(modelSpec.radioNeedle)};
      const modelRadios = Array.from(document.querySelectorAll('[role="menuitemradio"]'));
      const targetModel = modelRadios.find((el) =>
        (el.innerText || el.textContent || "").toLowerCase().includes(modelNeedle),
      );
      if (!targetModel) {
        const available = modelRadios.map((el) => (el.innerText || "").trim().replace(/\\s+/g, " "));
        await esc();
        return {
          ok: false,
          category: "model_unavailable",
          reason: "Requested model " + ${JSON.stringify(modelSpec.displayName)} + " not in mode picker (found: " + available.join("; ") + ")",
          temporaryChat: tempActivated,
        };
      }
      targetModel.click();
      await sleep(450);

      const pickerAfterModel = getModeBtn()?.getAttribute("aria-label") || "";
      if (!pickerAfterModel.toLowerCase().includes(${JSON.stringify(modelSpec.pickerNeedle)})) {
        return {
          ok: false,
          category: "model_unverified",
          reason: "Mode picker label did not confirm " + ${JSON.stringify(modelSpec.displayName)} + " (observed: " + pickerAfterModel + ")",
          temporaryChat: tempActivated,
        };
      }

      // Step 2: Select requested Thinking level.
      getModeBtn()?.click();
      await sleep(350);
      const thinkItem = Array.from(document.querySelectorAll('gem-menu-item, [role="menuitem"]')).find((el) =>
        (el.innerText || el.textContent || "").toLowerCase().includes("thinking level"),
      );
      if (!thinkItem) {
        await esc();
        return {
          ok: false,
          category: "thinking_level_unavailable",
          reason: "Thinking level submenu not present for " + ${JSON.stringify(modelSpec.displayName)},
          temporaryChat: tempActivated,
        };
      }
      thinkItem.click();
      await sleep(350);
      const thinkPrefix = ${JSON.stringify(thinkingSpec.radioPrefix)};
      const thinkRadios = Array.from(document.querySelectorAll('[role="menuitemradio"]'));
      const targetThink = thinkRadios.find((el) => {
        const txt = (el.innerText || el.textContent || "").trim().toLowerCase().replace(/^selected\\s+/, "");
        return txt === thinkPrefix || txt.startsWith(thinkPrefix + " ") || txt.startsWith(thinkPrefix + "\\n");
      });
      if (!targetThink) {
        const available = thinkRadios.map((el) => (el.innerText || "").trim().replace(/\\s+/g, " "));
        await esc();
        return {
          ok: false,
          category: "thinking_level_unavailable",
          reason: "Requested thinking level " + ${JSON.stringify(thinkingSpec.displayName)} + " not found (found: " + available.join("; ") + ")",
          temporaryChat: tempActivated,
        };
      }
      const targetThinkLabel = (targetThink.innerText || targetThink.textContent || "")
        .trim()
        .replace(/\\s+/g, " ");
      const targetModelLabel = (targetModel.innerText || targetModel.textContent || "")
        .trim()
        .replace(/\\s+/g, " ");
      targetThink.click();
      await sleep(500);

      let finalPicker = getModeBtn()?.getAttribute("aria-label") || "";
      const pickerLower = finalPicker.toLowerCase();
      const pickerConfirmsModel = pickerLower.includes(${JSON.stringify(modelSpec.pickerNeedle)});
      const pickerConfirmsThinking =
        pickerLower.includes(${JSON.stringify(modelSpec.pickerNeedle + " " + thinkingSpec.radioPrefix)});

      // If the closed picker aria-label already confirms BOTH model and thinking level
      // (e.g. "Open mode picker, currently Carbon High"), do not reopen the menu unnecessarily.
      if (pickerConfirmsModel && pickerConfirmsThinking) {
        return {
          ok: true,
          temporaryChat: tempActivated,
          verifiedModelLabel: targetModelLabel,
          verifiedThinkingLabel: targetThinkLabel,
          verifiedPickerLabel: finalPicker,
          menuExpandedAfter: getModeBtn()?.getAttribute("aria-expanded") || "false",
        };
      }

      // Otherwise (e.g. default Low thinking omitted from picker aria-label), reopen once to
      // check aria-checked="true" and then toggle the picker button closed cleanly.
      getModeBtn()?.click();
      await sleep(300);
      const thinkItem2 = Array.from(document.querySelectorAll('gem-menu-item, [role="menuitem"]')).find((el) =>
        (el.innerText || el.textContent || "").toLowerCase().includes("thinking level"),
      );
      if (thinkItem2) {
        thinkItem2.click();
        await sleep(300);
      }
      const checkedRadios = Array.from(document.querySelectorAll('[role="menuitemradio"][aria-checked="true"]')).map(
        (el) => (el.innerText || el.textContent || "").trim().replace(/\\s+/g, " "),
      );
      finalPicker = getModeBtn()?.getAttribute("aria-label") || "";

      // Close menu by clicking the editor / toggle button cleanly.
      if (getModeBtn()?.getAttribute("aria-expanded") === "true") {
        getModeBtn()?.click();
        await sleep(250);
      }

      const verifiedModelLabel =
        checkedRadios.find((txt) => txt.toLowerCase().includes(modelNeedle)) || null;
      const verifiedThinkingLabel =
        checkedRadios.find((txt) => {
          const clean = txt.toLowerCase().replace(/^selected\\s+/, "");
          return clean === thinkPrefix || clean.startsWith(thinkPrefix + " ");
        }) || null;

      if (!verifiedModelLabel || !verifiedThinkingLabel || !finalPicker.toLowerCase().includes(${JSON.stringify(modelSpec.pickerNeedle)})) {
        return {
          ok: false,
          category: "mode_unverified",
          reason: "Failed to independently verify model + thinking level (picker=" + finalPicker + ", checked=" + JSON.stringify(checkedRadios) + ")",
          temporaryChat: tempActivated,
        };
      }

      return {
        ok: true,
        temporaryChat: tempActivated,
        verifiedModelLabel,
        verifiedThinkingLabel,
        verifiedPickerLabel: finalPicker,
        menuExpandedAfter: getModeBtn()?.getAttribute("aria-expanded") || "false",
      };
    })()`,
    30_000,
  );
}

async function dismissOpenMenus(cdp, sessionId) {
  // Real CDP Escape key events dismiss Angular gem-popover menus reliably
  // (synthetic JS KeyboardEvents do not close CDK/gem-popover overlays).
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const expanded = await cdp.evalJson(
      sessionId,
      `Array.from(document.querySelectorAll('button[aria-expanded="true"]')).some((b) =>
        (b.getAttribute("aria-label") || "").toLowerCase().includes("mode picker") ||
        (b.getAttribute("aria-label") || "").toLowerCase().includes("upload"),
      )`,
    );
    if (!expanded) break;
    await cdp.send(
      "Input.dispatchKeyEvent",
      { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 },
      sessionId,
    );
    await cdp.send(
      "Input.dispatchKeyEvent",
      { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 },
      sessionId,
    );
    await sleep(250);
  }
}

async function submitPrompt(cdp, sessionId, promptText) {
  const counts = await cdp.evalJson(
    sessionId,
    `({
      priorQueries: document.querySelectorAll("user-query").length,
      priorTurns: document.querySelectorAll("model-response").length,
    })`,
  );
  const priorQueries = Number(counts?.priorQueries || 0);
  const priorTurns = Number(counts?.priorTurns || 0);

  // Select Quill editor contents via Range (never set editor.textContent = "", which destroys
  // Quill's internal <p><br></p> node and selection range) and insert via execCommand.
  let editorLen = await cdp.evalJson(
    sessionId,
    `(() => {
      const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i]');
      if (!(editor instanceof HTMLElement)) return -1;
      editor.focus();
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(editor);
        sel.removeAllRanges();
        sel.addRange(range);
      }
      document.execCommand("insertText", false, ${JSON.stringify(promptText)});
      return (editor.innerText || editor.textContent || "").trim().length;
    })()`,
    60_000,
  );
  if (editorLen < 0) {
    throw new Error("Gemini prompt editor not found when submitting");
  }

  if (editorLen === 0) {
    // Fallback to CDP Input.insertText if execCommand did not insert.
    await cdp.send("Input.insertText", { text: promptText }, sessionId, 60_000);
    await sleep(500);
    editorLen = await cdp.evalJson(
      sessionId,
      `(() => {
        const editor = document.querySelector('rich-textarea .ql-editor, [role="textbox"][aria-label*="prompt" i]');
        return (editor?.innerText || editor?.textContent || "").trim().length;
      })()`,
    );
  }

  if (!editorLen) {
    throw new Error("Failed to insert prompt text into Gemini editor");
  }
  await sleep(500);

  // Click exact visible Send message button (wait briefly for Angular form state to enable it).
  let sent = "not-found";
  for (let i = 0; i < 15; i += 1) {
    sent = await cdp.evalJson(
      sessionId,
      `(() => {
        const btn = document.querySelector('button[aria-label="Send message"]');
        if (
          btn instanceof HTMLElement &&
          btn.offsetParent !== null &&
          !btn.disabled &&
          btn.getAttribute("aria-disabled") !== "true"
        ) {
          btn.click();
          return "clicked";
        }
        return "not-ready";
      })()`,
    );
    if (sent === "clicked") break;
    await sleep(300);
  }
  if (sent !== "clicked") {
    throw new Error("Send message button not found or remained disabled after typing prompt");
  }

  // Confirm the turn actually submitted (fail fast instead of waiting out the full response timeout).
  let accepted = false;
  for (let i = 0; i < 25; i += 1) {
    await sleep(400);
    const after = await cdp.evalJson(
      sessionId,
      `({
        queries: document.querySelectorAll("user-query").length,
        turns: document.querySelectorAll("model-response").length,
      })`,
    );
    if (Number(after?.queries || 0) > priorQueries || Number(after?.turns || 0) > priorTurns) {
      accepted = true;
      break;
    }
  }
  if (!accepted) {
    const diag = await cdp.evalJson(
      sessionId,
      `({
        edLen: (document.querySelector("rich-textarea .ql-editor")?.innerText || "").trim().length,
        modeExpanded: document.querySelector('button[aria-label*="mode picker" i]')?.getAttribute("aria-expanded"),
        alerts: Array.from(document.querySelectorAll('[role="alert"], .mat-mdc-snack-bar-container')).map((e) => (e.innerText || "").trim()).filter(Boolean),
      })`,
    );
    throw new Error(
      `Clicked Send message but Gemini did not register a submitted turn within 10s (diag=${JSON.stringify(diag)})`,
    );
  }

  return priorTurns;
}

async function waitForAndExtractResponse(cdp, sessionId, priorTurns, timeoutMs) {
  const startTs = Date.now();
  const deadline = startTs + timeoutMs;
  let lastLogTs = 0;

  while (Date.now() < deadline) {
    const poll = await cdp.evalJson(
      sessionId,
      `(() => {
        const turns = document.querySelectorAll("model-response");
        if (turns.length <= ${Number(priorTurns)}) {
          return { status: "waiting" };
        }
        const last = turns[turns.length - 1];
        const content = last.querySelector("message-content");
        const text = (content?.innerText || "").trim();
        const footerComplete = Boolean(last.querySelector(".response-footer.complete"));
        const stopVisible = Array.from(document.querySelectorAll("button")).some((b) => {
          const lbl = (b.getAttribute("aria-label") || "").toLowerCase();
          return lbl.includes("stop") && b instanceof HTMLElement && b.offsetParent !== null;
        });
        const thinkingEl = last.querySelector("thinking-overlay, model-thoughts, .thoughts-header-button");
        const thoughtHead = (thinkingEl?.innerText || "").trim().replace(/\\s+/g, " ").slice(0, 100);
        if (footerComplete && !stopVisible && text.length > 0) {
          return { status: "done", chars: text.length, thoughtHead };
        }
        return {
          status: text.length > 0 ? "streaming" : "thinking",
          chars: text.length,
          footerComplete,
          stopVisible,
          hidden: document.hidden,
          thoughtHead,
        };
      })()`,
    );

    if (poll?.status === "done") {
      // Allow 1s for final footer/citations hydration before extracting Markdown.
      await sleep(1000);
      break;
    }

    const now = Date.now();
    // If Chromium backgrounded this tab while Gemini finished streaming, requestAnimationFrame
    // pauses and message-content will not paint until this dedicated tab is brought to front.
    if (poll?.hidden && !poll?.stopVisible && !poll?.footerComplete) {
      log("tab is hidden while stream completed; calling Page.bringToFront to wake rAF paint");
      await cdp.send("Page.bringToFront", {}, sessionId);
      await sleep(1000);
      continue;
    }
    if (now - lastLogTs >= 15_000) {
      const elapsed = Math.round((now - startTs) / 1000);
      const thoughtNote = poll?.thoughtHead ? ` thought=${JSON.stringify(poll.thoughtHead)}` : "";
      log(`status=${poll?.status ?? "unknown"} chars=${poll?.chars ?? 0}${thoughtNote} elapsed=${elapsed}s`);
      lastLogTs = now;
    }
    await sleep(2000);
  }

  if (Date.now() >= deadline) {
    throw new Error(`Gemini response timed out after ${Math.ceil(timeoutMs / 1000)}s`);
  }

  // Convert message-content DOM cleanly into structured Markdown + extract any cited links.
  const extracted = await cdp.evalJson(
    sessionId,
    `(() => {
      const turns = document.querySelectorAll("model-response");
      const last = turns[turns.length - 1];
      if (!last) return { markdown: "", citations: [] };
      const content = last.querySelector("message-content");
      if (!content) return { markdown: "", citations: [] };

      const inline = (node) => {
        if (node.nodeType === Node.TEXT_NODE) return node.nodeValue || "";
        if (node.nodeType !== Node.ELEMENT_NODE) return "";
        const tag = node.tagName.toUpperCase();
        if (tag === "BR") return "\\n";
        if (tag === "CODE" && node.parentElement?.tagName.toUpperCase() !== "PRE") {
          return "\`" + (node.textContent || "") + "\`";
        }
        const kids = Array.from(node.childNodes).map(inline).join("");
        if (tag === "STRONG" || tag === "B") return kids.trim() ? "**" + kids.trim() + "**" : "";
        if (tag === "EM" || tag === "I") return kids.trim() ? "*" + kids.trim() + "*" : "";
        if (tag === "A") {
          const href = node.getAttribute("href") || "";
          const label = kids.trim() || href;
          return href.startsWith("http") ? "[" + label + "](" + href + ")" : label;
        }
        return kids;
      };

      const blocks = (node, depth = 0) => {
        if (node.nodeType === Node.TEXT_NODE) {
          const t = (node.nodeValue || "").trim();
          return t ? t + "\\n\\n" : "";
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return "";
        const tag = node.tagName.toUpperCase();
        if (tag === "STYLE" || tag === "SCRIPT" || tag === "BUTTON" || tag === "MAT-ICON" || tag === "SOURCES-LIST") {
          return "";
        }
        if (/^H[1-6]$/.test(tag)) {
          const lvl = Number(tag[1]);
          const txt = Array.from(node.childNodes).map(inline).join("").trim();
          return txt ? "#".repeat(lvl) + " " + txt + "\\n\\n" : "";
        }
        if (tag === "P") {
          const txt = Array.from(node.childNodes).map(inline).join("").trim();
          return txt ? txt + "\\n\\n" : "";
        }
        if (tag === "HR") return "---\\n\\n";
        if (tag === "PRE") {
          const code = node.querySelector("code");
          const cls = code?.className || "";
          const langMatch = cls.match(/language-([a-zA-Z0-9_+-]+)/);
          const lang = langMatch ? langMatch[1] : "";
          const raw = (code ? code.textContent : node.textContent) || "";
          return "\`\`\`" + lang + "\\n" + raw.replace(/\\n+$/, "") + "\\n\`\`\`\\n\\n";
        }
        if (tag === "CODE-BLOCK") {
          const pre = node.querySelector("pre");
          if (pre) return blocks(pre, depth);
          const langEl = node.querySelector(".code-block-decoration span");
          const lang = (langEl?.textContent || "").trim().toLowerCase().replace(/[^a-z0-9_+-]/g, "");
          const raw = (node.querySelector("code")?.textContent || node.innerText || "").replace(/\\n+$/, "");
          return "\`\`\`" + lang + "\\n" + raw + "\\n\`\`\`\\n\\n";
        }
        if (tag === "BLOCKQUOTE") {
          const inner = Array.from(node.childNodes).map((c) => blocks(c, depth)).join("").trim();
          return inner ? inner.split("\\n").map((ln) => "> " + ln).join("\\n") + "\\n\\n" : "";
        }
        if (tag === "UL" || tag === "OL") {
          let idx = 1;
          const out = [];
          for (const li of Array.from(node.children)) {
            if (li.tagName.toUpperCase() !== "LI") continue;
            const prefix = "  ".repeat(depth) + (tag === "OL" ? idx + ". " : "- ");
            idx += 1;
            const nested = [];
            const inlineParts = [];
            for (const c of Array.from(li.childNodes)) {
              const ct = c.nodeType === Node.ELEMENT_NODE ? c.tagName.toUpperCase() : "";
              if (ct === "UL" || ct === "OL") {
                nested.push(blocks(c, depth + 1).replace(/\\n+$/, ""));
              } else if (ct === "P") {
                inlineParts.push(Array.from(c.childNodes).map(inline).join("").trim());
              } else {
                inlineParts.push(inline(c));
              }
            }
            const line = inlineParts.join(" ").replace(/\\s+/g, " ").trim();
            if (line) out.push(prefix + line);
            for (const n of nested) {
              if (n) out.push(n);
            }
          }
          return out.join("\\n") + (depth === 0 ? "\\n\\n" : "");
        }
        if (tag === "TABLE") {
          const rows = Array.from(node.querySelectorAll("tr")).map((tr) =>
            Array.from(tr.children).map((cell) =>
              Array.from(cell.childNodes).map(inline).join("").trim().replace(/\\|/g, "\\\\|").replace(/\\n+/g, " "),
            ),
          );
          if (rows.length === 0) return "";
          const header = "| " + rows[0].join(" | ") + " |";
          const sep = "| " + rows[0].map(() => "---").join(" | ") + " |";
          const body = rows.slice(1).map((r) => "| " + r.join(" | ") + " |");
          return [header, sep, ...body].join("\\n") + "\\n\\n";
        }
        return Array.from(node.childNodes).map((c) => blocks(c, depth)).join("");
      };

      let md = blocks(content).replace(/\\n{3,}/g, "\\n\\n").trim();
      if (!md) md = (content.innerText || "").trim();

      const seenUrls = new Set();
      const citations = [];
      for (const a of Array.from(last.querySelectorAll('sources-list a[href^="http"], message-content a[href^="http"]'))) {
        const href = a.getAttribute("href") || "";
        if (!href || seenUrls.has(href)) continue;
        seenUrls.add(href);
        citations.push({
          title: (a.innerText || a.getAttribute("aria-label") || href).trim().slice(0, 200),
          url: href,
        });
      }
      return { markdown: md, citations };
    })()`,
    30_000,
  );

  return extracted;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const promptText = fs.readFileSync(opts.promptFile, "utf8");
  const modelSpec = MODEL_SPECS[opts.model];

  const writeResult = (doc) => {
    fs.writeFileSync(opts.resultFile, JSON.stringify(doc, null, 2) + "\n", "utf8");
  };

  // Discover browser-level WebSocket URL from /json/version.
  const versionUrl = `http://${opts.host}:${opts.port}/json/version`;
  const resp = await fetch(versionUrl);
  if (!resp.ok) {
    writeResult({
      status: "blocked",
      category: "cdp_unreachable",
      reason: `Chrome CDP ${opts.host}:${opts.port} answered HTTP ${resp.status}`,
      verified_mode_dom: false,
    });
    process.exit(4);
  }
  const versionInfo = await resp.json();
  const wsUrl = versionInfo.webSocketDebuggerUrl;
  if (!wsUrl) {
    writeResult({
      status: "blocked",
      category: "cdp_unreachable",
      reason: `Chrome CDP ${opts.host}:${opts.port} omitted webSocketDebuggerUrl`,
      verified_mode_dom: false,
    });
    process.exit(4);
  }

  log(`connecting to ${opts.host}:${opts.port} (${versionInfo.Browser || "Chrome"})`);
  const cdp = await CDPClient.connect(wsUrl);
  let targetId = null;

  const cleanupTarget = async () => {
    if (targetId) {
      const tid = targetId;
      targetId = null;
      try {
        await cdp.send("Target.closeTarget", { targetId: tid }, undefined, 5_000);
        log(`closed dedicated tab target=${tid}`);
      } catch (err) {
        log(`warning: failed to close dedicated tab ${tid}: ${err.message}`);
      }
    }
    cdp.close();
  };

  const onSignal = () => {
    cleanupTarget().finally(() => process.exit(130));
  };
  process.once("SIGINT", onSignal);
  process.once("SIGTERM", onSignal);

  try {
    const openDedicatedTab = async () => {
      // Open a visible dedicated tab so Chromium does not freeze requestAnimationFrame()
      // during Gemini's streaming reveal; cleanupTarget always closes this tab on exit.
      const created = await cdp.send("Target.createTarget", { url: "about:blank" });
      targetId = created.targetId;
      log(`opened dedicated tab target=${targetId}`);
      const attached = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
      const sid = attached.sessionId;
      await cdp.send("Page.enable", {}, sid);
      await cdp.send("Runtime.enable", {}, sid);
      return sid;
    };

    const closeCurrentTab = async () => {
      if (targetId) {
        const tid = targetId;
        targetId = null;
        await cdp.send("Target.closeTarget", { targetId: tid }, undefined, 5_000);
        log(`closed dedicated tab target=${tid}`);
      }
    };

    let sessionId = await openDedicatedTab();

    // Build account probe list.
    const candidates =
      opts.accountIndex !== null
        ? [{ index: opts.accountIndex, url: `https://gemini.google.com/u/${opts.accountIndex}/app` }]
        : [
            { index: 0, url: "https://gemini.google.com/app" },
            { index: 1, url: "https://gemini.google.com/u/1/app" },
            { index: 2, url: "https://gemini.google.com/u/2/app" },
            { index: 3, url: "https://gemini.google.com/u/3/app" },
          ];

    let chosen = null;
    let lastProbe = null;
    let probeCount = 0;
    const seenResolved = new Set();

    for (const cand of candidates) {
      probeCount += 1;
      log(`probing Gemini session account_index=${cand.index} url=${cand.url}`);
      const probe = await probeAccountOnPage(
        cdp,
        sessionId,
        cand.url,
        opts.accountIndex !== null ? 30_000 : 16_000,
      );
      lastProbe = { ...probe, probedIndex: cand.index };
      log(
        `probe account_index=${cand.index} -> resolved_index=${probe.resolvedIndex} ` +
          `signed_in=${probe.signedIn} tier=${probe.tier} editor=${probe.editor} mode_btn=${probe.hasModeBtn}`,
      );

      if (probe.signedIn && probe.editor) {
        if (!opts.requireUltra || probe.tier === "Ultra") {
          chosen = {
            index: probe.resolvedIndex,
            tier: probe.tier,
            url: probe.href,
          };
          break;
        }
      }

      // Stop auto-probing if Google redirected a higher /u/N back to an already-checked index.
      if (opts.accountIndex === null && cand.index > 0 && seenResolved.has(probe.resolvedIndex)) {
        break;
      }
      seenResolved.add(probe.resolvedIndex);
    }

    if (!chosen) {
      const signedInAny = Boolean(lastProbe?.signedIn);
      const category = signedInAny && opts.requireUltra ? "ultra_tier_required" : "sign_in_required";
      const reason =
        category === "ultra_tier_required"
          ? `Signed-in Gemini session found (tier=${lastProbe?.tier ?? "Unknown"}), but Ultra tier is required (pass --account-index N or --allow-any-tier)`
          : "No signed-in Google AI Ultra session found on gemini.google.com (sign in via Chrome and retry)";
      log(`blocked (${category}): ${reason}`);
      writeResult({
        status: "blocked",
        category,
        reason,
        verified_mode_dom: false,
      });
      await cleanupTarget();
      process.exit(4);
    }

    // If auto-discovery navigated across multiple /u/N sessions on the probe tab,
    // open a fresh tab directly on the winning /u/N/app URL so Gemini's SPA starts clean.
    if (probeCount > 1) {
      const directUrl = `https://gemini.google.com/u/${chosen.index}/app`;
      await closeCurrentTab();
      sessionId = await openDedicatedTab();
      const fresh = await probeAccountOnPage(cdp, sessionId, directUrl, 30_000);
      if (!fresh.signedIn || !fresh.editor) {
        throw new Error(`Fresh tab at ${directUrl} failed to load signed-in Gemini editor`);
      }
      chosen.url = fresh.href;
    }

    log(`selected account_index=${chosen.index} tier=${chosen.tier} url=${chosen.url}`);

    // Select and independently verify model + thinking level.
    const modeCheck = await selectAndVerifyMode(
      cdp,
      sessionId,
      opts.model,
      opts.thinking,
      opts.temporary,
    );
    await dismissOpenMenus(cdp, sessionId);
    if (!modeCheck?.ok) {
      const cat = modeCheck?.category || "mode_unverified";
      const reason = modeCheck?.reason || "Mode verification failed";
      const isBlocked =
        cat === "mode_picker_unavailable" ||
        cat === "model_unavailable" ||
        cat === "thinking_level_unavailable";
      log(`${isBlocked ? "blocked" : "failed"} (${cat}): ${reason}`);
      writeResult({
        status: isBlocked ? "blocked" : "failed",
        category: cat,
        reason,
        account_index: chosen.index,
        account_tier: chosen.tier,
        gemini_url: chosen.url,
        temporary_chat: Boolean(modeCheck?.temporaryChat),
        verified_mode_dom: false,
      });
      await cleanupTarget();
      process.exit(isBlocked ? 4 : 6);
    }

    log(
      `verified mode DOM: picker="${modeCheck.verifiedPickerLabel}" ` +
        `model="${modeCheck.verifiedModelLabel}" thinking="${modeCheck.verifiedThinkingLabel}" ` +
        `temporary_chat=${modeCheck.temporaryChat}`,
    );

    const priorTurns = await submitPrompt(cdp, sessionId, promptText);
    log(`prompt submitted (chars=${promptText.length}, prior_turns=${priorTurns}); awaiting response...`);

    const extracted = await waitForAndExtractResponse(
      cdp,
      sessionId,
      priorTurns,
      Math.max(30, opts.timeout) * 1000,
    );
    const answerMarkdown = (extracted?.markdown || "").trim();
    if (!answerMarkdown) {
      throw new Error("Gemini completed turn but extracted answer was empty");
    }

    log(`response received (chars=${answerMarkdown.length}, citations=${extracted.citations?.length ?? 0})`);

    writeResult({
      status: "succeeded",
      category: null,
      reason: null,
      account_index: chosen.index,
      account_tier: chosen.tier,
      gemini_url: chosen.url,
      temporary_chat: Boolean(modeCheck.temporaryChat),
      verified_mode_dom: true,
      actual_model: modelSpec.id,
      actual_thinking_level: opts.thinking,
      verified_model_label: modeCheck.verifiedModelLabel,
      verified_thinking_label: modeCheck.verifiedThinkingLabel,
      verified_picker_label: modeCheck.verifiedPickerLabel,
      answer_markdown: answerMarkdown + "\n",
      citations: Array.isArray(extracted.citations) ? extracted.citations : [],
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    log(`error: ${message}`);
    writeResult({
      status: "failed",
      category: "driver_error",
      reason: message,
      verified_mode_dom: false,
    });
    await cleanupTarget();
    process.exit(6);
  }

  await cleanupTarget();
}

main().catch((err) => {
  console.error(`[gemini-cdp] fatal: ${err?.stack || err}`);
  process.exit(6);
});
