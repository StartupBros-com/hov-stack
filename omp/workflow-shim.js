// Workflow shim for running hov-stack's Claude Code Workflow scripts on omp's JS eval kernel (plan U13).
// Plain JavaScript ESM: runs in bun (omp's JS eval kernel) and node --test.
//
// Maps hov workflow globals onto omp's eval kernel:
//   - `export const meta = ...`  -> rewritten to `const meta = ...`
//   - `agent(prompt, opts)`      -> maps `agentType` (lean-reader -> hov-reader, lean-collector -> hov-collector)
//                                   and `schema` onto omp eval's `agent()` + `.wait()`, validating JSON output
//   - `parallel(tasks)`          -> concurrent execution; a failed task resolves to `null` (never rejects the batch)
//   - `pipeline(stages, init)`   -> sequential stage threading
//   - `phase(name)` / `log(msg)` -> delegates to eval kernel globals when present
//
// No resume journaling: a failed workflow run is rerun from scratch.

import { readFileSync } from "node:fs";
import path from "node:path";

const AGENT_TYPE_MAP = {
  "lean-reader": "hov-reader",
  "hov-reader": "hov-reader",
  "lean-collector": "hov-collector",
  "hov-collector": "hov-collector",
  "general-purpose": "task",
  task: "task",
};

/** Rewrite top-level ESM `export` declarations used by hov workflows so the script runs inside an async wrapper. */
export function rewriteWorkflowSource(source) {
  if (typeof source !== "string") throw new TypeError("workflow source must be a string");
  return source
    .replace(/^\s*export\s+(const|let|var|async\s+function|function)\s+/gm, "$1 ")
    .replace(/^\s*export\s+default\s+/gm, "const __workflowDefault = ");
}

/** Map hov Workflow `agent()` options onto omp eval-kernel `agent()` options. */
export function mapAgentOptions(opts = {}) {
  const raw = opts && typeof opts === "object" ? opts : {};
  const modelTier = typeof raw.model === "string" ? raw.model.trim().toLowerCase() : "";
  const defaultForTier = modelTier === "haiku" ? "sonic" : "task";
  const mappedAgent = (raw.agentType && AGENT_TYPE_MAP[raw.agentType]) || raw.agent || defaultForTier;
  const out = { agent: mappedAgent };
  if (raw.label || raw.phase) out.label = String(raw.label || raw.phase);
  if (raw.schema && typeof raw.schema === "object") {
    out.schema = raw.schema;
    out.schemaMode = "strict";
  }
  return out;
}

/** Lightweight JSON Schema validator for workflow stage outputs (type + required + properties). */
export function validateAgainstSchema(value, schema, at = "$") {
  if (!schema || typeof schema !== "object") return value;
  const expected = schema.type;
  if (expected) {
    const allowed = Array.isArray(expected) ? expected : [expected];
    const matches = allowed.some(t => {
      if (t === "null") return value === null;
      if (t === "array") return Array.isArray(value);
      if (t === "object") return value !== null && typeof value === "object" && !Array.isArray(value);
      if (t === "integer") return typeof value === "number" && Number.isInteger(value);
      if (t === "number") return typeof value === "number" && Number.isFinite(value);
      return typeof value === t;
    });
    if (!matches) {
      throw new Error(`schema validation failed at ${at}: expected ${allowed.join("|")}, got ${value === null ? "null" : typeof value}`);
    }
  }
  if (Array.isArray(schema.enum) && !schema.enum.includes(value)) {
    throw new Error(`schema validation failed at ${at}: value not in enum`);
  }
  if (value && typeof value === "object" && !Array.isArray(value)) {
    if (Array.isArray(schema.required)) {
      for (const req of schema.required) {
        if (!(req in value)) throw new Error(`schema validation failed at ${at}: missing required property ${req}`);
      }
    }
    if (schema.properties && typeof schema.properties === "object") {
      for (const [k, propSchema] of Object.entries(schema.properties)) {
        if (k in value) validateAgainstSchema(value[k], propSchema, `${at}.${k}`);
      }
    }
  }
  if (Array.isArray(value) && schema.items && typeof schema.items === "object") {
    for (let i = 0; i < value.length; i += 1) {
      validateAgainstSchema(value[i], schema.items, `${at}[${i}]`);
    }
  }
  return value;
}

function parseJsonResult(raw) {
  if (raw !== null && typeof raw === "object") return raw;
  if (typeof raw !== "string") return raw;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    const fenced = /```(?:json)?\s*([\s\S]*?)```/i.exec(trimmed);
    if (fenced) return JSON.parse(fenced[1].trim());
    throw new Error(`workflow agent output is not valid JSON: ${trimmed.slice(0, 120)}`);
  }
}

/** Default spawn adapter using omp's JS eval-kernel `globalThis.agent`. */
async function defaultKernelSpawn(promptText, mappedOpts) {
  if (typeof globalThis.agent !== "function") {
    throw new Error("omp eval kernel `agent()` global is not available in this runtime");
  }
  const handle = await globalThis.agent(promptText, mappedOpts);
  return typeof handle?.wait === "function" ? await handle.wait() : handle;
}

/** Build the workflow runtime bindings (`args`, `agent`, `parallel`, `pipeline`, `phase`, `log`). */
export function createWorkflowRuntime({
  args = {},
  spawnAgent = defaultKernelSpawn,
  phase: phaseSink,
  log: logSink,
} = {}) {
  const phases = [];
  const logs = [];
  const frozenArgs = Object.freeze({ ...(args || {}) });

  function phase(title) {
    const text = String(title || "");
    phases.push(text);
    if (typeof phaseSink === "function") phaseSink(text);
    else if (typeof globalThis.phase === "function") globalThis.phase(text);
  }

  function log(message) {
    const text = String(message ?? "");
    logs.push(text);
    if (typeof logSink === "function") logSink(text);
    else if (typeof globalThis.log === "function") globalThis.log(text);
  }

  async function agent(promptOrLines, opts = {}) {
    const promptText = Array.isArray(promptOrLines) ? promptOrLines.join("\n") : String(promptOrLines ?? "");
    const mapped = mapAgentOptions(opts);
    const raw = await spawnAgent(promptText, mapped, opts);
    if (opts && opts.schema) {
      const parsed = parseJsonResult(raw);
      return validateAgainstSchema(parsed, opts.schema);
    }
    return raw;
  }

  async function parallel(tasks) {
    const list = Array.isArray(tasks) ? tasks : [];
    const settled = await Promise.allSettled(
      list.map(item => Promise.resolve().then(() => (typeof item === "function" ? item() : item))),
    );
    return settled.map(entry => {
      if (entry.status === "fulfilled") return entry.value;
      log(`workflow parallel agent failed (resolved to null): ${entry.reason && entry.reason.message ? entry.reason.message : String(entry.reason)}`);
      return null;
    });
  }

  async function pipeline(stages, initial) {
    let acc = initial;
    for (const stage of Array.isArray(stages) ? stages : []) {
      acc = await stage(acc);
    }
    return acc;
  }

  return { args: frozenArgs, agent, parallel, pipeline, phase, log, phases, logs };
}
/** Execute workflow source text through the shim and return `{ meta, result, phases, logs }`. */
export async function runWorkflowSource(source, runtimeOpts = {}) {
  const rewritten = rewriteWorkflowSource(source);
  const rt = createWorkflowRuntime(runtimeOpts);
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const wrapped = `let __metaBox = null;\nconst __result = await (async () => {\n${rewritten.replace(/^(\s*)(?:const|let|var)\s+meta\s*=/m, "$1const meta = __metaBox =")}\n})();\nreturn { meta: __metaBox, result: __result };`;
  const runner = new AsyncFunction("args", "agent", "parallel", "pipeline", "phase", "log", wrapped);
  const out = await runner(rt.args, rt.agent, rt.parallel, rt.pipeline, rt.phase, rt.log);
  return {
    meta: out ? out.meta : null,
    result: out ? out.result : undefined,
    phases: rt.phases,
    logs: rt.logs,
  };
}

/** Read and run a workflow `.js` file from disk through the shim. */
export async function runWorkflowFile(filePath, args = {}, opts = {}) {
  const abs = path.resolve(filePath);
  const source = readFileSync(abs, "utf8");
  return runWorkflowSource(source, { ...opts, args });
}

/** Build a self-contained JS eval cell snippet to execute a workflow file inside omp's eval kernel. */
export function buildEvalSnippet(shimPath, workflowPath, args = {}) {
  return [
    `import { runWorkflowFile } from ${JSON.stringify(path.resolve(shimPath))};`,
    `const outcome = await runWorkflowFile(${JSON.stringify(path.resolve(workflowPath))}, ${JSON.stringify(args)});`,
    `return outcome;`,
  ].join("\n");
}
