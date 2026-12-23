## Highlights

- The posture check no longer passes a workspace when it has not looked at the UI, and it now checks Vue, Astro, Svelte, JSX and stylesheet-only apps.
- The wired check passes only when an instruction file Claude Code loads names design/DESIGN.md.

## Details

These workspaces exited 0 before and now exit 1:

- An `apps/*` app whose UI is Vue, Astro, Svelte, JSX or CSS/SCSS, or sits outside `components/`, `app/` and `src/`. It now gets the checks: fix the failing rows.
- An npm, Yarn or Bun workspace (members listed only in the root `package.json`). It was checked as one app at the root; now each `apps/*` app is checked.
- An `apps/*` app whose UI is in `.js`, `.ts` or `.html`, known by a UI framework in its `package.json` (React, Next, Vue, Svelte and the like) or by an `index.html`. A symlinked folder under `apps/` counts too.
- A root package with UI in its `src/`, `app/`, `pages/`, `components/` or `styles/`, or its own `index.html`, and none under `apps/`. The root is now checked as an app.
- No `apps/<name>/package.json` unit at all (an empty workspace, or members only in `packages/` or other folders). Run `posture` on each app folder instead.
- Only API-only apps under `apps/`, with UI in a package or other workspace member. Run `posture` on the folder the output names. UI files in other root folders, such as a `docs/` stylesheet, are named and do not fail the run.
- An app too large to tell whether it has UI (over 20,000 entries walked). Run `posture` on that app folder.

Also failing now: an app where `AGENTS.md` names the design file but the `CLAUDE.md` beside it does not import it. Add an `@AGENTS.md` line to that `CLAUDE.md`, outside any code block.

A workspace whose apps have no UI still exits 0 and prints `nothing needed checking` instead of `PASS`. `--json` keeps `root`, `results` and `failed`, and adds `verdict`, `checked`, `noUi`, `unknown` and `notLookedAt`.
