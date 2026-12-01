#!/usr/bin/env node
// deliverable-render — turn one Markdown file into one self-contained HTML page, and measure a page.
//
// Usage: node deliverable-render.js <source.md> <out.html> [--url-prefix <prefix>]
//        node deliverable-render.js --measure <page.md|page.html>
//   --url-prefix   what a local absolute path is appended to in a link or image URL.
//                  Default "file://"; the opener passes "file://wsl.localhost/<distro>" on WSL.
//   --measure      write nothing; print "page: ..." with what a reader faces (words showing,
//                  pictures, words before the first picture or section), then one "  over: ..."
//                  line for each limit the page is past.
//
// Called by bin/open-deliverable so a Markdown report never reaches the browser as raw text.
// The page carries no script and a Content-Security-Policy that allows none: a report can
// quote web content, and a quoted <script> or remote image must not act when the file opens.
//
// Page blocks: a fenced block whose first word is stats, bars, trend, flow, compare, verdict,
// ask, svg or fold is drawn as a part of the page instead of shown as code. The cheat sheet an
// agent reads is lib/deliverable-blocks.txt (`open-deliverable --kit`); the reasoning and the
// test behind the measured line are in harness/deliverable-locations.md.
"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const markdownit = require("./vendor/markdown-it/markdown-it.umd.min.js");

const CALLOUTS = { NOTE: "Note", TIP: "Tip", IMPORTANT: "Important", WARNING: "Warning", CAUTION: "Caution" };
const WORDS_PER_MINUTE = 230;
const TONES = new Set(["good", "bad", "warn", "plain"]);
// Blocks that turn a page into a designed one (cards, display type). A fold alone does not.
const BLOCKS = new Set(["stats", "bars", "trend", "flow", "fanin", "compare", "verdict", "ask", "svg"]);
// Blocks whose rows are read as text, so their words count as words showing.
const TEXT_BLOCKS = new Set(["stats", "bars", "flow", "fanin", "compare", "verdict", "ask"]);
// What a page may ask of its reader before the measured line says so: a page read in about two
// minutes, the answer first, a picture once it runs long, tables small enough to take in. The
// numbers are that reading target made countable, not a threshold learned from which pages a
// reader liked. Change them here; harness/deliverable-locations.md ("Page blocks and the
// measured line") says what they rest on.
const LIMITS = { words: 700, lead: 60, wordsBeforePicture: 350, cols: 5, rows: 12, bigChars: 12 };
// A flow of more steps than this is laid out in rows, and verdict text longer than this is set
// in body type: both squeezed words out of their boxes when drawn at display size.
const FLOW_ROW_STEPS = 4;
const VERDICT_DISPLAY_CHARS = 48;
// On a designed page an ordered list of this many or more one-line items, none longer than
// this, is drawn as a row of numbered chips; a stats label "Who: what" puts a Who this short
// above the number.
const CHIP_MIN = 3;
const CHIP_CHARS = 32;
const STAT_WHO_CHARS = 28;
const PANEL_LABEL_CHARS = 48; // a panel's first line past this is a headline, not a small label

function esc(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function encodePath(p) {
  return p.split("/").map((seg) => encodeURIComponent(seg)).join("/");
}

function countWords(s) {
  return (String(s).match(/[\p{L}\p{N}][\p{L}\p{N}'’.,%:/-]*/gu) || []).length;
}

function splitFrontMatter(text) {
  if (!/^---\r?\n/.test(text)) return { front: "", body: text };
  const m = /\r?\n(---|\.\.\.)[ \t]*(\r?\n|$)/.exec(text.slice(3));
  if (!m) return { front: "", body: text };
  const end = 3 + m.index;
  return { front: text.slice(text.indexOf("\n") + 1, end), body: text.slice(end + m[0].length) };
}

function inlineText(token) {
  return (token.children || [])
    .map((c) => (c.type === "text" || c.type === "code_inline" ? c.content : c.type === "softbreak" ? " " : ""))
    .join("");
}

function slugger() {
  const seen = new Map();
  return (text) => {
    const base = text.toLowerCase().trim().replace(/[^\p{L}\p{N}\s-]/gu, "").replace(/\s+/g, "-") || "section";
    const n = seen.get(base) || 0;
    seen.set(base, n + 1);
    return n ? `${base}-${n}` : base;
  };
}

// A relative link in the source is relative to the source's folder; the page is served from a
// cache folder, so every local reference is rewritten to an absolute file URL here.
function localUrl(raw, sourceDir, prefix) {
  if (!raw || raw.startsWith("#") || raw.startsWith("//") || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) return raw;
  const cut = raw.search(/[?#]/);
  const tail = cut === -1 ? "" : raw.slice(cut);
  let p = cut === -1 ? raw : raw.slice(0, cut);
  try {
    p = decodeURI(p);
  } catch {
    return raw;
  }
  return prefix + encodePath(path.resolve(sourceDir, p)) + tail;
}

function fenceLang(token) {
  return (token.info || "").trim().split(/\s+/)[0];
}

// "bad: 348 | Poker | note" -> { tone: "bad", cells: ["348", "Poker", "note"] }
function blockRow(line) {
  let tone = "";
  const m = /^([a-z]+):\s+/.exec(line);
  if (m && TONES.has(m[1])) {
    tone = m[1];
    line = line.slice(m[0].length);
  }
  return { tone, cells: line.split("|").map((c) => c.trim()) };
}

function blockRows(body) {
  return body.split(/\r?\n/).map((l) => l.trim()).filter(Boolean).map(blockRow);
}

// An svg block is a drawing, then optional caption rows written after its closing tag.
function svgParts(body) {
  let end = -1;
  for (const m of body.matchAll(/<\/svg\s*>/gi)) end = m.index + m[0].length;
  return end === -1 ? { drawing: body, rows: "" } : { drawing: body.slice(0, end), rows: body.slice(end) };
}

// "## good: What's real | Ask a fresh agent." on a designed page: the first cell becomes a small
// tag above the headline (above the title, on a first-level heading). It takes a tone word and
// a "|" together, so a heading that only contains one of them stays as it was written.
function headingTag(open, inl, state) {
  const m = /^([a-z]+):\s+/.exec(inl.content);
  if (!m || !TONES.has(m[1]) || !inl.content.includes("|")) return;
  const { md, env } = state;
  const scan = new md.inline.State(inl.content, md, env, []);
  // Let the Markdown parser step over escapes, code spans and link/image markup.
  // Its plain-text rule also consumes pipes, so scan ordinary text one character at a time.
  scan.pos = m[0].length;
  while (scan.pos < scan.posMax && scan.src[scan.pos] !== "|") {
    if (["\\", "`", "[", "!", "<"].includes(scan.src[scan.pos])) md.inline.skipToken(scan);
    else scan.pos++;
  }
  if (scan.pos === scan.posMax) return;
  const cut = scan.pos;
  const tag = inl.content.slice(m[0].length, cut).trim();
  const rest = inl.content.slice(cut + 1).trim();
  if (!tag || !rest) return;
  open.meta = { tag, tone: m[1] };
  inl.content = rest;
  inl.children = [];
  state.md.inline.parse(rest, state.md, state.env, inl.children);
  // The step that turns an escaped character back into text ran before this one; do its part.
  for (const c of inl.children) if (c.type === "text_special") c.type = "text";
}

// A short ordered list on a designed page is drawn as numbered chips: every item one line of
// text, numbered from 1. Anything longer or nested stays a list.
function chipList(t, i) {
  if (t[i].attrGet("start") !== null) return;
  const level = t[i].level;
  let items = 0;
  for (let j = i + 1; j < t.length && !(t[j].type === "ordered_list_close" && t[j].level === level); j++) {
    if (t[j].type !== "list_item_open") continue;
    const shape = [t[j + 1], t[j + 2], t[j + 3], t[j + 4]].map((k) => (k ? k.type : ""));
    if (shape.join(" ") !== "paragraph_open inline paragraph_close list_item_close") return;
    if ([...inlineText(t[j + 2])].length > CHIP_CHARS) return;
    items++;
    j += 4;
  }
  if (items >= CHIP_MIN) t[i].attrJoin("class", "k-chips");
}

function firstNumber(s) {
  const m = /-?\d[\d,]*(\.\d+)?/.exec(s);
  return m ? Number(m[0].replace(/,/g, "")) : NaN;
}

// A drawing the source wrote is rebuilt from an allowlist, so nothing reaches the page as it was
// written: an element off the list is dropped with everything inside it, an attribute off the
// list is dropped, and every open element is closed so a cut-off drawing cannot swallow the page.
const SVG_EL = new Set(["svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "title", "desc", "defs", "marker"]);
const SVG_ATTR = new Set(["viewbox", "d", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "width", "height", "points", "class", "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-dasharray", "opacity", "transform", "text-anchor", "font-size", "font-weight", "dominant-baseline", "id", "marker-end", "marker-start", "markerwidth", "markerheight", "refx", "refy", "orient", "role", "aria-label", "aria-hidden", "preserveaspectratio"]);
const ENTITIES = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"' };

function safeSvg(src, problems) {
  const open = [];
  const dropped = new Set();
  let out = "";
  let last = 0;
  let m;
  const tag = /<(\/?)([a-zA-Z][\w:-]*)((?:"[^"]*"|'[^']*'|[^>"'])*)>/g;
  const text = (t) => {
    if (open.length) out += esc(t.replace(/&(amp|lt|gt|quot);/g, (e) => ENTITIES[e]));
  };
  while ((m = tag.exec(src))) {
    text(src.slice(last, m.index));
    last = tag.lastIndex;
    const name = m[2].toLowerCase();
    const closing = m[1] === "/";
    const selfClose = /\/\s*$/.test(m[3]);
    if (!SVG_EL.has(name)) {
      if (closing) continue;
      if (!dropped.has(name)) problems.push(`svg: <${name}> is not allowed and was dropped`);
      dropped.add(name);
      if (!selfClose) {
        const end = new RegExp(`</${name.replace(/[^\w:-]/g, "")}\\s*>`, "i").exec(src.slice(last));
        last = end ? last + end.index + end[0].length : src.length;
        tag.lastIndex = last;
      }
      continue;
    }
    if (closing) {
      const at = open.lastIndexOf(name);
      if (at !== -1) while (open.length > at) out += `</${open.pop()}>`;
      continue;
    }
    if (!open.length && name !== "svg") continue;
    let attrs = "";
    const attr = /([a-zA-Z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
    let a;
    while ((a = attr.exec(m[3]))) {
      const key = a[1];
      const val = a[2] !== undefined ? a[2] : a[3];
      if (!SVG_ATTR.has(key.toLowerCase())) continue;
      if (/url\(/i.test(val) && !/^url\(#[\w-]+\)$/.test(val.trim())) continue;
      if (/javascript:|data:|expression\(/i.test(val)) continue;
      if ((key === "fill" || key === "stroke") && /^#[0-9a-f]{3,8}$/i.test(val.trim())) {
        problems.push(`svg: fixed colour ${val} will not follow dark mode; use class="f-good", "s-ink" and the like`);
      }
      attrs += ` ${key}="${esc(val)}"`;
    }
    out += `<${name}${attrs}${selfClose ? "/" : ""}>`;
    if (!selfClose) open.push(name);
  }
  text(src.slice(last));
  while (open.length) out += `</${open.pop()}>`;
  if (!out) problems.push("svg: no <svg> element in the block, nothing drawn");
  return out;
}

// True when the page uses a block that makes it a designed page, at the top level or inside a
// fold or a compare panel (whose bodies are Markdown and are only parsed when they are drawn).
function usesBlocks(tokens) {
  const nestedBlock = /^[ \t]*(?:```|~~~)[ \t]*(?:stats|bars|trend|flow|compare|verdict|ask|svg)\b/m;
  return tokens.some((t) => {
    if (t.type !== "fence") return false;
    const lang = fenceLang(t);
    return BLOCKS.has(lang) || (lang === "fold" && nestedBlock.test(t.content));
  });
}

// What the reader faces, counted on the page's own top-level tokens. Text inside a fold is
// counted apart, because it is behind a click. Code is not counted as words.
function measureTokens(tokens, m) {
  let sawBreak = false;
  let cols = 0;
  let rowsInTable = 0;
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type === "heading_open" && t.tag === "h2") sawBreak = true;
    if (t.type === "heading_open" && t.meta && t.meta.tag) {
      const w = countWords(t.meta.tag); // a heading's tag is read, so it is counted; the tone word is not
      m.words += w;
      if (!sawBreak) m.lead += w;
    }
    if (t.type === "fence") {
      const lang = fenceLang(t);
      if (lang === "fold") m.foldWords += countWords(t.content);
      else sawBreak = true;
      // A drawing nested in a panel is looked at, not read: its markup and fence lines are not words.
      if (TEXT_BLOCKS.has(lang)) m.words += countWords(t.content.replace(/<svg[\s\S]*?<\/svg\s*>/gi, " ").replace(/^\s*(?:`{3,}|~{3,}).*$/gm, " ").replace(/^(good|bad|warn|plain):/gm, ""));
      if (lang === "svg") m.words += countWords(svgParts(t.content).rows.replace(/^(good|bad|warn|plain):/gm, ""));
    }
    if (t.type === "inline" && !(tokens[i - 1] && tokens[i - 1].type === "heading_open" && tokens[i - 1].tag === "h1")) {
      const kids = t.children || [];
      const w = countWords(kids.filter((c) => c.type === "text" || c.type === "code_inline").map((c) => c.content).join(" "));
      m.words += w;
      if (!sawBreak) m.lead += w;
      if (kids.some((c) => c.type === "image")) sawBreak = true;
    }
    if (t.type === "table_open") {
      rowsInTable = 0;
      sawBreak = true;
    }
    if (t.type === "tr_open") cols = 0;
    if (t.type === "th_open" || t.type === "td_open") m.maxCols = Math.max(m.maxCols, ++cols);
    if (t.type === "tr_close") rowsInTable++;
    if (t.type === "table_close") m.maxRows = Math.max(m.maxRows, rowsInTable - 1);
  }
}

// On a designed page each second-level heading starts a card that runs to the next one.
function wrapCards(tokens, Token) {
  const out = [];
  let open = false;
  const html = (s) => {
    const k = new Token("html_block", "", 0);
    k.content = s;
    return k;
  };
  for (const t of tokens) {
    if (t.type === "heading_open" && t.tag === "h2") {
      if (open) out.push(html("</section>\n"));
      out.push(html('<section class="k-card">\n'));
      open = true;
    }
    out.push(t);
  }
  if (open) out.push(html("</section>\n"));
  return out;
}

function build(sourcePath, prefix) {
  const sourceDir = path.dirname(sourcePath);
  const md = markdownit({ html: false, linkify: true });
  const outline = [];
  const slug = slugger();
  const page = { blocks: false, words: 0, lead: 0, figures: 0, maxCols: 0, maxRows: 0, foldWords: 0, problems: [] };
  let nested = 0; // inside a fold or a compare panel, whose Markdown is parsed while it is drawn
  let folded = 0; // inside a fold: a picture there is not showing
  const inline = (s) => md.renderInline(s);
  const tone = (r) => (r.tone ? ` t-${r.tone}` : "");
  const shown = (s) => s.replace(/[*_`]/g, "").trim(); // a cell as read, without Markdown marks
  const picture = () => {
    if (!folded) page.figures++;
  };
  const inner = (src) => {
    nested++;
    try {
      return md.render(src);
    } finally {
      nested--;
    }
  };

  md.core.ruler.push("deliverable_page", (state) => {
    const top = !state.inlineMode && nested === 0;
    const t = state.tokens;
    if (top) page.blocks = usesBlocks(t);
    for (let i = 0; i < t.length; i++) {
      const tok = t[i];
      if (page.blocks && tok.type === "ordered_list_open") chipList(t, i);
      if (tok.type === "heading_open" && t[i + 1] && t[i + 1].type === "inline") {
        // Before the id, the contents entry and the page title are taken from the heading.
        if (top && page.blocks && (tok.tag === "h1" || tok.tag === "h2")) headingTag(tok, t[i + 1], state);
        const text = inlineText(t[i + 1]);
        const id = slug(text);
        tok.attrSet("id", id);
        if (top) outline.push({ level: Number(tok.tag.slice(1)), text, id });
      }
      if (tok.type === "blockquote_open" && t[i + 2] && t[i + 2].type === "inline") {
        const kids = t[i + 2].children || [];
        const m = kids[0] && kids[0].type === "text" && /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/.exec(kids[0].content);
        if (m) {
          tok.attrJoin("class", `callout callout-${m[1].toLowerCase()}`);
          kids.shift();
          if (kids[0] && kids[0].type === "softbreak") kids.shift();
          const label = new state.Token("html_inline", "", 0);
          label.content = `<strong class="callout-title">${CALLOUTS[m[1]]}</strong> `;
          kids.unshift(label);
        }
      }
      if (tok.type === "list_item_open" && t[i + 2] && t[i + 2].type === "inline") {
        const kids = t[i + 2].children || [];
        const m = kids[0] && kids[0].type === "text" && /^\[([ xX])\]\s+/.exec(kids[0].content);
        if (m) {
          const done = m[1] !== " ";
          kids[0].content = kids[0].content.slice(m[0].length);
          tok.attrJoin("class", done ? "task task-done" : "task");
          const box = new state.Token("html_inline", "", 0);
          box.content = `<span class="box" role="img" aria-label="${done ? "done" : "not done"}">${done ? "✓" : ""}</span>`;
          kids.unshift(box);
        }
      }
      if (tok.type !== "inline") continue;
      for (const c of tok.children || []) {
        if (c.type === "link_open") {
          const href = c.attrGet("href");
          const next = localUrl(href, sourceDir, prefix);
          c.attrSet("href", next);
          if (/^https?:/i.test(next)) c.attrSet("rel", "noopener noreferrer");
        } else if (c.type === "image") {
          c.attrSet("src", localUrl(c.attrGet("src"), sourceDir, prefix));
          c.attrSet("loading", "lazy");
        }
      }
    }
    if (!top) return;
    measureTokens(t, page);
    if (page.blocks) state.tokens = wrapCards(t, state.Token);
  });

  const draw = {
    stats(body) {
      picture();
      // A label written "Poker: logged experiments" puts a short "Poker" above the number. One
      // label in the block whose name is too long to sit there keeps every label as written, so
      // the same "Name: what" pattern never comes out two ways in one row of cards.
      const rs = blockRows(body);
      const nameOf = (label) => {
        const cut = label.indexOf(": ");
        if (cut <= 0) return null;
        return cut <= STAT_WHO_CHARS && !/[`*_[]/.test(label.slice(0, cut)) ? label.slice(0, cut) : "";
      };
      const named = !rs.some((r) => nameOf(r.cells[1] || "") === "");
      // Every number in the block is drawn at one size: the size at which the longest of them
      // fits its card on one line (--n is that length). A long number makes the row smaller
      // instead of running into the next card; past the limit it stops being big.
      const lengths = rs.map((r) => [...shown(r.cells[0] || "")].length);
      const size = Math.max(3, Math.min(Math.max(0, ...lengths), 24));
      return `<div class="k-stats" data-block="stats">${rs.map((r, i) => {
        const big = shown(r.cells[0] || "");
        const n = lengths[i];
        if (n > LIMITS.bigChars) page.problems.push(`stats: "${big}" is ${n} characters (limit ${LIMITS.bigChars}): keep the big number short and put the rest in its label`);
        const label = r.cells[1] || "";
        const who = (named && nameOf(label)) || "";
        const cut = label.indexOf(": ");
        // k-fit is the box the number is measured against; the card itself cannot be, because
        // a card shares its lines with the rest of its row (see .k-stat in the stylesheet).
        return `<div class="k-stat${tone(r)}">${who ? `<div class="k-who">${inline(who)}</div>` : ""}` +
          `<div class="k-fit"><div class="k-big" style="--n:${size}">${inline(r.cells[0] || "")}</div></div>` +
          `<div class="k-what">${inline(who ? label.slice(cut + 2) : label)}</div>${r.cells[2] ? `<p>${inline(r.cells[2])}</p>` : ""}</div>`;
      }).join("")}</div>\n`;
    },
    bars(body) {
      picture();
      const rs = blockRows(body);
      const max = Math.max(...rs.map((r) => firstNumber(r.cells[1] || "")).filter((n) => !Number.isNaN(n)), 0) || 1;
      return `<div class="k-bars" data-block="bars" role="img" aria-label="Bar chart">${rs.map((r) => {
        const n = firstNumber(r.cells[1] || "");
        const pct = Number.isNaN(n) ? 0 : Math.max(1, Math.min(100, Math.round((100 * n) / max)));
        return `<div class="k-bar${tone(r)}"><span class="k-bar-label">${inline(r.cells[0] || "")}</span>` +
          `<span class="k-bar-track"><span class="k-bar-fill" style="width:${pct}%"></span></span>` +
          `<span class="k-bar-value">${inline(r.cells[1] || "")}</span></div>`;
      }).join("")}</div>\n`;
    },
    trend(body) {
      const rs = blockRows(body).filter((r) => !Number.isNaN(firstNumber(r.cells[1] || "")));
      if (rs.length < 2) {
        page.problems.push("trend: needs at least two 'label | number' lines");
        return "";
      }
      picture();
      const vals = rs.map((r) => firstNumber(r.cells[1]));
      const lo = Math.min(...vals, 0);
      const hi = Math.max(...vals);
      const W = 640, H = 220, L = 14, R = 14, T = 34, B = 40;
      const x = (i) => L + (i * (W - L - R)) / (rs.length - 1);
      const y = (v) => T + (1 - (v - lo) / ((hi - lo) || 1)) * (H - T - B);
      const pts = vals.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
      const lastI = rs.length - 1;
      const dot = (i, cls) => `<circle cx="${x(i).toFixed(1)}" cy="${y(vals[i]).toFixed(1)}" r="5" class="${cls}"/>`;
      const lab = (i, anchor) => `<text x="${x(i).toFixed(1)}" y="${(y(vals[i]) - 12).toFixed(1)}" text-anchor="${anchor}" class="k-t-val">${esc(rs[i].cells[1])}</text>` +
        `<text x="${x(i).toFixed(1)}" y="${H - 12}" text-anchor="${anchor}" class="k-t-x">${esc(rs[i].cells[0])}</text>`;
      return `<figure class="k-trend" data-block="trend"><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Trend from ${rs[0].cells[1]} to ${rs[lastI].cells[1]}`)}">` +
        `<line x1="${L}" y1="${y(lo).toFixed(1)}" x2="${W - R}" y2="${y(lo).toFixed(1)}" class="k-t-base"/>` +
        `<polyline points="${pts}" class="k-t-line"/>${vals.map((_, i) => (i === 0 || i === lastI ? "" : dot(i, "k-t-dot"))).join("")}` +
        `${dot(0, "k-t-end")}${dot(lastI, "k-t-end k-t-now")}${lab(0, "start")}${lab(lastI, "end")}</svg></figure>\n`;
    },
    flow(body) {
      picture();
      const steps = blockRows(body);
      const cols = steps.length % 3 === 0 || steps.length === 5 ? 3 : 4;
      const many = steps.length > FLOW_ROW_STEPS ? ` k-many" style="--cols:${cols}` : "";
      return `<div class="k-flow${many}" data-block="flow">${steps.map((r, i) =>
        `<div class="k-step${tone(r)}"><i>${i + 1}</i><b>${inline(r.cells[0] || "")}</b>` +
        `${r.cells[1] ? `<span>${inline(r.cells[1])}</span>` : ""}</div>`).join('<div class="k-arrow" aria-hidden="true"></div>')}</div>\n`;
    },
    // Several things lead to one: a row for each of them, the last row what they lead to. Each
    // line starts at the middle of its row (the rows are equal in height) and ends at the
    // middle of the result, so the drawing holds for any number of rows and any text length.
    fanin(body) {
      const rs = blockRows(body);
      if (rs.length < 3) {
        page.problems.push("fanin: needs at least two lines that lead somewhere and a last line for where they lead");
        return "";
      }
      picture();
      const out = rs[rs.length - 1];
      const ins = rs.slice(0, -1);
      const lines = ins.map((_, i) => `M0,${(((i + 0.5) * 100) / ins.length).toFixed(1)} L100,50`).join(" ");
      const labelled = out.cells.length > 1;
      return `<div class="k-fanin" data-block="fanin"><div class="k-fan-ins">${ins.map((r) =>
        `<div class="k-fan-in${tone(r)}"><b>${inline(r.cells[0] || "")}</b>${r.cells[1] ? `<span>${inline(r.cells[1])}</span>` : ""}</div>`).join("")}</div>` +
        `<div class="k-fan-lines" aria-hidden="true"><svg viewBox="0 0 100 100" preserveAspectRatio="none"><path d="${lines}"/></svg></div>` +
        `<div class="k-fan-out${tone(out)}">${labelled ? `<span>${inline(out.cells[0])}</span>` : ""}` +
        `<b>${inline(out.cells.slice(labelled ? 1 : 0).join(" | "))}</b></div></div>\n`;
    },
    compare(body) {
      picture();
      const panels = body.split(/^\s*---\s*$/m).map((p) => p.trim()).filter(Boolean).map((p) => {
        const nl = p.indexOf("\n");
        return { head: blockRow(nl === -1 ? p : p.slice(0, nl)), rest: nl === -1 ? "" : p.slice(nl + 1) };
      });
      // A first line written as a sentence, or too long for a label, is set as the panel's
      // headline. One such panel makes them all headlines, so the panels of a block match.
      const headed = panels.some(({ head }) => {
        const t = shown(head.cells.join(" | "));
        return /[.!?]["'”’)]?$/.test(t) || [...t].length > PANEL_LABEL_CHARS;
      });
      return `<div class="k-compare k-n${Math.min(panels.length, 3)}" data-block="compare">${panels.map(({ head, rest }) =>
        `<div class="k-panel${tone(head)}"><div class="${headed ? "k-panel-head" : "k-panel-title"}">` +
        `${inline(head.cells.join(" | "))}</div>${inner(rest)}</div>`).join("")}</div>\n`;
    },
    verdict(body) {
      picture();
      return `<div class="k-verdict" data-block="verdict">${blockRows(body).map((r) =>
        `<div class="k-v${tone(r)}${[...shown(r.cells[1] || "")].length > VERDICT_DISPLAY_CHARS ? " k-long" : ""}">` +
        `<span>${inline(r.cells[0] || "")}</span>${inline(r.cells[1] || "")}</div>`).join("")}</div>\n`;
    },
    ask(body) {
      return `<div class="k-asks" data-block="ask">${blockRows(body).map((r, i) =>
        `<div class="k-ask"><div class="k-num">${i + 1}</div><div><b>${inline(r.cells[0] || "")}</b>` +
        `${r.cells[1] ? `<span>${inline(r.cells[1])}</span>` : ""}</div></div>`).join("")}</div>\n`;
    },
    // Rows after the drawing are captions, laid out in equal columns under it, so a drawing
    // whose points sit at the middle of each column gets a label under each point. `svg icon`
    // keeps a drawing small, with the text that follows beside it.
    svg(body, info) {
      const { drawing, rows } = svgParts(body);
      const drawn = safeSvg(drawing, page.problems);
      if (drawn) picture();
      const caps = blockRows(rows);
      const icon = !caps.length && /^svg\s+icon\b/.test(info);
      const under = caps.length
        ? `<figcaption class="k-caps" style="--cols:${caps.length}">${caps.map((r) =>
          `<div class="k-cap${tone(r)}">${r.cells.length > 1 ? `<span>${inline(r.cells[0])}</span>` : ""}` +
          `${inline(r.cells.slice(r.cells.length > 1 ? 1 : 0).join(" | "))}</div>`).join("")}</figcaption>`
        : "";
      return `<figure class="k-svg${icon ? " k-icon" : ""}" data-block="svg">${drawn}${under}</figure>\n`;
    },
  };

  // A heading's tag is drawn above it: inside the card, because the card opens before the heading.
  md.renderer.rules.heading_open = (tokens, idx, options, env, self) => {
    const tok = tokens[idx];
    const above = tok.meta && tok.meta.tag
      ? `<p class="${tok.tag === "h1" ? "k-eyebrow" : "k-tag"} t-${tok.meta.tone}">${inline(tok.meta.tag)}</p>\n`
      : "";
    return above + self.renderToken(tokens, idx, options);
  };

  md.renderer.rules.table_open = () => '<div class="table-wrap"><table>\n';
  md.renderer.rules.table_close = () => "</table></div>\n";
  const drawImage = md.renderer.rules.image; // the stock rule fills in the alt text
  md.renderer.rules.image = (...rule) => {
    picture();
    return drawImage(...rule);
  };
  md.renderer.rules.fence = (tokens, idx) => {
    const tok = tokens[idx];
    const info = (tok.info || "").trim();
    const lang = fenceLang(tok);
    if (lang === "fold") {
      folded++;
      try {
        return `<details class="k-fold"><summary>${esc(info.slice(4).trim() || "More")}</summary>\n${inner(tok.content)}</details>\n`;
      } finally {
        folded--;
      }
    }
    if (BLOCKS.has(lang)) return draw[lang](tok.content, info);
    const pre = `<pre${lang ? ` data-lang="${esc(lang)}"` : ""}><code>${esc(tok.content)}</code></pre>\n`;
    if (lang !== "mermaid") return pre;
    return `<figure class="diagram-source"><figcaption>Diagram source (Mermaid), shown as text</figcaption>${pre}</figure>\n`;
  };
  return { md, outline, page };
}

// The list is emitted twice because the page has no script: a side column on a wide screen and
// a closed <details> on a narrow one, switched by a media query.
function outlineHtml(outline) {
  const items = outline.filter((h) => h.level === 2 || h.level === 3);
  if (items.length < 3) return { side: "", top: "" };
  const lis = items.map((h) => `<li class="l${h.level}"><a href="#${esc(h.id)}">${esc(h.text)}</a></li>`).join("\n");
  return {
    side: `<nav class="outline outline-side" aria-label="Contents"><p>Contents</p><ol>\n${lis}\n</ol></nav>`,
    top: `<details class="outline outline-top"><summary>Contents</summary><ol>\n${lis}\n</ol></details>\n`,
  };
}

function formatBytes(n) {
  return n < 1024 ? `${n} B` : n < 1048576 ? `${Math.round(n / 1024)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

function stamp(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

const CSS = fs.readFileSync(path.join(__dirname, "deliverable-page.css"), "utf8");

// The page and what was counted on it. A page that uses blocks is laid out as a designed page:
// display type, a card per second-level heading and no contents list (it is short by design).
function renderPage(sourcePath, prefix) {
  const raw = fs.readFileSync(sourcePath, "utf8");
  const stat = fs.statSync(sourcePath);
  const { front, body } = splitFrontMatter(raw);
  const { md, outline, page } = build(sourcePath, prefix);
  const html = md.render(body);
  const h1 = outline.find((h) => h.level === 1);
  const title = h1 ? h1.text : path.basename(sourcePath);
  const words = (body.match(/\S+/g) || []).length;
  const minutes = Math.max(1, Math.round(words / WORDS_PER_MINUTE));
  const nav = page.blocks ? { side: "", top: "" } : outlineHtml(outline);
  const frontBlock = front.trim()
    ? `<details class="front-matter"><summary>Front matter</summary><pre><code>${esc(front.trim())}</code></pre></details>\n`
    : "";
  // The source's path and facts: across the top of a plain report, a quiet last line on a
  // designed page, whose first screen belongs to the answer.
  const bar = (el) => `<${el} class="source-bar">
<span class="source-path" title="Click to select the path of the Markdown source">${esc(sourcePath)}</span>
<span class="source-facts">${formatBytes(stat.size)} · about ${minutes} min · saved ${stamp(stat.mtime)}</span>
</${el}>
`;
  const out = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: file:; style-src 'unsafe-inline'">
<meta name="generator" content="open-deliverable (markdown)">
<title>${esc(title)}</title>
<style>
${CSS}</style>
</head>
<body${page.blocks ? ' class="k-page"' : ""}>
${page.blocks ? "" : bar("header")}<div class="layout${nav.side ? " has-outline" : ""}">
${nav.side}
<main>
${nav.top}${frontBlock}${html}</main>
</div>
${page.blocks ? bar("footer") : ""}</body>
</html>
`;
  return { html: out, page };
}

function render(sourcePath, prefix) {
  return renderPage(sourcePath, prefix).html;
}

// A hand-written HTML page is measured from its text: words outside <details>, tables by their
// rows and cells, and pictures as svg, img or canvas elements, a <figure> (counted once whatever
// it wraps), any element marked role="img", and this renderer's own blocks. A chart drawn from
// styled boxes with neither a <figure> nor role="img" around it cannot be told from layout and
// is not counted.
const HTML_PICTURE = /<(?:svg|img|canvas)\b|<(?!svg\b|img\b|canvas\b)[a-z][a-z0-9]*\b[^>]*\brole\s*=\s*["']?img\b/gi;
// A chart drawn with plain boxes is not seen as a picture.
function measureHtml(text) {
  const m = { words: 0, lead: 0, figures: 0, maxCols: 0, maxRows: 0, foldWords: 0, problems: [] };
  const body = text.replace(/<(script|style|title)\b[\s\S]*?<\/\1>/gi, " ")
    .replace(/<(header|footer) class="source-bar">[\s\S]*?<\/\1>/i, " "); // this renderer's own path bar is not page text
  const strip = (s) => s.replace(/<svg\b[\s\S]*?<\/svg>/gi, " ").replace(/<[^>]+>/g, " ").replace(/&[a-z#0-9]+;/gi, " ");
  const showing = body.replace(/<details\b[\s\S]*?<\/details>/gi, " ");
  const outsideFigures = showing.replace(/<figure\b[\s\S]*?<\/figure>/gi, " ");
  m.figures = (showing.match(/<figure\b/gi) || []).length + (outsideFigures.match(HTML_PICTURE) || []).length +
    (showing.match(/<div\b[^>]*\bdata-block="(?:stats|bars|flow|compare|verdict)"/gi) || []).length;
  for (const t of showing.match(/<table\b[\s\S]*?<\/table>/gi) || []) {
    const trs = t.match(/<tr\b[\s\S]*?<\/tr>/gi) || [];
    m.maxRows = Math.max(m.maxRows, trs.length - 1);
    for (const tr of trs) m.maxCols = Math.max(m.maxCols, (tr.match(/<t[dh]\b/gi) || []).length);
  }
  m.foldWords = countWords((body.match(/<details\b[\s\S]*?<\/details>/gi) || []).map(strip).join(" "));
  m.words = countWords(strip(showing.replace(/<h1\b[\s\S]*?<\/h1>/gi, " "))); // the title is not counted, as on a Markdown page
  const firstBreak = body.search(/<(?:h2|svg|img|canvas|table|section|figure)\b|<[a-z][a-z0-9]*\b[^>]*\brole\s*=\s*["']?img\b/i);
  const h1End = body.search(/<\/h1>/i);
  m.lead = countWords(strip(body.slice(h1End === -1 ? 0 : h1End, firstBreak === -1 ? body.length : Math.max(firstBreak, h1End))));
  return m;
}

function measureFile(file) {
  if (/\.html?$/i.test(file)) return measureHtml(fs.readFileSync(file, "utf8"));
  return renderPage(file, "file://").page;
}

// The line an agent reads after it opens a page, and the reasons when the page is past a limit.
// `brief` is the same reasons without the advice, for the one line an open prints: "over the
// page budget:" and each limit the page is past, then each kind of block that reported a
// problem. A broken block is not a matter of budget, so it is never filed under that heading.
function verdict(m) {
  const past = []; // [what is past a limit, how to fix it]
  if (m.words > LIMITS.words) past.push([`${m.words} words on the page (budget ${LIMITS.words})`, "cut, or move evidence into a fold or a linked file"]);
  if (m.lead > LIMITS.lead) past.push([`${m.lead} words before the first picture or section (budget ${LIMITS.lead})`, "lead with the answer"]);
  if (m.words > LIMITS.wordsBeforePicture && m.figures === 0) past.push(["no picture", "draw the one claim that matters, or say it in the reply instead of a page"]);
  if (m.maxCols > LIMITS.cols) past.push([`a table has ${m.maxCols} columns (limit ${LIMITS.cols})`, "split it or chart it"]);
  if (m.maxRows > LIMITS.rows) past.push([`a table has ${m.maxRows} rows (limit ${LIMITS.rows})`, "show the top rows, fold the rest"]);
  const over = past.map((p) => p.join(": ")).concat(m.problems);
  const blocks = [...new Set(m.problems.map((p) => p.split(":")[0]))];
  const sizes = past.map((p) => p[0]).join("; ");
  const fixes = blocks.map((b) => `${b === "svg" || b === "ask" ? "an" : "a"} ${b} block needs a fix`).join("; ");
  const brief = [sizes && `over the page budget: ${sizes}`, fixes].filter(Boolean).join(". Also, ");
  const facts = `${m.words} words, ${m.figures} picture${m.figures === 1 ? "" : "s"}, ${m.lead} words before the first one` +
    (m.foldWords ? `, ${m.foldWords} more words folded` : "");
  return { ok: over.length === 0, line: `page: ${facts}${over.length ? "" : " (within budget)"}`, over, brief };
}

// How long --over may spend measuring. An open prints that line after the page is already
// showing, and a caller may wait only seconds for the open to return (design-rails' decide.mjs
// waits five, then opens the page a second time). Measuring a real page takes well under a
// second, but the time is not bounded by the file's size: 2.8 MB of unclosed <table> tags took
// 39 seconds. So --over measures in a second process and stops it at this many
// milliseconds; a page that takes longer gets no line, and that is not an error.
const OVER_MS = 1500;

function main(argv) {
  const args = [];
  let prefix = "file://";
  let measure = "";
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--url-prefix") prefix = argv[++i] || "";
    else if (argv[i] === "--measure" || argv[i] === "--over" || argv[i] === "--over-untimed") measure = argv[i];
    else args.push(argv[i]);
  }
  if (measure) {
    if (args.length !== 1 || !/\.(html?|md|markdown)$/i.test(args[0])) {
      process.stderr.write(`usage: deliverable-render.js ${measure} <page.md|page.html>\n`);
      return 2;
    }
    // --over is what an open prints: what is wrong with the page on one line, nothing when
    // nothing is. --over-untimed is the same measuring without the time limit; --over runs it.
    if (measure === "--over") {
      const run = spawnSync(process.execPath, [__filename, "--over-untimed", args[0]],
        { timeout: OVER_MS, killSignal: "SIGKILL", encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] });
      if (run.status === 0) process.stdout.write(run.stdout);
      return run.status === null ? 0 : run.status;
    }
    const v = verdict(measureFile(path.resolve(args[0])));
    if (measure === "--over-untimed") process.stdout.write(v.ok ? "" : `${v.brief}\n`);
    else process.stdout.write(`${v.line}\n${v.over.map((o) => `  over: ${o}\n`).join("")}`);
    return 0;
  }
  if (args.length !== 2) {
    process.stderr.write("usage: deliverable-render.js <source.md> <out.html> [--url-prefix <prefix>]\n       deliverable-render.js --measure <page.md|page.html>\n       deliverable-render.js --over <page.md|page.html>\n");
    return 2;
  }
  const source = path.resolve(args[0]);
  const out = path.resolve(args[1]);
  const page = render(source, prefix);
  const tmp = `${out}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, page);
  fs.renameSync(tmp, out);
  return 0;
}

if (require.main === module) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (err) {
    process.stderr.write(`deliverable-render: ${err.message}\n`);
    process.exitCode = 1;
  }
}

module.exports = { render, renderPage, measureFile, measureHtml, verdict, safeSvg, splitFrontMatter, localUrl, LIMITS, STAT_WHO_CHARS, BLOCK_NAMES: [...BLOCKS, "fold"] };
