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
// Page blocks: a fenced block whose first word names a part (BLOCKS below, and fold) is drawn as
// that part of the page instead of shown as code. The cheat sheet an agent reads is
// lib/deliverable-blocks.txt (`open-deliverable --kit`); the reasoning and the test behind the
// measured line are in harness/deliverable-locations.md.
"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const markdownit = require("./vendor/markdown-it/markdown-it.umd.min.js");

const CALLOUTS = { NOTE: "Note", TIP: "Tip", IMPORTANT: "Important", WARNING: "Warning", CAUTION: "Caution" };
const WORDS_PER_MINUTE = 230;
const TONES = new Set(["good", "bad", "warn", "plain"]);
// Blocks that turn a page into a designed one (cards, display type). A fold alone does not.
const BLOCKS = new Set(["stats", "bars", "trend", "range", "meter", "timeline", "flow", "fanin", "compare", "verdict", "table", "ask", "svg", "graph", "media"]);
// Blocks whose rows are read as text, so their words count as words showing.
const TEXT_BLOCKS = new Set(["stats", "bars", "range", "meter", "timeline", "flow", "fanin", "verdict", "table", "ask"]);
// A block fence inside a fold or a panel, whose body is only parsed when it is drawn.
const NESTED_BLOCK = new RegExp(`^[ \\t]*(?:\`\`\`|~~~)[ \\t]*(?:${[...BLOCKS].join("|")})\\b`, "m");
// Pictures drawn from plain boxes, with no <figure>, <svg> or role="img" of their own. When a
// rendered page is measured as HTML, each is one picture by its data-block mark; every other
// picture block is counted by the element it is drawn with.
const BOX_PICTURES = ["stats", "flow", "compare", "verdict"];
const BOX_PICTURE = new RegExp(`<div\\b[^>]*\\bdata-block="(?:${BOX_PICTURES.join("|")})"`, "gi");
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
// A chart tells at most this many series apart: the stylesheet's four series colours were
// checked as a set, every pair of them, for colour-blind and full-colour readers in light and
// dark. A fifth would be a colour nobody checked.
const SERIES_MAX = 4;
const DOTS_MAX = 20; // a meter counts up to this many dots; past it the count is a filled track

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
function localUrl(raw, sourceDir, prefix, literalPath = false) {
  if (literalPath) return prefix + encodePath(path.resolve(sourceDir, raw));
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

// The numbers in a cell, as written: "12,900", "-4.5", ".5", "32.6k of 300k". A comma belongs to
// a number only as a thousands mark, so "12,900" is one number and "1, 2, 3" or "12,15,20" are
// three. A k, M or B written straight after the digits scales the number, so "950" and "1.2k"
// compare; a unit does not ("5 kg", "3MB"). A dash between two numbers is a dash, not a sign:
// "86-215" is 86 and 215.
const SCALE = { k: 1e3, K: 1e3, M: 1e6, B: 1e9 };
function numbersIn(s) {
  s = String(s);
  const out = [];
  const re = /(?<![\d.])-?(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?/g;
  let m;
  while ((m = re.exec(s))) {
    const tail = /^([kKMB])(?![A-Za-z])/.exec(s.slice(re.lastIndex));
    const previous = out[out.length - 1];
    const separator = m[0].startsWith("-") && previous && previous.end === m.index;
    const value = separator ? m[0].slice(1) : m[0];
    out.push({ n: Number(value.replace(/,/g, "")) * (tail ? SCALE[tail[1]] : 1), at: m.index + (separator ? 1 : 0), end: re.lastIndex + (tail ? 1 : 0) });
  }
  return out;
}

function firstNumber(s) {
  const all = numbersIn(s);
  return all.length && Number.isFinite(all[0].n) ? all[0].n : NaN;
}

// A table block's lines: `cell | cell`, or a Markdown table's `| cell | cell |` with its
// `|---|---|` line, which is dropped. A tone word at the start of a line tints the row; inside
// the outer pipes of a Markdown-style line there is no row tone and every cell is a cell.
function tableRows(body) {
  const lines = body.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  return lines.filter((l, i) => !(i === 1 && l.includes("-") && /^[\s|:-]+$/.test(l))).map((l) => {
    if (!l.startsWith("|")) return blockRow(l);
    return { tone: "", cells: l.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim()) };
  });
}
const CELL_TONE = /^(good|bad|warn|plain):\s+(\S.*)$/;
const cellTone = (c) => {
  const m = CELL_TONE.exec(c);
  return m ? { tone: m[1], text: m[2] } : { tone: "", text: c };
};

// A cell that is one number and at most a unit: "11.4", "$1,420", "97%", "3.2 GB". Not "week 4".
function bareNumber(c) {
  const ns = numbersIn(c);
  if (ns.length !== 1) return false;
  const before = c.slice(0, ns[0].at).trim();
  return !/\p{L}/u.test(before) && [...before].length <= 2 && [...c.slice(ns[0].end).trim()].length <= 6;
}

// The unit written with a cell's first number: "$" before it; after it "%", letters joined to
// the digits ("3.2GB"), or a short word that is all the cell goes on to say ("12 h").
function unitOf(cell) {
  const n = numbersIn(cell)[0];
  if (!n) return null;
  const after = cell.slice(n.end);
  const whole = /^\s*[\p{L}µ°%/]{1,6}\s*$/u.test(after);
  const joined = /^(?:%|[\p{L}µ°]{1,4}(?![\p{L}\d]))/u.exec(after);
  return [(/[$€£]$/.exec(cell.slice(0, n.at)) || [""])[0], whole ? after.trimEnd() : joined ? joined[0] : ""];
}

// "12 h" and "5 h" add up to "17 h", and an axis under "2.1%" and "4.6%" counts in "%": the
// unit every cell agrees on, or none.
function sharedUnit(cells) {
  const units = cells.map(unitOf).filter(Boolean);
  if (!units.length) return ["", ""];
  return [0, 1].map((k) => (units.every((u) => u[k] === units[0][k]) ? units[0][k] : ""));
}

function decimals(cell) {
  const m = /\.(\d+)/.exec((String(cell).match(/-?[\d,]*\.?\d+/) || [""])[0]);
  return m ? m[1].length : 0;
}

function plainNumber(n, digits) {
  return n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function clip(s, n = 40) {
  const chars = [...s];
  return chars.length > n ? `${chars.slice(0, n - 1).join("")}…` : s;
}

// Round steps for an axis from lo to hi: the ends are steps, so every mark sits between two.
function axisSteps(lo, hi) {
  if (lo === hi) {
    const pad = Math.abs(lo) / 10 || 1;
    lo -= pad;
    hi += pad;
  }
  const raw = (hi - lo) / 4;
  const pow = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * pow).find((s) => s >= raw);
  const from = Math.floor(lo / step + 1e-9) * step;
  const steps = [];
  const count = Math.min(8, Math.ceil((hi - from) / step - 1e-9));
  for (let i = 0; i <= count; i++) steps.push(from + i * step);
  const digits = Math.max(0, -Math.floor(Math.log10(step) + 1e-9) + (String(step / pow).includes(".") ? 1 : 0));
  return { steps, from: steps[0], to: steps[steps.length - 1], digits };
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
  return tokens.some((t) => {
    if (t.type !== "fence") return false;
    const lang = fenceLang(t);
    return BLOCKS.has(lang) || (lang === "fold" && NESTED_BLOCK.test(t.content));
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
      if (lang === "table") {
        // A table block is a table: its columns and rows are held to the table limits, and its
        // tone words and `|---|` line are marks, not words.
        const rs = tableRows(t.content);
        m.maxCols = Math.max(m.maxCols, ...rs.map((r) => r.cells.length));
        m.maxRows = Math.max(m.maxRows, rs.length - 1);
        m.words += countWords(rs.map((r) => r.cells.map((c) => cellTone(c).text).join(" ")).join(" "));
      } else if (TEXT_BLOCKS.has(lang)) m.words += countWords(t.content.replace(/<svg[\s\S]*?<\/svg\s*>/gi, " ").replace(/^\s*(?:`{3,}|~{3,}).*$/gm, " ").replace(/^(good|bad|warn|plain):/gm, ""));
      if (lang === "svg") m.words += countWords(svgParts(t.content).rows.replace(/^(good|bad|warn|plain):/gm, ""));
      if (lang === "range") m.words += countWords(t.info.replace(/^\s*range\b/, "")); // the name of its line is read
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

// Topological order gives every arrow a forward direction. Longer edges get their own
// outside lane, so an intervening box can never hide an edge or its arrowhead.
function graphDrawing(body, fallback) {
  const lines = body.trim().split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const direction = /^flowchart (TD|LR)$/.exec(lines[0]);
  if (direction) lines.shift();
  const vertical = direction?.[1] === 'TD';
  const labels = new Map(), edges = [];
  const endpoint = '([A-Za-z_][A-Za-z_0-9]*)(?:\\[([^\\[\\]]+)\\])?';
  const arrow = new RegExp(`^${endpoint}\\s*--?>\\s*${endpoint}$`);
  for (const line of lines) {
    const match = arrow.exec(line);
    if (!match) return fallback('expected A -> B, optionally with bracketed labels');
    const [, a, an, b, bn] = match;
    for (const [id, name] of [[a, an], [b, bn]]) {
      if (name && !name.trim()) return fallback(`empty label for ${id}`);
      if ([...(name || labels.get(id) || id)].length > 72) return fallback('node labels are limited to 72 characters');
      if (name && labels.get(id) && labels.get(id) !== name) return fallback(`conflicting labels for ${id}`);
      labels.set(id, name || labels.get(id));
    }
    if (edges.some(([from,to]) => from === a && to === b)) return fallback(`duplicate edge ${a} -> ${b}`);
    edges.push([a, b]);
    if (labels.size > 12 || edges.length > 18) return fallback('limit is 12 nodes and 18 edges');
  }
  if (!edges.length) return fallback('expected at least one edge');
  const order = [];
  while (order.length < labels.size) {
    const next = [...labels.keys()].find(id => !order.includes(id) && edges.every(([a,b]) => b !== id || order.includes(a)));
    if (!next) return fallback('cycle: only acyclic graphs are drawn');
    order.push(next);
  }
  const rows = order.map(id => {
    const lines = [""];
    for (const word of (labels.get(id) || id).trim().split(/\s+/)) {
      const chars = [...word];
      while (chars.length) {
        const piece = chars.splice(0, 18).join("");
        const last = lines.length - 1;
        if ([...lines[last]].length + 1 + [...piece].length <= 18) lines[last] += (lines[last] ? " " : "") + piece;
        else if (!lines[last]) lines[last] = piece;
        else lines.push(piece);
      }
    }
    return lines;
  });
  const w = 186, h = Math.max(...rows.map(r => r.length)) * 18 + 20, gap = 38;
  const lanes = edges.filter(([a,b]) => order.indexOf(b) !== order.indexOf(a) + 1).sort(([a,b],[c,d]) => (order.indexOf(b)-order.indexOf(a)) - (order.indexOf(d)-order.indexOf(c)));
  const margin = 12 + 14 * lanes.length;
  const xy = i => vertical ? [margin, 8+i*(h+gap)] : [8+i*(w+gap), margin];
  const [lastX,lastY] = xy(order.length-1);
  const width = lastX+w+8, height = lastY+h+8;
  const label = id => esc(labels.get(id) || id);
  const parts = edges.map((edge, k) => {
    const [a,b] = edge, [x,y] = xy(order.indexOf(a)), [u,v] = xy(order.indexOf(b));
    const lane = lanes.indexOf(edge);
    let tipX, tipY, route, dx, dy;
    if (lane < 0) {
      tipX = vertical ? u+w/2 : u; tipY = vertical ? v : v+h/2;
      route = `M${vertical ? x+w/2 : x+w},${vertical ? y+h : y+h/2}`;
      dx = vertical ? 0 : 1; dy = vertical ? 1 : 0;
    } else {
      const t = (k+1)/(edges.length+1), track = margin-10-14*lane;
      tipX = vertical ? u : u+w*(0.1+0.35*t); tipY = vertical ? v+h*(0.1+0.35*t) : v;
      route = vertical ? `M${x},${y+h*(0.55+0.35*t)} H${track} V${tipY}` : `M${x+w*(0.55+0.35*t)},${y} V${track} H${tipX}`;
      dx = vertical ? 1 : 0; dy = vertical ? 0 : 1;
    }
    return `<g><title>${label(a)} → ${label(b)}</title><path d="${route} L${tipX},${tipY}"/><polygon points="${tipX},${tipY} ${tipX-7*dx+4*dy},${tipY-7*dy+4*dx} ${tipX-7*dx-4*dy},${tipY-7*dy-4*dx}"/></g>`;
  });
  order.forEach((id,i) => {
    const [x,y] = xy(i);
    parts.push(`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="8"/>`);
    rows[i].forEach((line,j) => parts.push(`<text x="${x+w/2}" y="${y+h/2+(j-(rows[i].length-1)/2)*18+5}">${esc(line.trim())}</text>`));
  });
  return `<div class="k-graph" data-block="graph" tabindex="0" role="region" aria-label="Diagram; scroll horizontally when needed"><svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${edges.map(([a,b]) => `${label(a)} → ${label(b)}`).join('; ')}">${parts.join('')}</svg></div>\n`;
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
  const problem = (s) => page.problems.push(s);
  // A cell the part has no place for is reported, never dropped without a word.
  const undrawn = (part, rows, at) => {
    const r = rows.find((x) => (x.cells[at] || "") !== "");
    if (r) problem(`${part}: a ${at === 2 ? "third" : "fourth"} cell ("${clip(shown(r.cells[at]))}") is not drawn: put it in the label or in a sentence under the block`);
  };
  // A one-series chart given a second column: numbers there are a second series, which the
  // option word draws; anything else is a note the chart has no place for.
  const secondColumn = (part, rows, options) => {
    if (rows.filter((r) => bareNumber(r.cells[2] || "")).length * 2 > rows.length) {
      problem(`${part}: a second column of numbers is not drawn: write ${options}, with a first line that names the columns`);
    } else undrawn(part, rows, 2);
  };
  // A chart of more than one series: the first line names each column of numbers. The option
  // word in the fence is what says so; a first line is never guessed to be one, because column
  // names can be numbers ("2024 | 2025").
  const seriesTable = (part, option, body) => {
    const rs = blockRows(body);
    const head = rs.shift();
    if (!head || head.cells.length < 2 || !rs.length) {
      problem(`${part}: '${part} ${option}' needs a first line that names each column ('what | before | after') and a line for each row`);
      return null;
    }
    let names = head.cells.slice(1);
    if (names.length > SERIES_MAX) {
      problem(`${part}: ${names.length} series (limit ${SERIES_MAX}): keep ${SERIES_MAX - 1} and add the rest up as "Other", or use a table`);
      names = names.slice(0, SERIES_MAX);
    }
    const extra = rs.find((r) => r.cells.length > head.cells.length);
    if (extra) problem(`${part}: "${clip(extra.cells[0])}" has more cells than the header: name every column`);
    const unread = rs.find((r) => r.cells.slice(1, names.length + 1).some((c) => c && !Number.isFinite(firstNumber(c))));
    if (unread) problem(`${part}: "${clip(unread.cells[0])}" has a non-numeric value: use a number or leave a gap empty`);
    const units = new Set(rs.flatMap((r) => r.cells.slice(1, names.length + 1)).filter((c) => Number.isFinite(firstNumber(c))).map((c) => JSON.stringify(unitOf(c))));
    if (units.size > 1) {
      problem(`${part}: values use different units: convert every value to one unit before plotting`);
      return null;
    }
    return { rowName: head.cells[0], names, rows: rs.map((r) => ({ tone: r.tone, label: r.cells[0] || "", cells: names.map((_, k) => r.cells[k + 1] || "") })) };
  };
  // The key of a chart of two or more series: a swatch and a name for each, in the order drawn.
  const legend = (names, values) => `<div class="k-legend">${names.map((n, k) =>
    `<span class="k-s${k + 1}">${inline(n)}${values && values[k] ? ` <b>${inline(values[k])}</b>` : ""}</span>`).join("")}</div>`;
  const seriesData = (names, rows, rowName) => `<details class="k-chart-data"><summary>Chart data</summary><div class="table-wrap"><table><thead><tr><th>${inline(rowName || "Row")}</th>${names.map((n) => `<th>${inline(n)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr><th scope="row">${inline(r.label)}</th>${r.cells.map((c) => `<td>${inline(c || "—")}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
  const barPct = (n, max) => (n > 0 ? Math.max(1, Math.min(100, Math.round((100 * n) / max))) : 0);
  // What a mark says when pointed at: "Team plan, last month: 4.6%".
  const hover = (...parts) => {
    const said = parts.map(shown).filter(Boolean);
    return esc(said.length > 1 ? `${said.slice(0, -1).join(", ")}: ${said[said.length - 1]}` : said.join(""));
  };

  const groupedBars = ({ names, rows, rowName }) => {
    picture();
    const vals = rows.flatMap((r) => r.cells.map(firstNumber)).filter(Number.isFinite);
    const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
    const span = hi - lo || 1;
    const zero = -lo / span * 100;
    return `<figure class="k-bars k-grouped" data-block="bars">${legend(names)}<div class="k-plot">${rows.map((r) =>
      `<div class="k-group${tone(r)}"><span class="k-bar-label">${inline(r.label)}</span><span class="k-group-bars">${r.cells.map((c, k) => {
        const n = firstNumber(c);
        const width = Number.isFinite(n) ? Math.abs(n) / span * 100 : 0;
        const left = Number.isFinite(n) && n < 0 ? (n - lo) / span * 100 : zero;
        return `<span class="k-gbar k-s${k + 1}" title="${hover(r.label, names[k], c || "no value")}">` +
          `<span class="k-bar-track">${lo < 0 ? `<i class="k-g-zero" style="left:${zero}%"></i>` : ""}<span class="k-bar-fill${n < 0 ? " k-negative" : ""}" style="margin-left:${left}%;width:${width}%"></span></span>` +
          `<span class="k-bar-value">${inline(c)}</span></span>`;
      }).join("")}</span></div>`).join("")}</div>${seriesData(names, rows, rowName)}</figure>\n`;
  };

  // Each row is one bar cut into its series, scaled to the longest row. A number is written
  // inside its piece when the piece is wide enough (the stylesheet decides, by the number's
  // length); every piece says what it is on hover, and the row's total is written at its end.
  const stackedBars = ({ names, rows, rowName }) => {
    const nums = rows.map((r) => r.cells.map((c) => firstNumber(c)));
    if (nums.some((ns) => ns.some((n) => n < 0 || !Number.isFinite(n)))) {
      problem("bars: stacked bars need a non-negative number in every cell: use 0 for none, or 'bars grouped' for negatives");
      return "";
    }
    picture();
    const totals = nums.map((ns) => ns.reduce((sum, n) => sum + n, 0));
    const max = Math.max(0, ...totals) || 1;
    const [pre, suf] = sharedUnit(rows.flatMap((r) => r.cells));
    const digits = Math.max(0, ...rows.flatMap((r) => r.cells.map(decimals)));
    return `<figure class="k-bars k-stacked" data-block="bars">${legend(names, rows.length === 1 ? rows[0].cells : null)}<div class="k-plot">${rows.map((r, i) =>
      `<div class="k-stack${tone(r)}"><span class="k-bar-label">${inline(r.label)}</span>` +
      `<span class="k-bar-track"><span class="k-stack-fill" style="width:${barPct(totals[i], max)}%">${r.cells.map((c, k) => {
        if (!(nums[i][k] > 0)) return "";
        const n = [...shown(c)].length;
        return `<span class="k-seg k-s${k + 1}${n <= 6 ? ` k-fit${n <= 2 ? 2 : n <= 4 ? 4 : 6}` : ""}" style="flex-grow:${nums[i][k] / totals[i] * 100}" title="${hover(r.label, names[k], c)}"><span>${inline(c)}</span></span>`;
      }).join("")}</span></span>` +
      `<span class="k-bar-value">${esc(`${pre}${plainNumber(totals[i], digits)}${suf}`)}</span></div>`).join("")}</div>${seriesData(names, rows, rowName)}</figure>\n`;
  };

  // Up to four lines on one scale. Each line is named at its end, where the eye arrives, and
  // again in the key above, which stays readable when a narrow screen shrinks the drawing.
  const trendLines = ({ names, rows, rowName }) => {
    const vals = names.map((_, k) => rows.map((r) => firstNumber(r.cells[k])));
    const flat = vals.flat().filter((n) => !Number.isNaN(n));
    if (rows.length < 2 || !flat.length) {
      problem("trend: 'trend lines' needs at least two lines of numbers under the line that names the columns");
      return "";
    }
    picture();
    const lo = Math.min(...flat, 0);
    const hi = Math.max(...flat);
    const ends = names.map((name, k) => {
      let i = rows.length - 1;
      while (i >= 0 && Number.isNaN(vals[k][i])) i--;
      return i < 0 ? null : { k, i, name: clip(shown(name), 20), value: shown(rows[i].cells[k]) };
    }).filter(Boolean);
    const W = 640, H = 240, L = 14, T = 20, B = 40, GAP = 19;
    const R = Math.min(250, Math.max(60, 26 + 8.6 * Math.max(...ends.map((e) => [...`${e.name} ${e.value}`].length))));
    const x = (i) => L + (i * (W - L - R)) / (rows.length - 1);
    const y = (v) => T + (1 - (v - lo) / ((hi - lo) || 1)) * (H - T - B);
    // A label sits at its line's height, moved down only as far as clears the label above it;
    // if that pushed the last one under the plot, they all move up to fit.
    ends.sort((a, b) => y(vals[a.k][a.i]) - y(vals[b.k][b.i]));
    ends.forEach((e, n) => {
      e.at = Math.max(y(vals[e.k][e.i]), n ? ends[n - 1].at + GAP : T);
    });
    for (let n = ends.length - 1, floor = H - B; n >= 0; n--) {
      ends[n].at = Math.min(ends[n].at, floor);
      floor = ends[n].at - GAP;
    }
    const lastOf = new Map(ends.map((e) => [e.k, e.i]));
    const lines = names.map((name, k) => {
      const runs = [[]];
      vals[k].forEach((v, i) => (Number.isNaN(v) ? runs.push([]) : runs[runs.length - 1].push(i)));
      const at = (i) => `${x(i).toFixed(1)}" cy="${y(vals[k][i]).toFixed(1)}`;
      return `<g class="k-s${k + 1}">${runs.filter((run) => run.length > 1).map((run) =>
        `<polyline points="${run.map((i) => `${x(i).toFixed(1)},${y(vals[k][i]).toFixed(1)}`).join(" ")}" class="k-l-line"/>`).join("")}${
        vals[k].map((v, i) => (Number.isNaN(v) ? "" : `<g><title>${hover(name, rows[i].label, rows[i].cells[k])}</title>` +
          `<circle cx="${at(i)}" r="11" class="k-l-hit"/><circle cx="${at(i)}" r="${i === lastOf.get(k) ? 5.5 : 3.5}" class="k-l-dot"/></g>`)).join("")}</g>`;
    }).join("");
    const labels = ends.map((e) => {
      const ex = x(e.i);
      const ey = y(vals[e.k][e.i]);
      const lead = Math.abs(e.at - ey) > 6 ? `<line x1="${(ex + 7).toFixed(1)}" y1="${ey.toFixed(1)}" x2="${(ex + 11).toFixed(1)}" y2="${e.at.toFixed(1)}" class="k-l-lead"/>` : "";
      return `${lead}<text x="${(ex + 13).toFixed(1)}" y="${(e.at + 5).toFixed(1)}" class="k-l-lab"><tspan class="k-l-name">${esc(e.name)} </tspan><tspan class="k-l-val">${esc(e.value)}</tspan></text>`;
    }).join("");
    const first = (k) => shown(rows[vals[k].findIndex((v) => !Number.isNaN(v))].cells[k]);
    const said = ends.slice().sort((a, b) => a.k - b.k).map((e) => `${shown(names[e.k])} from ${first(e.k)} to ${e.value}`).join("; ");
    const last = rows.length - 1;
    return `<figure class="k-trend k-lines" data-block="trend">${legend(names)}<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Trend lines: ${said}`)}">` +
      `<line x1="${L}" y1="${y(lo).toFixed(1)}" x2="${(W - R).toFixed(1)}" y2="${y(lo).toFixed(1)}" class="k-t-base"/>${lines}${labels}` +
      `<text x="${x(0).toFixed(1)}" y="${H - 12}" text-anchor="start" class="k-t-x">${esc(shown(rows[0].label))}</text>` +
      `<text x="${x(last).toFixed(1)}" y="${H - 12}" text-anchor="end" class="k-t-x">${esc(shown(rows[last].label))}</text></svg>${seriesData(names, rows, rowName)}</figure>\n`;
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
    if (!top) {
      if (!folded) {
        const child = { words: 0, lead: 0, foldWords: 0, maxCols: 0, maxRows: 0 };
        measureTokens(t, child);
        page.maxCols = Math.max(page.maxCols, child.maxCols);
        page.maxRows = Math.max(page.maxRows, child.maxRows);
      }
      return;
    }
    measureTokens(t, page);
    if (page.blocks) state.tokens = wrapCards(t, state.Token);
  });

  const fallback = (part, reason, source) => {
    problem(`${part}: ${reason}`);
    return `<pre data-lang="${part}"><code>${esc(source)}</code></pre>\n`;
  };
  const draw = {
    graph(body) {
      const html = graphDrawing(body, reason => fallback('graph', reason, body));
      if (html.startsWith('<div')) picture();
      return html;
    },
    media(body) {
      page.hasMedia = true;
      const lines = body.split(/\r?\n/).filter(line => line.trim());
      if (!lines.length) return fallback('media', 'expected local/path | caption', body);
      return `<div class="k-media" data-block="media">${lines.map(line => {
        const cells = line.split('|').map(s => s.trim());
        const [file, caption] = cells;
        if (!file || !caption || cells.length !== 2) return fallback('media', 'expected local/path | caption', line);
        if (/^(?:[a-z][a-z0-9+.-]*:|\/\/)|[\\\\\x00-\x1f]/i.test(file)) return fallback('media', 'expected a local filesystem path', line);
        const image = /\.(png|jpe?g|webp|gif|svg)$/i.test(file);
        if (!image && !/\.(mp4|webm|mov|mp3|wav|ogg|m4a)$/i.test(file)) return fallback('media', 'unsupported file type', line);
        try {
          if (!fs.statSync(path.resolve(sourceDir, file)).isFile()) return fallback('media', `not a file: ${file}`, line);
        } catch (err) {
          return fallback('media', `${file}: ${err.code}`, line);
        }
        const url = esc(localUrl(file, sourceDir, prefix, true));
        const tokens = md.parseInline(caption, {})[0];
        // Captions can style text, but cannot add another resource or nest a link in a file link.
        const children = tokens.children.filter(c => !['link_open','link_close'].includes(c.type));
        for (const c of children) if (c.type === 'image') c.type = 'text';
        const text = inlineText({children});
        if (!text.trim()) return fallback('media', 'expected a nonempty caption', line);
        const rendered = md.renderer.renderInline(children, md.options, {});
        if (!nested && !folded) page.words += countWords(text);
        if (!image) return `<div><a href="${url}">${rendered}</a></div>`;
        picture();
        return `<figure><img src="${url}" alt="${esc(text)}" loading="lazy"><figcaption>${rendered}</figcaption></figure>`;
      }).join('')}</div>\n`;
    },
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
    bars(body, info) {
      const kind = (/^bars\s+(grouped|stacked)\b/.exec(info) || [])[1];
      if (kind) {
        const series = seriesTable("bars", kind, body);
        if (!series) return "";
        return kind === "grouped" ? groupedBars(series) : stackedBars(series);
      }
      picture();
      const rs = blockRows(body);
      secondColumn("bars", rs, "'bars grouped' or 'bars stacked'");
      const max = Math.max(...rs.map((r) => firstNumber(r.cells[1] || "")).filter((n) => !Number.isNaN(n)), 0) || 1;
      return `<div class="k-bars" data-block="bars" role="img" aria-label="Bar chart">${rs.map((r) => {
        const n = firstNumber(r.cells[1] || "");
        const pct = Number.isNaN(n) ? 0 : Math.max(1, Math.min(100, Math.round((100 * n) / max)));
        return `<div class="k-bar${tone(r)}"><span class="k-bar-label">${inline(r.cells[0] || "")}</span>` +
          `<span class="k-bar-track"><span class="k-bar-fill" style="width:${pct}%"></span></span>` +
          `<span class="k-bar-value">${inline(r.cells[1] || "")}</span></div>`;
      }).join("")}</div>\n`;
    },
    trend(body, info) {
      if (/^trend\s+lines\b/.test(info)) {
        const series = seriesTable("trend", "lines", body);
        return series ? trendLines(series) : "";
      }
      secondColumn("trend", blockRows(body), "'trend lines'");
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
    // A value and how far it may be off, or a low and a high: one row each on a shared scale.
    // The numbers are read from the cell as notes write them: one is a dot, two are a low and a
    // high, three are a value inside its low and high ("2.1% (1.2 to 3.4)"), and "4 ± 1" is the
    // same thing. Words after `range` in the fence name a line drawn across every row at the
    // number in them ("range target 3%").
    range(body, info) {
      const refText = info.replace(/^range\b/, "").trim();
      const refNums = numbersIn(refText);
      const ref = refNums.length ? refNums[refNums.length - 1].n : null;
      if (refText && ref === null) problem(`range: "${clip(refText)}" names a line across the chart and needs its number: write 'range target 3%'`);
      const rs = blockRows(body);
      undrawn("range", rs, 2);
      const rows = rs.map((r) => {
        const cell = r.cells[1] || "";
        let ns = numbersIn(cell).map((x) => x.n);
        if (ns.length === 2 && /±|\+\/?-/.test(cell)) ns = [ns[0] - Math.abs(ns[1]), ns[0], ns[0] + Math.abs(ns[1])];
        const sorted = ns.slice().sort((a, b) => a - b);
        const ok = ns.length >= 1 && ns.length <= 3 && ns.every(Number.isFinite) && (ns.length !== 3 || ns[0] === sorted[1] || /±|\+\/?-/.test(cell));
        return { r, cell, ok, lo: sorted[0], hi: sorted[sorted.length - 1], dot: ns.length === 1 || sorted[0] === sorted[sorted.length - 1] ? sorted[0] : ns.length === 3 ? sorted[1] : null };
      });
      const unread = rows.find((x) => !x.ok);
      if (unread) problem(`range: "${clip(shown(unread.r.cells.join(" | ")))}" needs one number, a low and a high, or a value with its low and high: 'Team plan | 4.6% (2.9 to 6.8)'`);
      const drawn = rows.filter((x) => x.ok);
      if (!drawn.length) return "";
      picture();
      let lo = Math.min(...drawn.map((x) => x.lo), ref === null ? Infinity : ref);
      const hi = Math.max(...drawn.map((x) => x.hi), ref === null ? -Infinity : ref);
      if (lo > 0 && lo <= hi - lo) lo = 0; // nothing is far from zero: start the scale there
      const ax = axisSteps(lo, hi);
      const at = (v) => `${(((v - ax.from) / (ax.to - ax.from)) * 100).toFixed(2)}%`;
      const [pre, suf] = sharedUnit(drawn.map((x) => x.cell));
      const magnitude = Math.max(Math.abs(ax.from), Math.abs(ax.to));
      const wide = magnitude >= 10000 && ax.to - ax.from >= magnitude / 100;
      const tick = (v) => `${pre}${wide ? v.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 2 }) : plainNumber(v, ax.digits)}${suf}`;
      const grid = ax.steps.map((v) => `<i class="k-rg-grid" style="left:${at(v)}"></i>`).join("") +
        (ref === null ? "" : `<i class="k-rg-ref" style="left:${at(ref)}"></i>`);
      const refSide = ref !== null && (ref - ax.from) / (ax.to - ax.from) > 0.6 ? " k-rg-left" : "";
      return `<figure class="k-range" data-block="range"><div class="k-plot">` +
        (ref === null ? "" : `<div class="k-rg-top"><span></span><span class="k-rg-track"><b class="k-rg-reflab${refSide}" style="left:${at(ref)}">${inline(refText)}</b></span><span></span></div>`) +
        rows.map((x) => `<div class="k-rg${tone(x.r)}" title="${hover(x.r.cells[0] || "", x.cell)}"><span class="k-bar-label">${inline(x.r.cells[0] || "")}</span>` +
          `<span class="k-rg-track" aria-hidden="true">${grid}` +
          (x.ok && x.hi > x.lo ? `<span class="k-rg-span${x.dot === null ? " k-rg-alone" : ""}" style="left:${at(x.lo)};width:${(((x.hi - x.lo) / (ax.to - ax.from)) * 100).toFixed(2)}%"></span>` : "") +
          (x.ok && x.dot !== null ? `<span class="k-rg-dot" style="left:${at(x.dot)}"></span>` : "") +
          `</span><span class="k-bar-value">${inline(x.cell)}</span></div>`).join("") +
        `<div class="k-rg-axis" aria-hidden="true"><span></span><span class="k-rg-track">${ax.steps.map((v, i) =>
          `<span class="${i === 0 ? "k-ax-first" : i === ax.steps.length - 1 ? "k-ax-last" : ""}" style="left:${at(v)}">${esc(tick(v))}</span>`).join("")}</span><span></span></div>` +
        `</div></figure>\n`;
    },
    // How much of a whole: "14 of 20", "14/20" or "97%". Small whole numbers are counted out as
    // dots, anything else is a filled track. A place in an order ("184th of 196", "#3 of 40",
    // or any row under `meter rank`) is a mark on a track that runs from first to last.
    meter(body, info) {
      const rank = /^meter\s+rank\b/.test(info);
      const rs = blockRows(body);
      undrawn("meter", rs, 3);
      const rows = rs.map((r) => {
        const cell = r.cells[1] || "";
        const ns = numbersIn(cell);
        const pct = ns.length === 1 && /^\s*%/.test(cell.slice(ns[0].end));
        const value = ns.length ? ns[0].n : NaN;
        const total = ns.length >= 2 ? ns[1].n : pct ? 100 : NaN;
        const isRank = rank || /^(?:#\s*\d|\d[\d,]*(?:st|nd|rd|th)\b)/i.test(shown(cell));
        const ok = (ns.length === 2 || pct) && Number.isFinite(value) && Number.isFinite(total) && value >= 0 && total > 0 &&
          (!isRank || (Number.isInteger(value) && Number.isInteger(total) && value >= 1 && value <= total));
        const place = ok && isRank;
        if (ok && !place && value > total) problem(`meter: "${clip(cell)}" exceeds its whole: the track is capped at 100%`);
        return { r, cell, ok, place, value, total };
      });
      const unread = rows.find((x) => !x.ok);
      if (unread) problem(`meter: "${clip(shown(unread.r.cells.join(" | ")))}" needs a count and its whole, or a percentage: 'Buckets moved | 14 of 20' or 'Replies inside 8 h | 97%'`);
      if (!rows.some((x) => x.ok)) return "";
      picture();
      const counted = rows.filter((x) => x.ok && !x.place);
      const dots = counted.length > 0 && counted.every((x) => Number.isInteger(x.value) && Number.isInteger(x.total) && x.total <= DOTS_MAX);
      return `<figure class="k-meter" data-block="meter"><div class="k-plot">${rows.map((x) => {
        let mark = '<span class="k-mt-none"></span>';
        if (x.place) {
          const p = x.total > 1 ? Math.min(1, Math.max(0, (x.value - 1) / (x.total - 1))) : 0;
          mark = `<span class="k-mt-track k-mt-rank" aria-hidden="true"><em>1</em><em>${esc(plainNumber(x.total, 0))}</em><i style="--p:${p.toFixed(4)}"></i></span>`;
        } else if (x.ok && dots) {
          const on = Math.min(x.value, x.total);
          mark = `<span class="k-mt-dots" aria-hidden="true">${'<i class="k-on"></i>'.repeat(on)}${"<i></i>".repeat(x.total - on)}</span>`;
        } else if (x.ok) {
          mark = `<span class="k-bar-track k-mt-track" aria-hidden="true"><span class="k-bar-fill" style="width:${barPct(Math.min(x.value, x.total), x.total)}%"></span></span>`;
        }
        return `<div class="k-mt${tone(x.r)}" title="${hover(x.r.cells[0] || "", x.cell)}"><span class="k-bar-label">${inline(x.r.cells[0] || "")}` +
          `${x.r.cells[2] ? `<small>${inline(x.r.cells[2])}</small>` : ""}</span>${mark}<span class="k-bar-value">${inline(x.cell)}</span></div>`;
      }).join("")}</div></figure>\n`;
    },
    // What happened when: a line for each moment, oldest first. `plain:` on a line draws its
    // dot hollow, for something planned that has not happened.
    timeline(body) {
      const rs = blockRows(body);
      if (rs.length < 2) {
        problem("timeline: needs at least two 'when | what happened' lines");
        return "";
      }
      const incomplete = rs.find((r) => !r.cells[0] || !r.cells[1]);
      if (incomplete) problem(`timeline: "${clip(incomplete.cells.join(" | "))}" needs both when and what happened`);
      undrawn("timeline", rs, 3);
      if (rs.length > LIMITS.rows) problem(`timeline: ${rs.length} lines (limit ${LIMITS.rows}): keep the turning points, put the full log in a fold`);
      picture();
      const when = Math.max(3, Math.min(14, Math.max(...rs.map((r) => [...shown(r.cells[0] || "")].length))));
      return `<figure class="k-timeline" data-block="timeline"><ol style="--when:${when}">${rs.map((r) =>
        `<li class="k-tl${tone(r)}"><span class="k-tl-when">${inline(r.cells[0] || "")}</span><i aria-hidden="true"></i>` +
        `<div class="k-tl-what"><b>${r.tone === "plain" ? '<span class="k-planned">Planned: </span>' : ""}${inline(r.cells[1] || "")}</b>${r.cells[2] ? `<span>${inline(r.cells[2])}</span>` : ""}</div></li>`).join("")}</ol></figure>\n`;
    },
    // A table whose cells can carry a status: the first line is the header, a tone word at the
    // start of a line tints the row, and one at the start of a cell draws that cell as a chip.
    // It is a table, held to the table limits, and not a picture.
    table(body) {
      const rs = tableRows(body);
      if (rs.length < 2) {
        problem("table: needs a header line and at least one row");
        return "";
      }
      const cols = Math.max(...rs.map((r) => r.cells.length));
      const numeric = Array.from({ length: cols }, (_, k) => {
        const cells = rs.slice(1).map((r) => cellTone(r.cells[k] || "").text).filter(Boolean);
        return cells.length > 0 && cells.every(bareNumber);
      });
      const cell = (tag, c, k) => {
        const { tone: t, text } = cellTone(c || "");
        return `<${tag}${numeric[k] ? ' class="k-figs"' : ""}>${t ? `<span class="k-chip t-${t}">${inline(text)}</span>` : inline(text)}</${tag}>`;
      };
      const line = (r, tag) => `<tr${r.tone ? ` class="t-${r.tone}"` : ""}>${Array.from({ length: cols }, (_, k) => cell(tag, r.cells[k], k)).join("")}</tr>`;
      return `<div class="table-wrap k-table" data-block="table"><table>\n<thead>${line({ tone: "", cells: rs[0].cells }, "th")}</thead>\n` +
        `<tbody>${rs.slice(1).map((r) => line(r, "td")).join("\n")}</tbody>\n</table></div>\n`;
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
      const html = `<div class="k-compare k-n${Math.min(panels.length, 3)}" data-block="compare">${panels.map(({ head, rest }) =>
        `<div class="k-panel${tone(head)}"><div class="${headed ? "k-panel-head" : "k-panel-title"}">` +
        `${inline(head.cells.join(" | "))}</div>${inner(rest)}</div>`).join("")}</div>\n`;
      if (!nested && !folded) {
        const visible = measureHtml(html);
        page.words += visible.words;
        page.foldWords += visible.foldWords;
      }
      return html;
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
  // A media fence can be pictures, file links, or a mixture. Its actual output determines
  // where the first picture occurs; a link alone does not end the introduction.
  if (page.hasMedia) page.lead = measureHtml(html).lead;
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
  let depth = 0, start = 0, cursor = 0, showing = "";
  const folds = [];
  for (const tag of body.matchAll(/<\/?details\b[^>]*>/gi)) {
    if (!tag[0].startsWith("</")) {
      if (depth++ === 0) {
        showing += body.slice(cursor, tag.index) + " ";
        start = tag.index;
      }
    } else if (depth > 0 && --depth === 0) {
      cursor = tag.index + tag[0].length;
      folds.push(body.slice(start, cursor));
    }
  }
  if (depth) folds.push(body.slice(start));
  else showing += body.slice(cursor);
  const outsideFigures = showing.replace(/<figure\b[\s\S]*?<\/figure>/gi, " ");
  m.figures = (showing.match(/<figure\b/gi) || []).length + (outsideFigures.match(HTML_PICTURE) || []).length +
    (showing.match(BOX_PICTURE) || []).length;
  for (const t of showing.match(/<table\b[\s\S]*?<\/table>/gi) || []) {
    const trs = t.match(/<tr\b[\s\S]*?<\/tr>/gi) || [];
    m.maxRows = Math.max(m.maxRows, trs.length - 1);
    for (const tr of trs) m.maxCols = Math.max(m.maxCols, (tr.match(/<t[dh]\b/gi) || []).length);
  }
  m.foldWords = countWords(folds.map(strip).join(" "));
  m.words = countWords(strip(showing.replace(/<h1\b[\s\S]*?<\/h1>/gi, " "))); // the title is not counted, as on a Markdown page
  const firstBreak = showing.search(/<(?:h2|svg|img|canvas|table|section|figure)\b|<[a-z][a-z0-9]*\b[^>]*\brole\s*=\s*["']?img\b/i);
  const h1End = showing.search(/<\/h1>/i);
  m.lead = countWords(strip(showing.slice(h1End === -1 ? 0 : h1End, firstBreak === -1 ? showing.length : Math.max(firstBreak, h1End))));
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
