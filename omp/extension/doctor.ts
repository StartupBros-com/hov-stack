// Run by scripts/harness-doctor.sh (check 10e3) under bun, the runtime omp runs on. It imports the
// extension entry as omp's --trusted-extension does, then lists the Claude Code deny rules in
// effect from a folder whose form the guard shim cannot check: under omp each of those refuses
// every call to its tool (lib/deny-floor.ts). Plain JavaScript in a .ts file.
//
//   bun omp/extension/doctor.ts [folder]      (default: the working directory)
//
// Output, one line each:
//   entry ok <module> <module> ...   or   entry failed <first line of the error>
//   deny <number of deny rules in effect>
//   unchecked <tool>\t<rule>\t<settings file>   per rule the shim cannot check in its form
//   unreadable <settings file>             per settings file whose deny list cannot be read
// Exit 0 when it ran to the end.

import { denyRuleChecked, loadDenyFloor } from "./lib/deny-floor.ts";

const cwd = process.argv[2] || process.cwd();

try {
  const entry = await import("./index.ts");
  if (typeof entry.default !== "function") throw new Error("index.ts has no default export function");
  console.log(`entry ok ${entry.MODULES.map(([name]) => name).join(" ")}`);
} catch (err) {
  console.log(`entry failed ${String((err && err.message) || err).split("\n")[0]}`);
}

const floor = loadDenyFloor({ cwd });
console.log(`deny ${floor.rules.length}`);
for (const r of floor.rules) if (!denyRuleChecked(r)) console.log(`unchecked ${r.tool}\t${r.rule}\t${r.file}`);
for (const file of floor.unreadable) console.log(`unreadable ${file}`);
