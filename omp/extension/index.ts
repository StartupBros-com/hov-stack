// hov-stack's trusted omp extension (plan KTD3, U4): bin/hov-omp passes this one file with
// --trusted-extension, which turns off omp's own extension discovery, so everything hov-stack
// adds to an omp session is a module listed here, bound in this order:
//   05-hov-mail   hov mail delivery (plugins/hov/omp/hov-mail.ts)
//   10-guards     Claude Code's PreToolUse hooks and deny list on every tool call
// A module that fails to load or bind stops omp at startup (omp treats a trusted extension's
// failure as fatal), so a session never runs with a guard missing.
// Plain JavaScript in a .ts file: node and bun load it.

import hovMail from "./modules/05-hov-mail.ts";
import guards from "./modules/10-guards.ts";

export const MODULES = [
  ["05-hov-mail", hovMail],
  ["10-guards", guards],
];

export default function hovStack(pi) {
  for (const [name, bind] of MODULES) {
    if (typeof bind !== "function") throw new Error(`hov-stack omp module ${name} exports no function`);
    try {
      bind(pi);
    } catch (err) {
      throw new Error(`hov-stack omp module ${name} failed to bind: ${err && err.message}`);
    }
  }
}
