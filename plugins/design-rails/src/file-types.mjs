// What the tools read from a tree: scan.mjs measures these files, and posture.mjs
// uses the same lists to decide whether an app has UI at all.

// UI by extension alone. Plain scripts are scanned too, but an API is made of them.
export const UI_EXT = new Set([".tsx", ".jsx", ".css", ".scss", ".astro", ".vue", ".svelte"]);
export const SOURCE_EXT = new Set([...UI_EXT, ".ts", ".js"]);
export const SKIP_DIRS = new Set([
  "node_modules", ".next", ".git", "dist", "build", "out", "coverage",
  ".turbo", ".vercel", "storybook-static", "__snapshots__",
  // Git worktrees hold a full copy of the repo per branch. Descending into them
  // is not merely slow, it is WRONG: findings from other branches get counted as
  // if they were the current tree, and shared values are counted once per
  // worktree, inflating every total. Measured on one monorepo: 2,094,521 files
  // walked, of which 2,041,146 were worktree copies — a 40x amplification over
  // the ~6k files that actually matter.
  ".claude", ".worktrees", "worktrees",
  ".cache", ".venv", "venv", "__pycache__", "vendor", "target",
]);
