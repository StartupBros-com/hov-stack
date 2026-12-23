// The shell commands an omp `eval` cell runs through its `sh()` helper, for the guard shim
// (omp/extension/modules/10-guards.ts). Plain JavaScript in a .ts file: node and bun load it.
//
// omp's eval preludes give cells an `sh` helper that runs a shell command through the kernel's
// `__shell__` bridge (JS: eval/js/shared/prelude.txt, Python: eval/py/prelude.py at v19.4.11).
// That bridge fires no tool_call event, so no hook would see the command. This reads the cell's
// source, finds every `sh` use, and returns the command text so the shim can run the Bash hooks
// on it. Anything it cannot read as a fixed command fails closed with a reason:
//   - a call whose first argument is not one plain string literal (a variable, a concatenation,
//     a call, a Python f-string or a JS template literal with ${...}, adjacent literals);
//   - `sh` used any other way (passed, aliased, reassigned, read as `x.sh`);
//   - any mention of the bridge names `__shell__`, `__omp_call_tool__` or `_bridge_call`;
//   - a string literal that holds an sh call, as code handed to exec, eval or Function would.
// The one form with substitutions that passes is JS's tagged template sh`git log ${ref}`: the
// prelude single-quotes each value, so the command is checked with a placeholder word there.
//
// What this cannot see: a cell that starts a process another way (Python subprocess or os,
// JS child_process or Bun.spawn). The shim also runs the Bash hooks on the whole cell, as a
// `python3 -c` or `node -e` command, where dcg's inline-script scan reads it.

export const PLACEHOLDER = "HOV_VALUE";
const BRIDGE_NAMES = ["__shell__", "__omp_call_tool__", "_bridge_call"];

const isIdentStart = c => /[A-Za-z_$]/.test(c);
const isIdent = c => /[A-Za-z0-9_$]/.test(c);

/** Skip whitespace and comments from i; returns the next index. */
function skipSpace(src, i, lang) {
  for (;;) {
    while (i < src.length && /\s/.test(src[i])) i += 1;
    if (lang === "py" && src[i] === "#") {
      while (i < src.length && src[i] !== "\n") i += 1;
      continue;
    }
    if (lang === "js" && src.startsWith("//", i)) {
      while (i < src.length && src[i] !== "\n") i += 1;
      continue;
    }
    if (lang === "js" && src.startsWith("/*", i)) {
      const end = src.indexOf("*/", i + 2);
      i = end < 0 ? src.length : end + 2;
      continue;
    }
    return i;
  }
}

/** Decode the common backslash escapes of a string literal body. */
function unescape(body) {
  return body.replace(/\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[\s\S])/g, (_, e) => {
    if (e[0] === "u" && e[1] === "{") return String.fromCodePoint(parseInt(e.slice(2, -1), 16));
    if (e[0] === "u" && e.length === 5) return String.fromCharCode(parseInt(e.slice(1), 16));
    if (e[0] === "x" && e.length === 3) return String.fromCharCode(parseInt(e.slice(1), 16));
    return { n: "\n", t: "\t", r: "\r", 0: "\0", "\n": "" }[e] ?? e;
  });
}

/**
 * Read a JS string or template literal at i. Returns { end, value, raw, interpolated, kind } or
 * null. `value` is the text with each ${...} replaced by `sub`; `raw` is the same before escapes
 * are decoded, which is what a tagged template's strings.raw holds.
 */
function readJsString(src, i, sub) {
  const q = src[i];
  if (q !== '"' && q !== "'" && q !== "`") return null;
  let j = i + 1;
  let out = "";
  let interpolated = false;
  while (j < src.length) {
    const c = src[j];
    if (c === "\\") {
      out += src.slice(j, j + 2);
      j += 2;
      continue;
    }
    if (c === q) return { end: j + 1, value: unescape(out), raw: out, interpolated, kind: q === "`" ? "template" : "string" };
    if (q === "`" && c === "$" && src[j + 1] === "{") {
      interpolated = true;
      j = skipJsExpression(src, j + 2);
      out += sub;
      continue;
    }
    if (q !== "`" && c === "\n") return { end: j, value: unescape(out), raw: out, interpolated, kind: "broken" };
    out += c;
    j += 1;
  }
  return { end: src.length, value: unescape(out), raw: out, interpolated, kind: "broken" };
}

/** From just inside ${, return the index after the matching }. */
function skipJsExpression(src, i) {
  let depth = 1;
  while (i < src.length && depth > 0) {
    const c = src[i];
    if (c === '"' || c === "'" || c === "`") {
      i = readJsString(src, i, PLACEHOLDER).end;
      continue;
    }
    if (c === "{") depth += 1;
    else if (c === "}") depth -= 1;
    i += 1;
  }
  return i;
}

/** Read a Python string literal (any prefix, single or triple quoted) at i, or null. */
function readPyString(src, i) {
  let j = i;
  while (j < src.length && /[rRbBuUfF]/.test(src[j]) && j - i < 2) j += 1;
  const prefix = src.slice(i, j).toLowerCase();
  const q = src[j];
  if (q !== '"' && q !== "'") return null;
  if (prefix && i > 0 && isIdent(src[i - 1])) return null;
  const triple = src.startsWith(q.repeat(3), j);
  const close = triple ? q.repeat(3) : q;
  let k = j + close.length;
  let body = "";
  while (k < src.length) {
    if (src[k] === "\\" && !prefix.includes("r")) {
      body += src.slice(k, k + 2);
      k += 2;
      continue;
    }
    if (src.startsWith(close, k)) {
      const fString = prefix.includes("f");
      const interpolated = fString && /\{(?!\{)/.test(body.replace(/\{\{/g, ""));
      let raw = prefix.includes("r") ? body : unescape(body);
      if (fString) raw = raw.replaceAll("{{", "{").replaceAll("}}", "}");
      return { end: k + close.length, value: raw, interpolated, kind: fString ? "fstring" : "string" };
    }
    if (!triple && src[k] === "\n") return { end: k, value: body, interpolated: false, kind: "broken" };
    if (prefix.includes("r") && src[k] === "\\") {
      body += src.slice(k, k + 2);
      k += 2;
      continue;
    }
    body += src[k];
    k += 1;
  }
  return { end: src.length, value: body, interpolated: false, kind: "broken" };
}

function readString(src, i, lang, sub) {
  return lang === "py" ? readPyString(src, i) : readJsString(src, i, sub);
}

/**
 * Parse the first argument of a call whose "(" is at `open`. Returns { command } for one plain
 * literal, or { refuse } with the reason.
 */
function firstArgument(src, open, lang) {
  let i = skipSpace(src, open + 1, lang);
  if (lang === "py" && src.startsWith("command", i)) {
    const after = skipSpace(src, i + "command".length, lang);
    if (src[after] === "=" && src[after + 1] !== "=") i = skipSpace(src, after + 1, lang);
  }
  const lit = readString(src, i, lang, PLACEHOLDER);
  if (!lit || lit.kind === "broken") return { refuse: "its command is not a plain string literal" };
  if (lit.interpolated) {
    return { refuse: "its command is built with interpolation, which runs unquoted; pass a plain string literal" };
  }
  const next = skipSpace(src, lit.end, lang);
  if (src[next] !== "," && src[next] !== ")") {
    return { refuse: "its command is not one plain string literal (it is joined or computed)" };
  }
  return { command: lit.value };
}

/**
 * Every sh() command in an eval cell. `lang` is "js" or "py" (omp's eval `language`).
 * Returns { commands: string[] } or { refuse: string }.
 */
export function shellCommands(code, lang) {
  const src = String(code ?? "");
  if (lang !== "js" && lang !== "py") return { refuse: `eval language ${JSON.stringify(lang)} is not one the guard reads` };
  for (const name of BRIDGE_NAMES) {
    if (src.includes(name)) {
      return { refuse: `the cell names ${name}, omp's internal shell bridge, which runs commands no hook sees` };
    }
  }
  const commands = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (lang === "py" && c === "#") {
      i = skipSpace(src, i, lang);
      continue;
    }
    if (lang === "js" && (src.startsWith("//", i) || src.startsWith("/*", i))) {
      i = skipSpace(src, i, lang);
      continue;
    }
    if (c === '"' || c === "'" || c === "`" || (lang === "py" && /[rRbBuUfF]/.test(c) && !isIdent(src[i - 1] ?? " "))) {
      const lit = readString(src, i, lang, PLACEHOLDER);
      if (lit) {
        if (/\bsh\s*[(`]/.test(lit.value)) {
          return { refuse: "a string in the cell holds an sh call (code run through exec, eval or Function), which the guard cannot follow" };
        }
        if (lang === "js" && lit.kind === "template" && lit.interpolated) {
          // ${...} bodies are code: scan them as well.
          const inner = shellCommandsInTemplate(src, i);
          if (inner.refuse) return inner;
          commands.push(...inner.commands);
        }
        i = lit.end;
        continue;
      }
    }
    if (isIdentStart(c) && !isIdent(src[i - 1] ?? " ")) {
      let j = i;
      while (j < src.length && isIdent(src[j])) j += 1;
      const word = src.slice(i, j);
      if (word === "sh") {
        const before = src.slice(0, i).trimEnd();
        if (before.endsWith(".") && !before.endsWith("..")) {
          return { refuse: "the cell reads sh as a property (x.sh), which the guard cannot follow" };
        }
        const k = skipSpace(src, j, lang);
        if (src[k] === "(") {
          const arg = firstArgument(src, k, lang);
          if (arg.refuse) return { refuse: `an sh() call in the cell cannot be checked: ${arg.refuse}` };
          commands.push(arg.command);
          i = k + 1;
          continue;
        }
        if (lang === "js" && src[k] === "`") {
          // The prelude builds the command from strings.raw, so the shell gets the escapes as written.
          const lit = readJsString(src, k, `'${PLACEHOLDER}'`);
          if (lit.kind === "broken") return { refuse: "an sh`...` template in the cell is not closed" };
          commands.push(lit.raw);
          const inner = lit.interpolated ? shellCommandsInTemplate(src, k) : { commands: [] };
          if (inner.refuse) return inner;
          commands.push(...inner.commands);
          i = lit.end;
          continue;
        }
        return { refuse: "the cell uses sh without calling it (passing, aliasing or reassigning it), which the guard cannot follow" };
      }
      i = j;
      continue;
    }
    i += 1;
  }
  return { commands };
}

/** sh() commands inside the ${...} bodies of the template literal starting at i. */
function shellCommandsInTemplate(src, i) {
  const commands = [];
  let j = i + 1;
  while (j < src.length && src[j] !== "`") {
    if (src[j] === "\\") {
      j += 2;
      continue;
    }
    if (src[j] === "$" && src[j + 1] === "{") {
      const end = skipJsExpression(src, j + 2);
      const inner = shellCommands(src.slice(j + 2, end - 1), "js");
      if (inner.refuse) return inner;
      commands.push(...inner.commands);
      j = end;
      continue;
    }
    j += 1;
  }
  return { commands };
}

/** The whole cell as one shell command, so dcg's inline-script scan reads its code. */
export function cellAsCommand(code, lang) {
  const quoted = `'${String(code ?? "").replaceAll("'", `'\\''`)}'`;
  return lang === "py" ? `python3 -c ${quoted}` : `node -e ${quoted}`;
}
