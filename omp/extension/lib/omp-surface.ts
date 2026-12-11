// omp's own settings files, for the guard shim (plan U4). Plain JavaScript in a .ts file: node
// and bun load it.
//
// settings-guard asks before an edit to Claude Code's settings files; it runs under omp too, but
// it knows only their basenames, and hooks/bin/node-hook starts it only for a payload naming
// `settings.`. This is the same check for the files that set an omp session's providers, models
// and tool settings: every file in PI_CONFIG_FILES (omp/hov-omp.yml, the private overlay.yml) and
// config.yml and models.yml in omp's agent dir (PI_CODING_AGENT_DIR, else ~/.omp/agent).
// Paths are compared as written and after resolving links, as hooks/agy/agy-guard.js does, so
// an edit through the ~/.omp/agent/models.yml link to the private overlay is caught too.

import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { resolveReal } = require("../../../hooks/agy/agy-guard.js");

/** The protected files for this environment. */
export function protectedSurface(env = process.env, home = os.homedir()) {
  const agentDir = env.PI_CODING_AGENT_DIR || path.join(home, ".omp", "agent");
  const files = String(env.PI_CONFIG_FILES || "")
    .split(path.delimiter)
    .filter(Boolean)
    .map(p => path.resolve(p));
  files.push(path.join(agentDir, "config.yml"), path.join(agentDir, "models.yml"));
  return { files };
}

/** The reason a write to `file` (absolute) needs a yes, or null. */
export function surfaceReason(file, surface) {
  const real = resolveReal(file);
  for (const f of surface.files) {
    if (file === f || real === f || real === resolveReal(f)) {
      return `Editing omp's settings (${f}). It changes the providers, models and tool settings omp sessions use; confirm before applying.`;
    }
  }
  return null;
}
