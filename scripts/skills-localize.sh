#!/usr/bin/env bash
# skills-localize.sh — re-assert local skill policy over the jsm-managed skill trees.
#
# WHY THIS EXISTS
#   Most of ~/.claude/skills is owned by jsm (jeffreys-skills.md). `jsm install-all`,
#   `jsm upgrade`, and the nightly auto-update re-add skills we retired and replace
#   local edits with pristine upstream copies. `pin` only freezes a *version*, not content.
#   This reconciler re-applies our local policy IDEMPOTENTLY so it survives jsm:
#     • retired skills stay uninstalled (re-trashed if jsm re-adds them)
#     • local forks stay deployed
#     • the local layer stays applied over kept jsm skills (LOCAL LAYER below)
#
# SOURCES OF TRUTH (version-controlled here, except the overlay's additions)
#   retired-skills.txt           one skill name per line (# comments ok) → kept uninstalled.
#                                 `<name> replaced-by=<plugin>@<marketplace>` holds the
#                                 retirement (DRIFT, skill left in place) until
#                                 installed_plugins.json records that plugin at user scope,
#                                 so retiring never leaves a host with neither (#358)
#   plugins/hov-stack/skills/<name>/  full local (non-jsm) skills → deployed into ~/.claude/skills/
#                                 unless an enabled plugin provides a skill of that name
#                                 (skill-collision-check.py --plugin-skill-names): that fork
#                                 is skipped, and check reports an existing real
#                                 ~/.claude/skills/<name> as a duplicate DRIFT. Codex still
#                                 gets the fork.
#   skills-stack/<name>/          harness-coupled skills (run ~/.claude/scripts/...) → deployed
#                                 into ~/.claude/skills/ alongside plugins/hov-stack/skills/
#                                 (existing ./setup symlinks are preserved untouched) and into
#                                 ~/.codex/skills/ when codex-skills.txt lists them.
#                                 SKILLS_STACK_DIR names another dir (empty disables when
#                                 SKILLS_LOCAL_DIR is overridden in hermetic tests).
#   harnesses/codex/skills/<name>/  Codex-only skills → deployed into ~/.codex/skills/ when
#                                 codex-skills.txt lists them, never into the Claude tree.
#                                 Looked up after the pack and before skill-plugins folders.
#                                 papercut lives here: Claude gets it from the papercut
#                                 plugin (#249). SKILLS_CODEX_ONLY_DIR names another dir
#   skills-patches/<name>/<rel>   content overlays, 3-way merged onto the installed jsm skill
#   skills-patches/<name>/.base/  the upstream files each overlay was written against, plus
#                                 VERSION; never deployed
#   <overlay>/skills-patches/     the host's patches, same layout (README.md, "The private
#                                 overlay"). They add files to this repository's, never
#                                 replace them: where both carry a file, this repository's
#                                 applies and a differing host copy is DRIFT.
#                                 SKILLS_HOST_PATCHES_DIR names another dir, or none when
#                                 empty; SKILLS_PATCHES_DIR alone means no host patches
#   local-tooling-note.md        one-line note put after the frontmatter of every jsm skill
#   local-tooling-note.codex.md  whose pristine text names beads/br/bv, NTM, Agent Mail,
#                                 idea-wizard or retired cass commands (none installed here);
#                                 the Codex trees get the .codex one
#   codex-skills.txt             pack forks and harnesses/codex/skills/ names that deploy to ~/.codex/skills/
#   <overlay>/codex-skills.txt   extra Codex names, from local forks or listed plugin skills;
#                                 CODEX_SKILLS_HOST_LIST overrides it (empty means none)
#   <overlay>/retired-skills.txt extra retirements; RETIRED_SKILLS_HOST_LIST overrides it
#                                 (empty means none), with the same replaced-by= rules
#   <overlay>/skill-plugins      absolute plugin folders, one per line, # comments allowed;
#                                 SKILL_PLUGINS_LIST overrides it (empty means none)
#   skills-legacy-overlays.txt   hashes of the files the pre-#2091 layer wrote; a skill that
#                                 still holds one is reinstalled, never taken as pristine, and
#                                 only listed bytes let an overlay's .base stand in for pristine
#
# LOCAL LAYER (dotfiles#2091)
#   jsm refuses to upgrade a skill whose files differ from what it installed, so the layer
#   is reversible. `apply` saves the pristine copy of every file it changes, and the hash of
#   what it wrote, under $SKILLS_LOCALIZE_STATE (default ~/.local/state/skills-localize).
#   The jsm auto-update wrapper runs `unapply <skill>` before `jsm upgrade <skill>`: the
#   pristine copies go back wherever the live file still matches what apply wrote, jsm
#   upgrades a plain skill, and ExecStopPost re-applies. A file edited by hand after apply
#   is never overwritten: apply and check report it as DRIFT, and unapply exits 4 naming it.
#   Saved state is synced to disk before it is renamed into place, and each pristine copy's
#   own sha256 is saved beside it (#593): a copy that no longer matches (a crash, a full
#   disk) is an ERROR naming it, never a merge conflict, and unapply exits 5 instead of
#   restoring it. State saved before that, or by an older copy of this script, has no sums:
#   there only a missing or empty copy, or one holding a NUL byte, counts as damaged, and
#   apply records the sums once a run shows the saved copies reproduce every live file.
#   Where upstream changed the same lines as an overlay, our side wins and the file is
#   listed in $SKILLS_LOCALIZE_STATE/conflicts, which the weekly jsm digest names; `rebase`
#   (from a worktree) then moves that overlay's base forward.
#   Runs serialize on $SKILLS_LOCALIZE_STATE/.lock. A caller already holding it exclusively
#   (the wrapper holds it from unapply until jsm has written) passes that fd as
#   SKILLS_LOCALIZE_LOCK_FD, and the run uses the caller's lock instead of waiting on it.
#
# THREE SKILL TREES, ONE POLICY
#   jsm installs into ~/.claude/skills and mirrors every skill into ~/.agents/skills (and
#   into ~/.gemini/skills and ~/.cursor/skills unless its skills.disabled_mirrors names
#   them; nothing here touches those two). Codex CLI reads ~/.agents/skills and its
#   deprecated $CODEX_HOME/skills (~/.codex/skills), and lists a skill found in both twice
#   (codex 0.166.0, seen in its session logs 2026-10-29). Everything in THIS file was
#   Claude-only until codex-skills.txt: a fork added to the local skills never reached
#   Codex, so emil-design-eng and kill-ai-slop were live in Claude and simply absent from
#   Codex. codex-skills.txt is an explicit allowlist rather than a blanket sync — see that
#   file for why; it deploys to ~/.codex/skills.
#
#   The layer is NOT allowlisted: an overlay or note is a correction to a skill we keep,
#   and a correction that applies in Claude applies in Codex (2026-08-06: all 7 overlay
#   skills had diverged because only the Claude tree was patched). It runs over all three
#   trees (labels claude, codex, agents) and skips any tree where the skill is not
#   installed. jsm also refuses an upgrade when the ~/.agents/skills mirror holds local
#   edits, so unapply restores that tree too. Each label keeps its own saved state, so two
#   labels must never point at one directory.
#
# MODES
#   apply                 (default) enforce policy on ~/.claude/skills (+ ~/.codex/skills
#                         and ~/.agents/skills for the layer, ~/.codex/skills for
#                         allowlisted forks)
#   --dry-run             print what apply would do, change nothing. It is a mode, not a
#                         flag: `apply --dry-run` exits 2, as does any extra word after
#                         apply, --dry-run, check or audit
#   check                exit 1 + DRIFT: lines if a live tree diverges (consumed by
#                         harness-doctor)
#   audit                 read-only report (dotfiles#1202): for every file under
#                         plugins/hov-stack/skills/, print name | sha256 | deployed-claude
#                         (same/DIFFERS/missing) | deployed-codex (same/DIFFERS/missing/n/a,
#                         n/a when the skill is not in codex-skills.txt). No writes.
#   unapply <skill>...    put a skill's pristine files back in every tree. Exit 4 when a
#                         file was edited by hand (nothing changed), 3 when the skill has an
#                         overlay but no saved pristine copy, or still holds pre-#2091 overlay
#                         text (whose added files it removes): only `jsm install --force`
#                         restores either. 5 when a saved pristine copy is damaged or missing
#                         (nothing changed; forget, `jsm install --force`, then apply). 2 on a
#                         bad name, 1 on an error (state saved for another tree, a failed write).
#   forget <skill>...     drop a skill's saved state; the next apply treats the live files
#                         as pristine
#   rebase <skill> <ver>  from a worktree's copy of this script: make the installed
#                         pristine files the overlay's new base and the merged result its new
#                         overlay; review the diff before committing. Each file goes back to
#                         the root it came from, so a host patch is rewritten in place, outside
#                         this repository's review
#   sources               print the real path of every input this script reads that exists
#                         (this checkout, the skill folders, the overlay and its lists, the
#                         skill-plugin folders), one per line. No lock, no state, no writes.
#                         An input added above belongs in print_sources too
#
# WIRING
#   1. wt-done.sh runs this installed copy's `apply` once a merge is current in a
#      checkout that holds one of its `sources` (2026-11-14). A worktree's copy never
#      runs, since it would deploy that worktree's files. Until the 2026-11-02 switch,
#      dotup ran apply after install.sh (#909)
#   2. the jsm auto-update unit: the wrapper runs `unapply` per pending skill, and
#      ExecStopPost (jsm-auto-update.service.d/zz-skills-localize.conf) runs `apply`
#   3. harness-doctor runs `skills-localize.sh check` and warns on DRIFT
set -uo pipefail

# Resolve THROUGH symlinks. The canonical invocation path is ~/.claude/scripts/, which
# sync.sh symlinks to dotfiles/scripts/. A logical `cd ../` from a symlinked dir
# collapses to ~/.claude (WRONG — the tool would find no manifest and silently no-op).
# readlink -f + `cd -P` resolves to the real dotfiles dir regardless of how we were invoked.
SELF=$(readlink -f "${BASH_SOURCE[0]}")
HERE=$(cd -P "$(dirname "$SELF")/.." && pwd) || { echo "skills-localize: cannot resolve script directory" >&2; exit 1; }
SKILLS="${SKILLS_DIR:-$HOME/.claude/skills}"
TRASH="$SKILLS/.trash"
RETIRED="$HERE/retired-skills.txt"
# Claude Code's record of installed plugins, read for replaced-by= entries. Overridable
# so tests can point at a fixture.
INSTALLED_PLUGINS="${SKILLS_INSTALLED_PLUGINS:-$HOME/.claude/plugins/installed_plugins.json}"
# Overridable so tests can point at fixture trees instead of this repo's real
# plugins/hov-stack/skills/, harnesses/codex/skills/, codex-skills.txt, overlays, notes
# and saved layer state.
LOCAL="${SKILLS_LOCAL_DIR:-$HERE/plugins/hov-stack/skills}"
# Match HOST_PATCHES's hermetic-test rule: when a caller overrides SKILLS_LOCAL_DIR
# without setting SKILLS_STACK_DIR, do not pull this checkout's skills-stack/ into it.
if [ -n "${SKILLS_STACK_DIR+set}" ]; then
  STACK_SKILLS=$SKILLS_STACK_DIR
elif [ -z "${SKILLS_LOCAL_DIR+set}" ]; then
  STACK_SKILLS="$HERE/skills-stack"
else
  STACK_SKILLS=""
fi
CODEX_ONLY="${SKILLS_CODEX_ONLY_DIR:-$HERE/harnesses/codex/skills}"
PATCHES="${SKILLS_PATCHES_DIR:-$HERE/skills-patches}"
NOTE_CLAUDE="${SKILLS_NOTE_FILE:-$HERE/local-tooling-note.md}"
NOTE_CODEX="${SKILLS_NOTE_FILE_CODEX:-$HERE/local-tooling-note.codex.md}"
STATE="${SKILLS_LOCALIZE_STATE:-${XDG_STATE_HOME:-$HOME/.local/state}/skills-localize}"
CODEX_SKILLS="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
CODEX_LIST="${CODEX_SKILLS_LIST:-$HERE/codex-skills.txt}"
AGENTS_SKILLS="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
LEGACY="${SKILLS_LEGACY_LIST:-$HERE/skills-legacy-overlays.txt}"
# These inputs also apply to audit, independently of the host patch opt-out.
# A missing lib/overlay.sh is reported where the host's patches are read, below.
OVERLAY=
if [ -f "$HERE/lib/overlay.sh" ]; then
  # shellcheck source=lib/overlay.sh
  . "$HERE/lib/overlay.sh"
  OVERLAY=$(overlay_dir) || OVERLAY=
fi
CODEX_HOST_LIST=${CODEX_SKILLS_HOST_LIST-${OVERLAY:+$OVERLAY/codex-skills.txt}}
RETIRED_HOST_LIST=${RETIRED_SKILLS_HOST_LIST-${OVERLAY:+$OVERLAY/retired-skills.txt}}
PLUGIN_LIST=${SKILL_PLUGINS_LIST-${OVERLAY:+$OVERLAY/skill-plugins}}
PLUGIN_FOLDERS=()
if [ -f "$PLUGIN_LIST" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%%#*}
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    case $line in /*)
      if [ -d "$line" ] && [ -f "$line/.claude-plugin/plugin.json" ]; then PLUGIN_FOLDERS+=("$line"); fi ;;
    esac
  done < "$PLUGIN_LIST"
fi

# The note's opening words: a line starting with them right after the frontmatter is ours.
MARKER='> **Local tooling on this machine.**'
# Vocabulary that earns a skill the note, matched case-insensitively against its pristine
# *.md text with the note line itself excluded.
# Covers every command skills-beads-sweep-check.py flags, so a skill it would call CRITICAL
# always earns the note.
VOCAB='\bbr (create|list|close|update|ready|show|sync|dep)\b|\bbv (--|robot|prioritize\b)|\bbd (onboard|ready|show|update|close|sync)\b|\bbeads\b|\bbeads-|\bntm\b|agent mail|agent-mail|mcp_agent_mail|file_reservation|idea-wizard|\bcass (search|index|health|stats|status|view|expand|timeline|export|doctor|capabilities|introspect|context|diag)\b|\bcass-rerank\b|\bcass-vec\b|/cass\b|\bcass-mine\b|\bcass-juncture-mine\b'

usage() { echo "usage: skills-localize.sh [apply|--dry-run|check|audit|sources|unapply <skill>...|forget <skill>...|rebase <skill> <version>]" >&2; }

# apply, --dry-run, check, audit and sources take no further arguments. A trailing word used to
# be ignored, so `apply --dry-run` did a real apply; refuse it before anything changes.
# Checked on the original argv, before the modes below shift theirs.
if [ "$#" -gt 1 ]; then
  case "$1" in
    apply|--dry-run|check|audit|sources)
      echo "skills-localize: '$1' takes no further arguments (got: ${*:2}). For a dry run, run 'skills-localize.sh --dry-run' with nothing after it." >&2
      usage; exit 2 ;;
  esac
fi

MODE="apply"; DRY=0
case "${1:-apply}" in
  apply)          MODE="apply" ;;
  --dry-run)      MODE="apply"; DRY=1 ;;
  check)          MODE="check" ;;
  audit)          MODE="audit" ;;
  sources)        MODE="sources" ;;
  unapply|forget) MODE="$1"; shift; [ "$#" -gt 0 ] || { usage; exit 2; } ;;
  rebase)         MODE="rebase"; shift; [ "$#" -eq 2 ] || { usage; exit 2; } ;;
  -h|--help)      awk 'NR == 1 { next } /^#/ { print; next } { exit }' "$SELF"; exit 0 ;;
  *)              usage; exit 2 ;;
esac

drift=0; errors=0
say()  { [ "$MODE" = check ] || echo "$@"; }
note() { echo "$@"; }               # always shown (dry-run plan / drift / errors)
ts()   { date +%Y%m%d%H%M%S 2>/dev/null || echo manual; }

WORK=""
cleanup() { [ -z "$WORK" ] || rm -rf "$WORK"; }
trap cleanup EXIT

# The host's patches (SOURCES OF TRUTH). A unit runs without a session's environment,
# so the overlay is found the way lib/overlay.sh finds it, from HOME.
HOST_PATCHES=""
if [ -n "${SKILLS_HOST_PATCHES_DIR+set}" ]; then
  HOST_PATCHES=$SKILLS_HOST_PATCHES_DIR
elif [ -z "${SKILLS_PATCHES_DIR+set}" ] && [ "$MODE" != audit ] && [ "$MODE" != forget ]; then
  if [ -f "$HERE/lib/overlay.sh" ]; then
    # shellcheck source=lib/overlay.sh
    . "$HERE/lib/overlay.sh"
    HOST_PATCHES=$(overlay_dir) && HOST_PATCHES=$HOST_PATCHES/skills-patches
  else
    note "ERROR: $HERE/lib/overlay.sh is missing — the host's skill patches were not read"
    errors=1; drift=1
  fi
fi

# Every skill name here arrives from a hand-edited manifest and is then interpolated
# into a path that gets `rsync --delete`d or `mv`d. A name is a single path SEGMENT —
# reject anything that could climb out of the tree. `..` is the dangerous one and the
# most plausible typo: it survives an `[ -d "$LOCAL/$name" ]` existence check (the
# parent dir does exist), and `$SKILLS/..` is ~/.claude, so an unvalidated `..` would
# rsync over — or move to .trash — the entire config directory.
valid_skill_name() {
  local name="$1"
  case "$name" in
    ""|.|..)      return 1 ;;
    */*|*\\*)     return 1 ;;      # no separators — a name is one segment
    -*)           return 1 ;;      # never let a name become a command flag
  esac
  [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || return 1
  return 0
}

# Reject and account for a bad manifest entry, so a typo is loud instead of destructive.
reject_name() {
  local name="$1" src="$2"
  note "ERROR: $src entry '$name' is not a valid skill name — refusing to touch it"
  errors=1; drift=1
}

# Prefer jsm's own uninstall (keeps jsm.db consistent + archives to .trash); fall
# back to a manual move so the tool still works offline or if jsm is absent.
# plugin_installed <name@marketplace> → 0 when installed_plugins.json records the plugin at
# user or managed scope, so its skills load in every session; 1 when it does not (a
# project-scoped install loads in one project only); 2 when the record cannot be read (no
# jq, malformed JSON). retire_one holds the retirement on anything but 0.
plugin_installed() {
  local out
  [ -f "$INSTALLED_PLUGINS" ] || return 1
  command -v jq >/dev/null 2>&1 || return 2
  out=$(jq -r --arg p "$1" '(.plugins[$p] // []) | map(select(.scope == "user" or .scope == "managed")) | length' \
    "$INSTALLED_PLUGINS" 2>/dev/null) || return 2
  case "$out" in
    0)          return 1 ;;
    ''|*[!0-9]*) return 2 ;;
    *)          return 0 ;;
  esac
}

# retire_one <name> [<plugin>@<marketplace>] — the second argument is the entry's
# replaced-by= plugin. While that plugin is not installed, the skill stays and the hold
# is DRIFT in every mode, so harness-doctor's `check` surfaces it (#358).
retire_one() {
  local name="$1" replacement="${2:-}"; local dir="$SKILLS/$name"
  if [ -L "$dir" ] && [ -f "$dir/.claude-plugin/plugin.json" ]; then return 0; fi
  [ -n "$name" ] || return 0                      # never operate on an empty name
  valid_skill_name "$name" || { reject_name "$name" "retired-skills.txt"; return 0; }
  [ -e "$dir" ] || return 0                       # already gone → idempotent no-op
  if [ -n "$replacement" ]; then
    local rc=0 why
    plugin_installed "$replacement" || rc=$?
    if [ "$rc" -ne 0 ]; then
      why="its replacement plugin $replacement is not installed at user scope"
      [ "$rc" -eq 2 ] && why="$INSTALLED_PLUGINS could not be read (jq missing or malformed JSON), so its replacement plugin $replacement is unconfirmed"
      note "DRIFT: retired skill '$name' is held in ~/.claude/skills: $why. Run 'claude plugin install $replacement --scope user'; the next apply then retires it"
      drift=1; return 0
    fi
  fi
  if [ "$MODE" = check ]; then
    note "DRIFT: retired skill '$name' is present in ~/.claude/skills (jsm re-added it?)"; drift=1; return 0
  fi
  if [ "$DRY" = 1 ]; then note "would retire: $name"; return 0; fi
  # jsm list is a padded table — match the FIRST column, not the whole line.
  if command -v jsm >/dev/null 2>&1 && JSM_OFFLINE=true jsm list 2>/dev/null | awk '{print $1}' | grep -qx -- "$name"; then
    if JSM_OFFLINE=true jsm uninstall --json "$name" >/dev/null 2>&1; then note "retired (jsm): $name"; return 0; fi
    note "WARN: jsm uninstall failed for '$name' — falling back to .trash"
  fi
  mkdir -p "$TRASH"
  if mv "$dir" "$TRASH/${name}-localize-$(ts)"; then note "retired (moved to .trash): $name"
  else note "ERROR: could not retire '$name'"; errors=1; fi
}

# Each line is `<name> [replaced-by=<plugin>@<marketplace>]`, # comments allowed. Any
# other field, or a malformed replacement, is an ERROR and the entry is left alone: a
# typo must never retire a skill under looser rules than the line meant.
# This reads the list; retire_one only moves entries in the skills tree.
# shellcheck disable=SC2094
enforce_retired() {
  # No argument reads retired-skills.txt; an empty one (no overlay list) reads nothing.
  local file=${1-$RETIRED} label=${2-retired-skills.txt}
  [ -n "$file" ] && [ -f "$file" ] || return 0
  local line name rest tok replacement
  local -a fields
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%%#*}"
    name=""; rest=""
    read -r name rest <<<"$line"
    [ -n "$name" ] || continue
    valid_skill_name "$name" || { reject_name "$name" "$label"; continue; }
    replacement=""
    fields=()
    read -r -a fields <<<"$rest"
    for tok in ${fields[@]+"${fields[@]}"}; do
      case "$tok" in
        replaced-by=*)
          [ -z "$replacement" ] || {
            note "ERROR: $label entry '$name' names more than one replaced-by= — refusing to touch it"
            errors=1; drift=1; continue 2; }
          replacement="${tok#replaced-by=}"
          [[ "$replacement" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || {
            note "ERROR: $label entry '$name' has a malformed '$tok' (want replaced-by=<plugin>@<marketplace>) — refusing to touch it"
            errors=1; drift=1; continue 2; } ;;
        *)
          note "ERROR: $label entry '$name' has an unknown field '$tok' — refusing to touch it"
          errors=1; drift=1; continue 2 ;;
      esac
    done
    [ "$file" = "$RETIRED" ] || note "retirement from $label: $name"
    retire_one "$name" "$replacement"
  done < "$file"
}

# Deploy ONE fork dir into ONE target skills tree. Shared by the Claude tree and the
# Codex tree so both get identical copy/drift semantics; $4 labels the tree in output
# so a DRIFT line says which one moved.
sync_fork() {
  local src="$1" dstroot="$2" name="$3" label="$4"
  # Chokepoint guard: this is the only place `rsync --delete` runs, so validate here
  # too even though callers already do. Defence in depth on a destructive operation.
  # node_modules is excluded in both directions: a skill with a package.json gets
  # `pnpm install` run once in the deployed copy, and neither --delete nor `check`
  # may touch that tree (sign-pdf, 2026-09-11; skills-localize-node-modules.test.sh).
  valid_skill_name "$name" || { reject_name "$name" "$label deploy"; return 0; }
  # If the live entry is a SYMLINK (the pre-existing convention: ~/.claude/skills/<x>
  # → <checkout>/plugins/hov-stack/skills/<x>), it already IS the deployment. `rsync --delete` would
  # follow the symlink and destroy the real target — so never touch symlinked forks.
  [ -L "$dstroot/$name" ] && return 0
  if [ "$MODE" = check ]; then
    rsync -rcln --delete --exclude=node_modules --out-format='%n' "$src" "$dstroot/$name/" 2>/dev/null | grep -q . &&
      { note "DRIFT: $label fork '$name' differs from the skill pack (run apply)"; drift=1; }
    return 0
  fi
  if [ "$DRY" = 1 ]; then
    rsync -rcln --delete --exclude=node_modules --out-format='%n' "$src" "$dstroot/$name/" 2>/dev/null | grep -q . &&
      note "would deploy $label fork: $name"
    return 0
  fi
  mkdir -p "$dstroot/$name"
  if rsync -a --delete --exclude=node_modules "$src" "$dstroot/$name/"; then note "deployed $label fork: $name"
  else note "ERROR: failed to deploy $label fork '$name'"; errors=1; fi
}

# A fork whose name an ENABLED plugin also provides is not copied into the Claude tree:
# the copy would load next to <plugin>:<name> and skill-collision-check.py reports the
# pair as a COLLISION (papercut, 2026-11-07, until #249 moved the pack's copy to
# harnesses/codex/skills). The plugin list comes from the one
# enumeration skill-collision-check.py owns (--plugin-skill-names), for the config dir
# that holds $SKILLS. If the helper fails the fork deploys as before, with a WARN.
# deploy_codex is untouched: Codex has no plugins and still needs the fork.
plugin_skill_names() {
  local cfg_dir
  cfg_dir=$(dirname "$SKILLS")
  python3 "$HERE/scripts/skill-collision-check.py" --plugin-skill-names \
    --claude-dir "$cfg_dir" --settings "$cfg_dir/settings.json" \
    --installed-plugins "${SKILLS_INSTALLED_PLUGINS:-$cfg_dir/plugins/installed_plugins.json}" 2>&1
}

deploy_forks() {
  local src_root d name plugin provided="" label_dir
  [ -d "$LOCAL" ] || { [ -n "$STACK_SKILLS" ] && [ -d "$STACK_SKILLS" ]; } || return 0
  if ! provided=$(plugin_skill_names); then
    note "WARN: could not list plugin-provided skills ($(printf '%s' "$provided" | head -n1)) — deploying every fork"
    provided=""
  fi
  for src_root in "$LOCAL" ${STACK_SKILLS:+"$STACK_SKILLS"}; do
    [ -d "$src_root" ] || continue
    label_dir="plugins/hov-stack/skills"
    [ "$src_root" = "$LOCAL" ] || label_dir="skills-stack"
    for d in "$src_root"/*/; do
      [ -d "$d" ] || continue
      name=$(basename "$d")
      [ -n "$name" ] || continue
      [ -f "$d/SKILL.md" ] || { note "WARN: $label_dir/$name has no SKILL.md — skipped"; continue; }
      plugin=$(printf '%s\n' "$provided" | awk -F'\t' -v n="$name" '$1 == n { print $2; exit }')
      if [ -n "$plugin" ]; then
        if [ "$MODE" = check ]; then
          if [ -d "$SKILLS/$name" ] && [ ! -L "$SKILLS/$name" ]; then
            note "DRIFT: ~/.claude/skills/$name duplicates plugin skill $plugin:$name; remove it"; drift=1
          fi
        else
          note "skip claude fork $name: plugin skill $plugin:$name provides it"
        fi
        continue
      fi
      sync_fork "$d" "$SKILLS" "$name" "claude"
    done
  done
}

# codex_source <name> — print the folder deploy_codex copies <name> from: the skill pack,
# then skills-stack, then harnesses/codex/skills, then the skill-plugins folders. Fails when none holds it.
# The Codex-only folder comes before plugin folders because a Claude plugin's copy can
# run commands through ${CLAUDE_PLUGIN_ROOT}, which Codex never sets (papercut, #249).
codex_source() {
  local folder
  if [ -d "$LOCAL/$1" ]; then printf '%s\n' "$LOCAL/$1"; return 0; fi
  if [ -n "$STACK_SKILLS" ] && [ -d "$STACK_SKILLS/$1" ]; then printf '%s\n' "$STACK_SKILLS/$1"; return 0; fi
  if [ -d "$CODEX_ONLY/$1" ]; then printf '%s\n' "$CODEX_ONLY/$1"; return 0; fi
  for folder in ${PLUGIN_FOLDERS[@]+"${PLUGIN_FOLDERS[@]}"}; do
    if [ -d "$folder/skills/$1" ]; then printf '%s\n' "$folder/skills/$1"; return 0; fi
  done
  return 1
}

# Codex keeps its own skills tree; jsm installs into it independently and nothing here
# reached it before codex-skills.txt existed. Allowlist only — see that file.
# sync_fork writes the deployment, never this list.
# shellcheck disable=SC2094
deploy_codex() {
  if [ ! -d "$CODEX_SKILLS" ]; then
    say "codex: $CODEX_SKILLS absent — skipping (Codex not installed here)"
    return 0
  fi
  local line name file src label deployed=" "
  for file in "$CODEX_LIST" "$CODEX_HOST_LIST"; do
  [ -f "$file" ] || continue
  label=$file
  [ "$file" != "$CODEX_LIST" ] || label=codex-skills.txt
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%%#*}"; line="${line//[[:space:]]/}"
    [ -n "$line" ] || continue
    name="$line"
    valid_skill_name "$name" || { reject_name "$name" "$label"; continue; }
    case $deployed in *" $name "*) continue ;; esac
    if ! src=$(codex_source "$name"); then
      note "WARN: $label lists '$name' but no skill folder holds it ($LOCAL/$name, $CODEX_ONLY/$name or skills/$name in plugin folders listed in $PLUGIN_LIST)"
      continue
    fi
    deployed="$deployed$name "
    # Codex ignores Claude's `disable-model-invocation`; its gate is agents/openai.yaml
    # (see codex-skills.txt). A fork demoted in Claude but missing that file is silently
    # model-invocable in Codex — the exact gap #219 fixed for six forks. Advisory ONLY:
    # this is a repo-level policy omission, not live-tree drift, and harness-doctor
    # consumes check's exit code, so it must never set drift=1.
    if [ ! -f "$src/agents/openai.yaml" ] &&
       grep -qs '^disable-model-invocation:[[:space:]]*true' "$src/SKILL.md"; then
      note "WARN: codex fork '$name' is invoke-only in Claude but ships no agents/openai.yaml — it is model-invocable in Codex"
    fi
    sync_fork "$src/" "$CODEX_SKILLS" "$name" "codex"
  done < "$file"
  done
}

# In hov-skills mode, jsm and skills-cli compile into ~/.agents/skills (never ~/.codex/skills).
# Codex CLI loads both ~/.agents/skills and deprecated ~/.codex/skills and lists duplicates twice,
# so ~/.codex/skills must only hold entries allowlisted in codex-skills.txt (plus symlinks, dot-dirs
# like .system, and sbh when installed). Report unowned or ~/.agents/skills-duplicated plain dirs
# as DRIFT in check mode so stale copies never silently shadow fresh compiled skills.
check_codex_unowned() {
  [ "$MODE" = check ] && [ -d "$CODEX_SKILLS" ] || return 0
  local d name
  for d in "$CODEX_SKILLS"/*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    name=$(basename "$d")
    case $name in .*) continue ;; esac
    if [ "$name" = sbh ] && command -v sbh >/dev/null 2>&1; then continue; fi
    if codex_wants "$name"; then
      if [ -d "$AGENTS_SKILLS/$name" ]; then
        note "DRIFT: $CODEX_SKILLS/$name is allowlisted in codex-skills.txt and also present in $AGENTS_SKILLS/$name (Codex CLI lists duplicates twice)"
        drift=1
      fi
      continue
    fi
    if [ -d "$AGENTS_SKILLS/$name" ]; then
      note "DRIFT: $CODEX_SKILLS/$name is an unowned plain copy duplicating $AGENTS_SKILLS/$name (shadows/duplicates in Codex CLI; remove it)"
    else
      note "DRIFT: $CODEX_SKILLS/$name is an unowned plain copy not in codex-skills.txt (remove it or add to codex-skills.txt)"
    fi
    drift=1
  done
}

# A plain copy has no updater; only check mode reports it, when plugins are in use.
check_unowned() {
  [ "$MODE" = check ] && [ "${#PLUGIN_FOLDERS[@]}" -gt 0 ] || return 0
  local owned=" " output name d folder suffix plugin
  if command -v jsm >/dev/null 2>&1; then
    if ! output=$(JSM_OFFLINE=true jsm list 2>/dev/null); then
      note 'WARN: jsm list failed; skipping the unowned-copy check'; return 0
    fi
    owned=" $(printf '%s\n' "$output" | awk '{print $1}' | tr '\n' ' ') "
  fi
  for d in "$SKILLS"/*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    name=$(basename "$d")
    case $name in .*|synced) continue ;; esac
    # sbh's install.sh writes ~/.claude/skills/sbh on every run, so its installer owns the
    # copy while sbh is installed (`sbh update` replaces only the binary).
    if [ "$name" = sbh ] && command -v sbh >/dev/null 2>&1; then continue; fi
    [ ! -f "$d/.claude-plugin/plugin.json" ] || continue  # a plugin folder made in place
    [ ! -d "$LOCAL/$name" ] || continue
    [ -z "$STACK_SKILLS" ] || [ ! -d "$STACK_SKILLS/$name" ] || continue
    case $owned in *" $name "*) continue ;; esac
    suffix=
    for folder in "${PLUGIN_FOLDERS[@]}"; do
      [ -d "$folder/skills/$name" ] || continue
      plugin=$(node -e 'try {console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).name)} catch {}' "$folder/.claude-plugin/plugin.json")
      suffix=" (it shares its name with $plugin's skill)"; break
    done
    note "DRIFT: ~/.claude/skills/$name is a plain copy nothing owns (not jsm's, not the skill pack's, not a skill plugin's): move it into a skill-plugins folder or remove it$suffix"
    drift=1
  done
}

# A dangling symlink in a skills tree is pure breakage: the skill cannot load, and the
# dead entry still occupies the name so nothing will reinstall it. Three were found in
# ~/.codex/skills on 2026-08-05 (agent-browser, last30days, skill-developer), all
# pointing at ~/.claude/skills entries that no longer exist. Top level only — never
# descend, so a skill's own internal symlinks are left alone.
reap_broken_links() {
  local root="$1" label="$2" link
  [ -d "$root" ] || return 0
  while IFS= read -r -d '' link; do
    if [ "$MODE" = check ]; then
      note "DRIFT: $label has a broken symlink '$(basename "$link")' → $(readlink "$link")"; drift=1; continue
    fi
    if [ "$DRY" = 1 ]; then note "would remove broken $label symlink: $(basename "$link") → $(readlink "$link")"; continue; fi
    if rm "$link"; then note "removed broken $label symlink: $(basename "$link")"
    else note "ERROR: could not remove broken symlink '$link'"; errors=1; fi
  done < <(find "$root" -maxdepth 1 -type l ! -exec test -e {} \; -print0 2>/dev/null)
}

# ---------------------------------------------------------------------------------------
# Local layer (dotfiles#2091). State per tree label (claude|codex|agents) under $STATE/<label>/:
#   root                the tree path this state belongs to
#   manifest/<skill>    one line per file the layer changed: rel<TAB>sha256 of what apply
#                       wrote<TAB>file|absent (whether pristine had the file). After a
#                       failed write the hash field also lists, space-separated, what the
#                       last apply wrote, and a file no longer layered keeps its line
#   pristine/<skill>/   the pristine copies, and .skills-localize.sums: a header line, then
#                       rel<TAB>sha256 of each copy as saved. It lives in the same directory
#                       so that any write of the copies, by any version of this script,
#                       replaces or removes it with them. Without it, only a missing or
#                       empty copy, or one holding a NUL byte, is known to be damaged
#   migrated/<skill>    apply has layered this overlay skill here, so a live file equal to
#                       one of its overlays is upstream's, not a pre-#2091 copy
# $STATE/conflicts lists "<label> <skill>/<rel>" where our side won a conflict.

LABELS=(claude codex agents)
tree_root() { case "$1" in claude) echo "$SKILLS" ;; codex) echo "$CODEX_SKILLS" ;; agents) echo "$AGENTS_SKILLS" ;; esac; }
note_file() { case "$1" in claude) echo "$NOTE_CLAUDE" ;; codex|agents) echo "$NOTE_CODEX" ;; esac; }
sha_of()    { sha256sum "$1" | awk '{print $1}'; }
# durable <path>... — fsync files and directories (GNU sync). ext4's delayed allocation
# can put a rename on disk before the data of the new file it moves, so state is synced
# before it is renamed into place and live files before the state that names them (#593).
durable()   { sync -- "$@"; }
SUMS_FILE=.skills-localize.sums
SUMS_HEADER='# skills-localize pristine sha256 v1'

# take_lock exclusive|shared — dotup and the jsm unit can run this at the same time. A
# lock the caller holds comes in as SKILLS_LOCALIZE_LOCK_FD: locking a new open of the file
# would wait on the caller, and re-locking the inherited fd would let a waiter in between.
take_lock() {
  local flag=-x fd="${SKILLS_LOCALIZE_LOCK_FD:-}"
  if [ "$1" = exclusive ]; then
    mkdir -p "$STATE" || { note "ERROR: cannot create $STATE"; exit 1; }
  else
    [ -d "$STATE" ] || return 0               # nothing saved yet; a read must not create state
    flag=-s
  fi
  if [ -n "$fd" ]; then
    [[ "$fd" =~ ^[0-9]+$ ]] && [ /proc/self/fd/"$fd" -ef "$STATE/.lock" ] && return 0
    note "ERROR: SKILLS_LOCALIZE_LOCK_FD=$fd is not open on $STATE/.lock"; exit 1
  fi
  exec 9>>"$STATE/.lock" || { note "ERROR: cannot open $STATE/.lock"; exit 1; }
  flock "$flag" -w 120 9 || { note "ERROR: timed out waiting for $STATE/.lock"; exit 1; }
}

# state_owns <label> <root> — the saved state for this label belongs to this tree. A run
# with SKILLS_DIR pointed at a fixture but the default state dir would otherwise read the
# real skills as missing and drop their saved pristine copies.
state_owns() {
  local f="$STATE/$1/root"
  [ -f "$f" ] || return 0
  [ "$(cat "$f")" = "$2" ] && return 0
  note "ERROR: $STATE/$1 holds state for $(cat "$f"), not $2 — $1 layer skipped (set SKILLS_LOCALIZE_STATE)"
  errors=1; drift=1
  return 1
}

# A manifest path: relative, no `..` segment, no leading dash.
valid_rel() {
  case "$1" in ""|/*|-*|..|../*|*/..|*/../*) return 1 ;; esac
  return 0
}

# frontmatter_end <file> — the line number of the `---` closing a leading frontmatter.
frontmatter_end() {
  awk 'NR == 1 { if ($0 != "---") exit; next } $0 == "---" { print NR; exit }' "$1" 2>/dev/null
}

# note_insert <in> <out> <note> — the note as its own paragraph right after the frontmatter.
note_insert() {
  local n; n=$(frontmatter_end "$1"); [ -n "$n" ] || return 1
  [ "$(wc -l < "$1")" -ge "$n" ] || return 1          # closing line must end in a newline
  { head -n "$n" "$1"; printf '\n%s\n' "$3"; tail -n +"$((n + 1))" "$1"; } > "$2"
}

# note_strip <in> <out> — the exact inverse of note_insert; fails when no note is present.
note_strip() {
  local n l1 l2; n=$(frontmatter_end "$1"); [ -n "$n" ] || return 1
  [ "$(wc -l < "$1")" -ge "$((n + 2))" ] || return 1
  l1=$(sed -n "$((n + 1))p" "$1"); l2=$(sed -n "$((n + 2))p" "$1")
  [ -z "$l1" ] && [[ "$l2" == "$MARKER"* ]] || return 1
  { head -n "$n" "$1"; tail -n +"$((n + 3))" "$1"; } > "$2"
}

# note_line <label> — the validated one-line note for that tree.
note_line() {
  local f line=""; f=$(note_file "$1")
  [ -f "$f" ] || return 1
  IFS= read -r line < "$f" || [ -n "$line" ] || return 1
  [[ "$line" == "$MARKER"* ]] || return 1
  printf '%s' "$line"
}

# names_vocab <file> — the file names the uninstalled tool vocabulary. grep -c reads to
# the end, so pipefail never sees the first grep die of SIGPIPE.
names_vocab() { grep -vF -- "$MARKER" "$1" 2>/dev/null | grep -Eic -- "$VOCAB" >/dev/null; }

# root_rels <root> <skill> — one root's overlay files for a skill, relative to its dir,
# .base/ excluded. An empty root (no host patches) has none.
root_rels() {
  local dir="$1/$2"
  [ -n "$1" ] && [ -d "$dir" ] || return 0
  find "$dir" -path "$dir/.base" -prune -o -type f -printf '%P\n'
}

# overlay_rels <skill> — the skill's overlay: this repository's files plus the host's.
overlay_rels() { { root_rels "$PATCHES" "$1"; root_rels "$HOST_PATCHES" "$1"; } | LC_ALL=C sort -u; }

# has_patch <skill> — either root patches the skill.
has_patch() { [ -d "$PATCHES/$1" ] || { [ -n "$HOST_PATCHES" ] && [ -d "$HOST_PATCHES/$1" ]; }; }

# patch_root <skill> <rel> — the root whose copy of rel, and whose .base/rel, applies:
# this repository's whenever it carries the file, else the host's when it does.
patch_root() {
  if [ -n "$HOST_PATCHES" ] && [ ! -f "$PATCHES/$1/$2" ] && [ -f "$HOST_PATCHES/$1/$2" ]; then
    printf '%s' "$HOST_PATCHES"
  else
    printf '%s' "$PATCHES"
  fi
}

# same_file <a> <b> — both absent, or both files with the same bytes.
same_file() {
  { [ ! -e "$1" ] && [ ! -e "$2" ]; } || { [ -f "$1" ] && [ -f "$2" ] && cmp -s "$1" "$2"; }
}

# report_shadowed — a host file this repository also carries never applies. Name each
# one whose bytes or base differ from this repository's, once per run rather than once
# per tree; an identical copy is silent.
report_shadowed() {
  local d skill rel
  [ -n "$HOST_PATCHES" ] && [ -d "$HOST_PATCHES" ] || return 0
  for d in "$HOST_PATCHES"/*/; do
    skill=$(basename "$d")
    valid_skill_name "$skill" && [ -d "$PATCHES/$skill" ] || continue
    while IFS= read -r rel; do
      [ -n "$rel" ] && [ -f "$PATCHES/$skill/$rel" ] || continue
      same_file "$HOST_PATCHES/$skill/$rel" "$PATCHES/$skill/$rel" &&
        same_file "$HOST_PATCHES/$skill/.base/$rel" "$PATCHES/$skill/.base/$rel" && continue
      note "DRIFT: host patch $HOST_PATCHES/$skill/$rel differs from this repository's copy, which applies instead — delete the host copy, or move its change into this repository"
      drift=1
    done < <(root_rels "$HOST_PATCHES" "$skill" | LC_ALL=C sort)
  done
}

declare -A MH=() MK=() MP=() XK=() EK=() CONF=() CARRY=() LEG_SHA=() LEG_KIND=() LEG_SKILL=()
RELS=(); FOREIGN=(); DAMAGED=(); CONFLICT_LINES=(); LEGACY_HITS=(); NOTED=0; SUMS=0; STAGE_REL=""; W=""

# load_legacy — skills-legacy-overlays.txt into LEG_SHA/LEG_KIND keyed by skill/rel. A
# path may be listed once per old overlay version, so LEG_SHA holds every listed hash,
# space-separated. A missing file is an empty list.
load_legacy() {
  local sha kind path skill rel
  [ -f "$LEGACY" ] || return 0
  while read -r sha kind path _; do
    case "$sha" in ""|\#*) continue ;; esac
    skill="${path%%/*}"; rel="${path#*/}"
    if [[ ! "$sha" =~ ^[0-9a-f]{64}$ ]] || { [ "$kind" != swapped ] && [ "$kind" != added ]; } ||
       [ "$rel" = "$path" ] || ! valid_skill_name "$skill" || ! valid_rel "$rel" ||
       { [ -n "${LEG_KIND[$path]:-}" ] && [ "${LEG_KIND[$path]}" != "$kind" ]; }; then
      note "WARN: ignoring bad line in $LEGACY: $sha $kind $path"; continue
    fi
    LEG_SHA[$path]="${LEG_SHA[$path]:+${LEG_SHA[$path]} }$sha"; LEG_KIND[$path]=$kind; LEG_SKILL[$skill]=1
  done < "$LEGACY"
}

# legacy_copy <skill> <rel> <file> — the file holds bytes the pre-#2091 layer wrote there.
legacy_copy() {
  case " ${LEG_SHA[$1/$2]:-} " in *" $(sha_of "$3") "*) return 0 ;; esac
  return 1
}

# migrated <label> <skill> — apply has already layered this overlay skill in that tree, so
# the pre-#2091 copies are gone and bytes equal to an overlay, old or current, are
# upstream adopting it. Written by layer_skill; unapply and forget keep it.
migrated() { [ -e "$STATE/$1/migrated/$2" ]; }

# legacy_hits <label> <dir> <skill> — true when the installed skill still holds bytes the
# pre-#2091 layer wrote; LEGACY_HITS names those files. Such text is neither pristine nor
# ours to merge, so only a forced install clears it. A file the current overlay ships
# byte for byte is not a hit: compute_skill takes that overlay's .base as its pristine.
legacy_hits() {
  local label="$1" dir="$2" skill="$3" path rel live
  LEGACY_HITS=()
  [ -n "${LEG_SKILL[$skill]:-}" ] && ! migrated "$label" "$skill" || return 1
  while IFS= read -r path; do
    [ "${path%%/*}" = "$skill" ] || continue
    rel="${path#*/}"; live="$dir/$rel"
    [ -f "$live" ] && [ ! -L "$live" ] || continue
    legacy_copy "$skill" "$rel" "$live" || continue
    cmp -s "$live" "$(patch_root "$skill" "$rel")/$skill/$rel" && continue
    LEGACY_HITS+=("$rel")
  done < <(printf '%s\n' "${!LEG_SHA[@]}" | LC_ALL=C sort)
  [ "${#LEGACY_HITS[@]}" -gt 0 ]
}

legacy_drift() {
  note "DRIFT: $1 $2 still holds pre-#2091 overlay text (${LEGACY_HITS[*]}) — not layered until reinstalled: skills-localize.sh unapply $2; jsm install $2 --force; skills-localize.sh apply (the nightly does this when jsm next updates $2)"
  drift=1
}

load_manifest() {
  local f="$STATE/$1/manifest/$2" rel h k
  MH=(); MK=(); MP=(); SUMS=0
  [ -f "$f" ] || return 1
  while IFS=$'\t' read -r rel h k; do
    valid_rel "$rel" || { note "WARN: ignoring bad path '$rel' in $f"; continue; }
    MH[$rel]=$h; MK[$rel]=$k
  done < "$f"
  load_sums "$1" "$2"
  return 0
}

# load_sums <label> <skill> — each saved copy's own hash into MP. SUMS=0 when the saved
# state has no sums file: saved before #593, or rewritten by an older copy of this script,
# which replaces the whole pristine directory and so never leaves sums that do not match.
load_sums() {
  local f="$STATE/$1/pristine/$2/$SUMS_FILE" rel h
  [ -f "$f" ] || return 0
  SUMS=1
  while IFS=$'\t' read -r rel h; do
    case "$rel" in ""|\#*) continue ;; esac
    MP[$rel]=$h
  done < "$f"
}

# copy_damaged <rel> <copy> — the saved pristine copy of a file recorded as present is
# missing, or no longer holds the bytes apply saved. Without sums, only what a crash leaves
# and no layered file is can be told: a missing or empty copy, or one holding a NUL byte.
copy_damaged() {
  [ "${MK[$1]:-}" = file ] || return 1
  if [ "$SUMS" = 1 ]; then
    [ -f "$2" ] && [ -n "${MP[$1]:-}" ] && [ "${MP[$1]}" = "$(sha_of "$2")" ] && return 1
    return 0
  fi
  if [ -f "$2" ] && [ -s "$2" ]; then
    local kept
    kept=$(tr -d '\000' < "$2" | wc -c) && [ "$kept" -eq "$(wc -c < "$2")" ] && return 1
  fi
  return 0
}

damaged_error() {
  note "ERROR: the saved pristine copy of $1 $2/$3 is damaged or missing ($STATE/$1/pristine/$2/$3 is not the file apply saved) — $2 left alone. To recover: skills-localize.sh forget $2 && jsm install $2 --force && skills-localize.sh apply"
}

# live_parent <skilldir> <rel> — the nearest directory of rel that exists, to sync after a
# write or removal under it.
live_parent() {
  local d
  d=$(dirname "$1/$2")
  while [ ! -d "$d" ] && [ "$d" != "$1" ]; do d=$(dirname "$d"); done
  printf '%s\n' "$d"
}

# recorded_as <rel> <file> — the file is one of the outputs the manifest records for rel.
recorded_as() {
  [ -f "$2" ] || return 1
  case " ${MH[$1]:-} " in *" $(sha_of "$2") "*) return 0 ;; esac
  return 1
}

# compute_skill <label> <root> <skill> <note> — for every file the layer touches in this
# skill, work out its pristine copy (XK, files under $W/x), the merged copy before the
# note ($W/m) and the expected live copy (EK, $W/e). Pristine is:
#   recorded, live == what apply wrote   → the saved copy
#   recorded, live == the saved copy     → live (jsm put pristine back)
#   recorded, anything else              → foreign: edited by hand, the skill is left alone
#   unrecorded                           → live minus our note. Before the first apply in
#                                          this tree (migrated), a live file identical to
#                                          its overlay in bytes the legacy list names is a
#                                          pre-#2091 whole-file copy, whose pristine is the
#                                          overlay's base; any other match is upstream
#                                          adopting the overlay
# A recorded file whose saved copy is damaged (copy_damaged) is damaged whatever the live
# file holds: a live file equal to it cannot be shown to be pristine.
# Returns 3 when any saved copy is damaged (DAMAGED names them), else 2 when any file is
# foreign (FOREIGN names them), 1 when a working copy could not be written (STAGE_REL).
compute_skill() {
  local label="$1" root="$2" skill="$3" noteline="$4"
  local dir="$root/$skill" rel live copy o b c f pr
  XK=(); EK=(); CONF=(); RELS=(); FOREIGN=(); DAMAGED=(); NOTED=0; STAGE_REL=""
  W="$WORK/$label/$skill"; rm -rf "$W"
  mkdir -p "$W/x" "$W/m" "$W/e" || { STAGE_REL=.; return 1; }
  load_manifest "$label" "$skill"
  while IFS= read -r rel; do
    [ -n "$rel" ] && RELS+=("$rel")
  done < <({ overlay_rels "$skill"; printf '%s\n' "${!MH[@]}"; echo SKILL.md; } | LC_ALL=C sort -u)

  # Every copy into $W is checked: a missing merged copy reads as "remove the live file".
  for rel in "${RELS[@]}"; do
    pr=$(patch_root "$skill" "$rel")
    live="$dir/$rel"; copy="$STATE/$label/pristine/$skill/$rel"; o="$pr/$skill/$rel"
    mkdir -p "$(dirname "$W/x/$rel")" "$(dirname "$W/m/$rel")" "$(dirname "$W/e/$rel")" ||
      { STAGE_REL=$rel; return 1; }
    if [ -L "$live" ]; then
      XK[$rel]=foreign; FOREIGN+=("$rel")
    elif [ -n "${MH[$rel]:-}" ]; then
      if copy_damaged "$rel" "$copy"; then
        XK[$rel]=damaged; DAMAGED+=("$rel")
      elif recorded_as "$rel" "$live" && { [ "${MK[$rel]}" = absent ] || [ -f "$copy" ]; }; then
        if [ "${MK[$rel]}" = file ]; then cp "$copy" "$W/x/$rel" || { STAGE_REL=$rel; return 1; }; XK[$rel]="file"
        else XK[$rel]=absent; fi
      elif [ "${MK[$rel]}" = absent ] && [ ! -e "$live" ]; then
        XK[$rel]=absent
      elif [ "${MK[$rel]}" = file ] && [ -f "$live" ] && cmp -s "$live" "$copy"; then
        cp "$live" "$W/x/$rel" || { STAGE_REL=$rel; return 1; }; XK[$rel]="file"
      else
        XK[$rel]=foreign; FOREIGN+=("$rel")
      fi
    elif [ -f "$o" ] && [ -f "$live" ] && ! migrated "$label" "$skill" && cmp -s "$live" "$o" &&
         legacy_copy "$skill" "$rel" "$live"; then
      if [ -f "$pr/$skill/.base/$rel" ]; then
        cp "$pr/$skill/.base/$rel" "$W/x/$rel" || { STAGE_REL=$rel; return 1; }; XK[$rel]="file"
      else XK[$rel]=absent; fi
    elif [ -f "$live" ]; then
      { [ "$rel" = SKILL.md ] && note_strip "$live" "$W/x/$rel"; } || cp "$live" "$W/x/$rel" ||
        { STAGE_REL=$rel; return 1; }
      XK[$rel]="file"
    else
      XK[$rel]=absent
    fi
  done
  [ "${#DAMAGED[@]}" -eq 0 ] || return 3
  [ "${#FOREIGN[@]}" -eq 0 ] || return 2

  # The note goes on any skill whose pristine markdown names the vocabulary.
  if [ -n "$noteline" ] && [ "${XK[SKILL.md]}" = file ]; then
    while IFS= read -r -d '' f; do
      rel="${f#"$dir/"}"
      if [ -n "${XK[$rel]:-}" ]; then
        [ "${XK[$rel]}" = file ] && names_vocab "$W/x/$rel" && { NOTED=1; break; }
      else
        names_vocab "$f" && { NOTED=1; break; }
      fi
    done < <(find "$dir" -name node_modules -prune -o -type f -name '*.md' -print0)
  fi

  for rel in "${RELS[@]}"; do
    pr=$(patch_root "$skill" "$rel"); o="$pr/$skill/$rel"; b="$pr/$skill/.base/$rel"
    if [ -f "$o" ]; then
      cp "$o" "$W/m/$rel" || { STAGE_REL=$rel; return 1; }
      if [ "${XK[$rel]}" = absent ]; then
        [ -f "$b" ] && CONF[$rel]="upstream no longer ships this file"
      elif [ ! -f "$b" ]; then
        cmp -s "$W/x/$rel" "$o" || CONF[$rel]="upstream now ships this file"
      elif ! cmp -s "$W/x/$rel" "$b"; then
        # Plain -p exits with the conflict count; -p --ours resolves them to our side but
        # exits 0, so it cannot report them (probed 2026-10-29).
        git merge-file -p "$o" "$b" "$W/x/$rel" > /dev/null 2>&1; c=$?
        if [ "$c" -ge 128 ] || ! git merge-file -p --ours "$o" "$b" "$W/x/$rel" > "$W/m/$rel" 2>/dev/null; then
          note "WARN: could not merge $label $skill/$rel — kept our copy"
          cp "$o" "$W/m/$rel" || { STAGE_REL=$rel; return 1; }; c=1
        fi
        [ "$c" -eq 0 ] || CONF[$rel]="upstream changed lines the overlay also changes"
      fi
    elif [ "${XK[$rel]}" = file ]; then
      cp "$W/x/$rel" "$W/m/$rel" || { STAGE_REL=$rel; return 1; }
    fi
    if [ ! -f "$W/m/$rel" ]; then
      EK[$rel]=absent
    elif [ "$rel" = SKILL.md ] && [ "$NOTED" = 1 ]; then
      note_insert "$W/m/$rel" "$W/e/$rel" "$noteline" || {
        say "WARN: $label $skill/SKILL.md has no frontmatter — local-tooling note not added"
        cp "$W/m/$rel" "$W/e/$rel" || { STAGE_REL=$rel; return 1; }; }
      EK[$rel]="file"
    else
      cp "$W/m/$rel" "$W/e/$rel" || { STAGE_REL=$rel; return 1; }; EK[$rel]="file"
    fi
  done
  return 0
}

# owned <rel> — the expected copy differs from pristine, so the layer must record it.
owned() {
  [ "${EK[$1]}" = "${XK[$1]}" ] || return 0
  [ "${EK[$1]}" = file ] && ! cmp -s "$W/e/$1" "$W/x/$1"
}

# put_file <skilldir> <rel> <src|""> — make the live file a copy of src, or remove it.
put_file() {
  local dir="$1" rel="$2" src="$3" live="$1/$2" d
  if [ -n "$src" ]; then
    mkdir -p "$(dirname "$live")" && cp "$src" "$live"
  else
    rm -f "$live" || return 1
    d=$(dirname "$live")
    while [ "$d" != "$dir" ] && rmdir "$d" 2>/dev/null; do d=$(dirname "$d"); done
    return 0
  fi
}

# write_state <label> <root> <skill> [manifest] — install a manifest ($W/manifest by
# default) and its pristine copies from $W/x, with their sums; an empty manifest drops the
# skill's state. Everything new is on disk before the renames, and the renames before the
# caller goes on to write the live files this state guards. Returns 2 when the renames
# landed but could not be synced: the new state is in place, not known to be on disk.
write_state() {
  local label="$1" skill="$3" mf="${4:-$W/manifest}" sd="$STATE/$1" rel h k ps new
  local -a flush=()
  mkdir -p "$sd/manifest" "$sd/pristine" || return 1
  if [ ! -f "$sd/root" ]; then
    printf '%s\n' "$2" > "$sd/root" && durable "$sd/root" "$sd" || return 1
  fi
  if [ ! -s "$mf" ]; then
    rm -rf "${sd:?}/pristine/$skill" "$sd/manifest/$skill"; return 0
  fi
  new="$sd/pristine/.$skill.new"
  rm -rf "$new"; mkdir -p "$new" || return 1
  printf '%s\n' "$SUMS_HEADER" > "$new/$SUMS_FILE" || return 1
  while IFS=$'\t' read -r rel h k; do
    [ "$k" = file ] || continue
    mkdir -p "$(dirname "$new/$rel")" && cp "$W/x/$rel" "$new/$rel" && ps=$(sha_of "$new/$rel") &&
      printf '%s\t%s\n' "$rel" "$ps" >> "$new/$SUMS_FILE" || return 1
  done < "$mf"
  cp "$mf" "$sd/manifest/.$skill.new" || return 1
  mapfile -d '' flush < <(find "$new" -print0) || return 1
  durable "${flush[@]}" "$sd/manifest/.$skill.new" || return 1
  rm -rf "${sd:?}/pristine/$skill" &&
    mv "$new" "$sd/pristine/$skill" &&
    mv "$sd/manifest/.$skill.new" "$sd/manifest/$skill" || return 1
  durable "$sd/pristine" "$sd/manifest" || return 2
}

# record_sums <label> <skill> — sums for saved state that has none. The caller has just
# shown that the saved copies reproduce every live file, so they are taken as intact.
record_sums() {
  local p="$STATE/$1/pristine/$2" rel ps
  mkdir -p "$p" || return 1
  printf '%s\n' "$SUMS_HEADER" > "$p/$SUMS_FILE.new" || return 1
  while IFS= read -r rel; do
    [ -n "$rel" ] && [ "${MK[$rel]}" = file ] || continue
    ps=$(sha_of "$p/$rel") && printf '%s\t%s\n' "$rel" "$ps" >> "$p/$SUMS_FILE.new" || return 1
  done < <(printf '%s\n' "${!MK[@]}" | LC_ALL=C sort)
  durable "$p/$SUMS_FILE.new" && mv -f "$p/$SUMS_FILE.new" "$p/$SUMS_FILE" && durable "$p"
}

# manifest_differs <new> <saved> — saving <new> would change the saved state.
manifest_differs() { if [ -s "$1" ]; then ! cmp -s "$1" "$2"; else [ -e "$2" ]; fi; }

drop_state() {
  local label="$1" skill="$2"
  [ -e "$STATE/$label/manifest/$skill" ] || [ -e "$STATE/$label/pristine/$skill" ] || return 0
  if [ "$MODE" = check ]; then note "DRIFT: $label layer state for '$skill' is stale (run apply)"; drift=1; return 0; fi
  if [ "$DRY" = 1 ]; then note "would drop $label layer state: $skill"; return 0; fi
  rm -rf "${STATE:?}/$label/manifest/$skill" "$STATE/$label/pristine/$skill" && say "dropped $label layer state: $skill"
}

# codex_plugin_fork <label> <skill> — deploy_codex copies this skill from
# harnesses/codex/skills or a skill-plugins folder, so, like a skill-pack fork, it
# carries its own text. Layering it anyway never settles: deploy_codex copies the fork
# back over the layered SKILL.md on every apply.
codex_plugin_fork() {
  [ "$1" = codex ] && [ ! -d "$LOCAL/$2" ] && codex_wants "$2" && codex_source "$2" >/dev/null
}

# layer_skill <label> <root> <skill> <note> — apply, dry-run or check one skill.
layer_skill() {
  local label="$1" root="$2" skill="$3" noteline="$4" dir="$2/$3" rel live old stale=0
  local -a towrite=()
  valid_skill_name "$skill" || return 0
  if [ ! -d "$dir" ] || [ -L "$dir" ] || [ -f "$LOCAL/$skill/SKILL.md" ] || { [ -n "$STACK_SKILLS" ] && [ -f "$STACK_SKILLS/$skill/SKILL.md" ]; } || codex_plugin_fork "$label" "$skill"; then
    drop_state "$label" "$skill"; return 0
  fi
  if [ ! -e "$STATE/$label/manifest/$skill" ] && legacy_hits "$label" "$dir" "$skill"; then
    legacy_drift "$label" "$skill"; CARRY["$label $skill"]=1; return 0
  fi
  # Fast path: nothing recorded, no overlay, no note, no vocabulary.
  if ! has_patch "$skill" && [ ! -e "$STATE/$label/manifest/$skill" ] &&
     ! grep -qF -- "$MARKER" "$dir/SKILL.md" 2>/dev/null &&
     ! grep -rEiq --include='*.md' --exclude-dir=node_modules -- "$VOCAB" "$dir" 2>/dev/null; then
    return 0
  fi
  local crc=0
  compute_skill "$label" "$root" "$skill" "$noteline" || crc=$?
  if [ "$crc" -ne 0 ]; then
    if [ "$crc" = 1 ]; then
      note "ERROR: could not write the working copy of $label $skill/$STAGE_REL under $WORK — $skill left alone"
      errors=1
    fi
    for rel in "${DAMAGED[@]}"; do damaged_error "$label" "$skill" "$rel"; errors=1; done
    for rel in "${FOREIGN[@]}"; do
      note "DRIFT: $label $skill/$rel was edited after skills-localize wrote it — left alone. To discard the edit and take upstream: skills-localize.sh forget $skill && jsm install $skill --force && skills-localize.sh apply"
    done
    drift=1; CARRY["$label $skill"]=1; return 0
  fi

  # $W/manifest is the state once every write lands; $W/manifest.tx is the state while
  # they run: the same lines plus what the saved state records that they drop or change.
  local h oh
  local -a olds
  : > "$W/manifest"; : > "$W/manifest.tx"
  for rel in "${RELS[@]}"; do
    if owned "$rel"; then
      h=$(sha_of "$W/e/$rel")
      printf '%s\t%s\t%s\n' "$rel" "$h" "${XK[$rel]}" >> "$W/manifest"
      read -ra olds <<< "${MH[$rel]:-}"
      for oh in "${olds[@]}"; do case " $h " in *" $oh "*) ;; *) h="$h $oh" ;; esac; done
      printf '%s\t%s\t%s\n' "$rel" "$h" "${XK[$rel]}" >> "$W/manifest.tx"
    elif [ -n "${MH[$rel]:-}" ]; then
      printf '%s\t%s\t%s\n' "$rel" "${MH[$rel]}" "${MK[$rel]}" >> "$W/manifest.tx"
    fi
  done
  old="$STATE/$label/manifest/$skill"
  ! manifest_differs "$W/manifest" "$old" || stale=1
  for rel in "${RELS[@]}"; do
    live="$dir/$rel"
    if [ "${EK[$rel]}" = file ]; then [ -f "$live" ] && cmp -s "$live" "$W/e/$rel" && continue
    else [ -e "$live" ] || continue; fi
    towrite+=("$rel")
  done
  # State with no sums (saved before #593, or by an older copy of this script) gets them
  # once this run shows its copies reproduce every live file: nothing to write, no
  # conflict, nothing new to record. check stays quiet about it.
  local unsummed=0
  [ "$SUMS" = 1 ] || [ ! -e "$old" ] || [ "${#towrite[@]}" -gt 0 ] || [ "${#CONF[@]}" -gt 0 ] ||
    [ "$stale" = 1 ] || unsummed=1

  if [ "$MODE" = check ]; then
    for rel in "${towrite[@]}"; do note "DRIFT: $label $skill/$rel is not the localized copy (run apply)"; drift=1; done
    [ "${#towrite[@]}" -gt 0 ] || [ "$stale" = 0 ] || { note "DRIFT: $label layer state for '$skill' is not recorded (run apply)"; drift=1; }
    return 0
  fi
  for rel in "${!CONF[@]}"; do
    say "conflict ($label): $skill/$rel — ${CONF[$rel]}; kept our side"
    [ "$DRY" = 1 ] || CONFLICT_LINES+=("$label $skill/$rel")
  done
  if [ "$DRY" = 1 ]; then
    for rel in "${towrite[@]}"; do note "would localize ($label): $skill/$rel"; done
    [ "$stale" = 0 ] || note "would record $label layer state: $skill"
    [ "$unsummed" = 0 ] || note "would record $label pristine sums: $skill"
    return 0
  fi
  if [ "$unsummed" = 1 ]; then
    if record_sums "$label" "$skill"; then say "recorded $label pristine sums: $skill"
    else note "ERROR: could not record $label pristine sums for '$skill'"; errors=1; fi
  fi
  # The transitional state goes first, so every file stays recognisable whichever writes
  # land: a new pristine copy is saved before the file it guards changes, and an old hash
  # or pristine copy stays until its file is written. Only once every write has landed
  # does the state become $W/manifest; otherwise a later run would take layered text it
  # no longer recognises as pristine, or as a hand edit.
  local wrc=0
  if manifest_differs "$W/manifest.tx" "$old"; then
    write_state "$label" "$root" "$skill" "$W/manifest.tx" || wrc=$?
    case "$wrc" in
      0) ;;
      2) note "ERROR: saved $label layer state for '$skill' but could not sync it — its files left unchanged"; errors=1; return 0 ;;
      *) note "ERROR: could not save $label layer state for '$skill' — left unchanged"; errors=1; return 0 ;;
    esac
  fi
  local src verb failed=0
  local -a flush=() written=()
  for rel in "${towrite[@]}"; do
    if [ "${EK[$rel]}" = absent ]; then src=""; verb="removed"
    elif owned "$rel"; then src="$W/e/$rel"; verb="localized"
    else src="$W/e/$rel"; verb="restored"; fi
    if put_file "$dir" "$rel" "$src"; then
      say "$verb ($label): $skill/$rel"
      [ -z "$src" ] || flush+=("$dir/$rel")
      written+=("$rel")
    else note "ERROR: could not write $label $skill/$rel"; errors=1; failed=1; fi
  done
  # Each parent is looked up once every file is written: removing a directory's last
  # file removes the directory, so a parent found after an earlier file may be gone.
  for rel in "${written[@]}"; do flush+=("$(live_parent "$dir" "$rel")"); done
  # The final manifest forgets the old text, so the new text must be on disk first.
  if [ "$failed" = 0 ] && [ "${#flush[@]}" -gt 0 ] && ! durable "${flush[@]}"; then
    note "ERROR: could not sync the files written for $label $skill"; errors=1; failed=1
  fi
  if manifest_differs "$W/manifest" "$old"; then
    if [ "$failed" = 1 ]; then note "ERROR: kept $label layer state for '$skill' until its files are restored"
    else
      wrc=0; write_state "$label" "$root" "$skill" || wrc=$?
      case "$wrc" in
        0) ;;
        2) note "ERROR: updated $label layer state for '$skill' but could not sync it"; errors=1 ;;
        *) note "ERROR: could not update $label layer state for '$skill'"; errors=1 ;;
      esac
    fi
  fi
  # This tree has now been layered once, so its pre-#2091 copies are behind it.
  if has_patch "$skill" && ! migrated "$label" "$skill"; then
    { mkdir -p "$STATE/$label/migrated" && : > "$STATE/$label/migrated/$skill" &&
        durable "$STATE/$label/migrated/$skill" "$STATE/$label/migrated"; } ||
      { note "ERROR: could not record $label $skill as migrated"; errors=1; }
  fi
}

apply_layer() {
  local label root noteline skill line
  for label in "${LABELS[@]}"; do
    root=$(tree_root "$label")
    [ -d "$root" ] || continue
    state_owns "$label" "$root" || { CARRY[$label]=1; continue; }
    if ! noteline=$(note_line "$label"); then
      note "ERROR: $(note_file "$label") is missing or does not start with '$MARKER' — $label layer skipped"
      errors=1; drift=1; CARRY[$label]=1; continue
    fi
    while IFS= read -r skill; do
      layer_skill "$label" "$root" "$skill" "$noteline"
    done < <({ find "$root" -mindepth 1 -maxdepth 1 ! -name '.*' -printf '%f\n'
               [ -d "$STATE/$label/manifest" ] && find "$STATE/$label/manifest" -mindepth 1 -maxdepth 1 ! -name '.*' -printf '%f\n'
             } | LC_ALL=C sort -u)
  done
  if [ "$MODE" = apply ] && [ "$DRY" = 0 ]; then
    # A skill or tree this run skipped keeps its conflicts from the last run.
    if [ -f "$STATE/conflicts" ]; then
      while IFS= read -r line; do
        [[ $line =~ ^(claude|codex|agents)\ ([^/[:space:]]+)/ ]] || continue
        [ -n "${CARRY[${BASH_REMATCH[1]}]:-}" ] ||
          [ -n "${CARRY["${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"]:-}" ] || continue
        CONFLICT_LINES+=("$line")
      done < "$STATE/conflicts"
    fi
    { [ "${#CONFLICT_LINES[@]}" -eq 0 ] || printf '%s\n' "${CONFLICT_LINES[@]}" | LC_ALL=C sort -u; } > "$STATE/.conflicts.new" &&
      mv "$STATE/.conflicts.new" "$STATE/conflicts"
  fi
}

# unapply_cmd <skill>... — pristine files back in every tree, all or nothing per skill.
unapply_cmd() {
  local skill label root dir rel live copy rc=0 foreign unrec mismatch damaged
  local -a restored=() touched=()
  for skill in "$@"; do
    valid_skill_name "$skill" || { reject_name "$skill" "unapply"; [ "$rc" -ge 2 ] || rc=2; continue; }
    foreign=0; unrec=0; mismatch=0; damaged=0
    # Pass 1: classify every recorded file in every tree and change nothing.
    for label in "${LABELS[@]}"; do
      root=$(tree_root "$label"); dir="$root/$skill"
      state_owns "$label" "$root" || { mismatch=1; continue; }
      if load_manifest "$label" "$skill"; then
        { [ -d "$dir" ] && [ ! -L "$dir" ]; } || continue
        for rel in "${!MH[@]}"; do
          live="$dir/$rel"; copy="$STATE/$label/pristine/$skill/$rel"
          if copy_damaged "$rel" "$copy"; then
            note "damaged: the saved pristine copy of $label $skill/$rel is not the file apply saved; not restoring it"
            damaged=1
          elif [ ! -L "$live" ] && recorded_as "$rel" "$live" &&
             { [ "${MK[$rel]}" = absent ] || [ -f "$copy" ]; }; then :
          elif [ "${MK[$rel]}" = absent ] && [ ! -e "$live" ]; then :
          elif [ "${MK[$rel]}" = file ] && [ -f "$live" ] && [ ! -L "$live" ] && cmp -s "$live" "$copy"; then :
          else note "hand-edited $label $skill/$rel"; foreign=1; fi
        done
      elif [ -d "$dir" ] && [ ! -L "$dir" ] && legacy_hits "$label" "$dir" "$skill"; then
        note "legacy: $label $skill still holds pre-#2091 overlay text (${LEGACY_HITS[*]}); only jsm install $skill --force replaces it"
        unrec=1
      elif [ -d "$dir" ] && [ ! -L "$dir" ] && has_patch "$skill"; then
        note "unrecorded: $label $skill has an overlay but no saved pristine copy; only jsm install $skill --force restores it"
        unrec=1
      fi
    done
    # A damaged saved copy is no pristine to restore: change nothing (#593). It outranks a
    # hand edit, as in apply, and the same recovery clears both.
    if [ "$damaged" = 1 ]; then rc=5; continue; fi
    if [ "$foreign" = 1 ]; then [ "$rc" -ge 4 ] || rc=4; continue; fi
    # State saved for another tree is a setup error, not a hand edit: change nothing.
    if [ "$mismatch" = 1 ]; then [ "$rc" -ge 1 ] || rc=1; continue; fi
    # Pass 2: restore. Nothing changed since pass 1 (we hold the lock).
    for label in "${LABELS[@]}"; do
      root=$(tree_root "$label"); dir="$root/$skill"
      if load_manifest "$label" "$skill"; then
        if [ -d "$dir" ] && [ ! -L "$dir" ]; then
          restored=() touched=()
          for rel in "${!MH[@]}"; do
            live="$dir/$rel"; copy="$STATE/$label/pristine/$skill/$rel"
            recorded_as "$rel" "$live" || continue
            if [ "${MK[$rel]}" = file ]; then put_file "$dir" "$rel" "$copy" && restored+=("$live"); else put_file "$dir" "$rel" ""; fi ||
              { note "ERROR: could not restore $label $skill/$rel"; errors=1; [ "$rc" -ge 1 ] || rc=1; continue 3; }
            touched+=("$rel")
            say "unapplied ($label): $skill/$rel"
          done
          # Parents are looked up once every file is back, as in apply: removing a
          # directory's last file removes the directory.
          for rel in "${touched[@]}"; do restored+=("$(live_parent "$dir" "$rel")"); done
          # The saved state is the only record of what these files held: they go to disk
          # before it is dropped.
          [ "${#restored[@]}" -eq 0 ] || durable "${restored[@]}" ||
            { note "ERROR: could not sync the restored files of $label $skill — its layer state kept"; errors=1; [ "$rc" -ge 1 ] || rc=1; continue 2; }
        fi
        rm -rf "${STATE:?}/$label/manifest/$skill" "$STATE/$label/pristine/$skill"
      elif [ -d "$dir" ] && [ ! -L "$dir" ] && legacy_hits "$label" "$dir" "$skill"; then
        # Files the old layer added are not upstream's: take them away before the forced
        # install, which may leave files it does not ship in place.
        for rel in "${LEGACY_HITS[@]}"; do
          [ "${LEG_KIND[$skill/$rel]}" = added ] || continue
          put_file "$dir" "$rel" "" ||
            { note "ERROR: could not remove $label $skill/$rel"; errors=1; [ "$rc" -ge 1 ] || rc=1; continue 3; }
          say "unapplied ($label): $skill/$rel (pre-#2091 file removed)"
        done
      elif [ -d "$dir" ] && [ ! -L "$dir" ] && ! has_patch "$skill" && [ -f "$dir/SKILL.md" ] &&
           note_strip "$dir/SKILL.md" "$WORK/strip"; then
        # A note with no saved state (state lost): strip it, the inverse of note_insert.
        cp "$WORK/strip" "$dir/SKILL.md" && say "unapplied ($label): $skill/SKILL.md (note stripped)"
      fi
    done
    [ "$unrec" = 0 ] || [ "$rc" -ge 3 ] || rc=3
  done
  return "$rc"
}

forget_cmd() {
  local skill label rc=0
  for skill in "$@"; do
    valid_skill_name "$skill" || { reject_name "$skill" "forget"; rc=2; continue; }
    for label in "${LABELS[@]}"; do
      [ -e "$STATE/$label/manifest/$skill" ] || [ -e "$STATE/$label/pristine/$skill" ] || continue
      rm -rf "${STATE:?}/$label/manifest/$skill" "$STATE/$label/pristine/$skill" && say "forgot $label layer state: $skill"
    done
  done
  return "$rc"
}

# rebase_cmd <skill> <version> — run from a worktree; rewrites skills-patches/<skill>,
# and the host's files for the skill in place: the worktree guard covers only this
# repository's.
rebase_cmd() {
  local skill="$1" version="${2#v}" rel noteline="" lbl pr host=0
  case "$HERE" in
    */.claude/worktrees/*) ;;
    *) note "ERROR: rebase rewrites skills-patches/$skill — run a worktree's copy of this script (this one is $HERE)"; return 2 ;;
  esac
  valid_skill_name "$skill" || { reject_name "$skill" "rebase"; return 2; }
  [[ "$version" =~ ^[0-9]+$ ]] || { note "ERROR: version must be the jsm version number, e.g. 12"; return 2; }
  has_patch "$skill" || { note "ERROR: no overlay at $PATCHES/$skill${HOST_PATCHES:+ or $HOST_PATCHES/$skill}"; return 2; }
  [ -d "$SKILLS/$skill" ] || { note "ERROR: $skill is not installed in $SKILLS"; return 2; }
  lbl=claude; state_owns "$lbl" "$SKILLS" || return 2
  if [ ! -e "$STATE/$lbl/manifest/$skill" ] && legacy_hits "$lbl" "$SKILLS/$skill" "$skill"; then
    note "ERROR: $skill still holds pre-#2091 overlay text (${LEGACY_HITS[*]}), which is not upstream's — reinstall it first: skills-localize.sh unapply $skill; jsm install $skill --force"
    return 4
  fi
  noteline=$(note_line claude) || noteline=""
  local crc=0
  compute_skill claude "$SKILLS" "$skill" "$noteline" || crc=$?
  case "$crc" in
    0) ;;
    1) note "ERROR: could not write the working copy of $skill/$STAGE_REL under $WORK"; return 1 ;;
    3) for rel in "${DAMAGED[@]}"; do damaged_error claude "$skill" "$rel"; done; return 5 ;;
    *) note "ERROR: hand-edited files in $skill: ${FOREIGN[*]} — resolve them first"; return 4 ;;
  esac
  while IFS= read -r rel; do
    [ -n "$rel" ] || continue
    pr=$(patch_root "$skill" "$rel")
    [ "$pr" = "$PATCHES" ] || host=1
    if [ "${XK[$rel]}" = file ]; then
      mkdir -p "$(dirname "$pr/$skill/.base/$rel")" && cp "$W/x/$rel" "$pr/$skill/.base/$rel"
    else
      rm -f "$pr/$skill/.base/$rel"
    fi
    cp "$W/m/$rel" "$pr/$skill/$rel"
    [ -z "${CONF[$rel]:-}" ] || note "kept our side in $skill/$rel (${CONF[$rel]}) — review the diff"
  done < <(overlay_rels "$skill")
  for pr in "$PATCHES" ${HOST_PATCHES:+"$HOST_PATCHES"}; do
    [ -d "$pr/$skill" ] || continue
    mkdir -p "$pr/$skill/.base" && printf '%s\n' "$version" > "$pr/$skill/.base/VERSION"
  done
  [ "$host" = 0 ] || say "rewrote the host's patch for $skill in place at $HOST_PATCHES/$skill — it is outside this repository, so review it there"
  say "rebased $skill onto v$version — review git diff, then commit"
}

# audit_compare <src-file> <dst-file> -> same | DIFFERS | missing
audit_compare() {
  local src="$1" dst="$2"
  [ -e "$dst" ] || { echo "missing"; return 0; }
  if cmp -s "$src" "$dst"; then echo "same"; else echo "DIFFERS"; fi
}

# codex_wants <name> -> true if codex-skills.txt allowlists this skill for the Codex tree
codex_wants() {
  local name="$1" line entry file
  for file in "$CODEX_LIST" "$CODEX_HOST_LIST"; do
  [ -f "$file" ] || continue
  while IFS= read -r line || [ -n "$line" ]; do
    entry="${line%%#*}"; entry="${entry//[[:space:]]/}"
    [ "$entry" = "$name" ] && return 0
  done < "$file"
  done
  return 1
}

# audit(): read-only report — never deploys, never writes. Compares every file under
# plugins/hov-stack/skills/ against its deployed copy in both trees (claude always; codex only when
# codex-skills.txt allowlists the skill, else the column reads n/a rather than
# "missing", since that skill was never meant to reach Codex).
audit() {
  [ -d "$LOCAL" ] || { note "audit: $LOCAL absent — nothing to audit"; return 0; }
  note "name | sha256 | deployed-claude | deployed-codex"
  local d name src rel sha claude_status codex_status wants_codex
  for d in "$LOCAL"/*/; do
    [ -d "$d" ] || continue
    name=$(basename "$d")
    [ -n "$name" ] || continue
    [ -f "$d/SKILL.md" ] || { note "WARN: plugins/hov-stack/skills/$name has no SKILL.md — skipped"; continue; }
    wants_codex=1; codex_wants "$name" || wants_codex=0
    while IFS= read -r -d '' src; do
      rel="${src#"$d"}"
      sha=$(sha256sum "$src" | awk '{print $1}')
      claude_status=$(audit_compare "$src" "$SKILLS/$name/$rel")
      if [ "$wants_codex" = 1 ]; then
        codex_status=$(audit_compare "$src" "$CODEX_SKILLS/$name/$rel")
      else
        codex_status="n/a"
      fi
      note "$name/$rel | $sha | $claude_status | $codex_status"
    done < <(find "$d" -name node_modules -type d -prune -o -type f -print0 | sort -z)
  done
}

# print_sources(): every input apply reads, resolved through symlinks, one per line; an
# input that does not exist is left out. wt-done.sh runs apply after activating a
# checkout that holds one, so an input missing here deploys only at the 03:00 run.
print_sources() {
  local p
  for p in "$HERE" "$LOCAL" ${STACK_SKILLS:+"$STACK_SKILLS"} "$CODEX_ONLY" "$PATCHES" "$NOTE_CLAUDE" "$NOTE_CODEX" "$CODEX_LIST" \
    "$LEGACY" "$RETIRED" ${OVERLAY:+"$OVERLAY"} ${HOST_PATCHES:+"$HOST_PATCHES"} \
    ${OVERLAY:+"$OVERLAY/skills-overlays"} ${OVERLAY:+"$OVERLAY/skills-manifest.toml"} ${OVERLAY:+"$OVERLAY/tooling-map.toml"} \
    "$HERE/tools/hov-skills/tooling-map.toml" "$HERE/tools/hov-skills/skills-manifest.toml" \
    ${CODEX_HOST_LIST:+"$CODEX_HOST_LIST"} ${RETIRED_HOST_LIST:+"$RETIRED_HOST_LIST"} \
    ${PLUGIN_LIST:+"$PLUGIN_LIST"} ${PLUGIN_FOLDERS[@]+"${PLUGIN_FOLDERS[@]}"}; do
    [ -e "$p" ] && readlink -f -- "$p"
  done
  return 0
}

# Detect when this host has migrated to the immutable-upstream hov-skills
# compiler (StartupBros-com/hov-stack#1394). Hermetic tests that override
# SKILLS_*_DIR/SKILLS_PATCHES_DIR/SKILLS_LOCALIZE_STATE stay on the legacy
# engine unless they explicitly invoke hov-skills directly.
hov_skills_active() {
  [ "${SKILLS_LOCALIZE_LEGACY:-0}" = 1 ] && return 1
  [ -n "${SKILLS_CLAUDE_DIR+x}" ] && return 1
  [ -n "${SKILLS_CODEX_DIR+x}" ] && return 1
  [ -n "${SKILLS_AGENTS_DIR+x}" ] && return 1
  [ -n "${SKILLS_PATCHES_DIR+x}" ] && return 1
  [ -n "${SKILLS_LOCALIZE_STATE+x}" ] && return 1
  local hs_bin="${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}"
  local up_dir="${HOV_SKILLS_JSM_UPSTREAM:-$HOME/.local/share/jsm-upstream/skills}"
  [ -x "$hs_bin" ] && [ -d "$up_dir" ] && [ -x "$HERE/scripts/hov-skills-run.sh" ]
}

case "$MODE" in
  audit)   audit; exit 0 ;;
  sources) print_sources; exit 0 ;;
  unapply)
    take_lock exclusive
    WORK=$(mktemp -d) || { note "ERROR: mktemp failed"; exit 1; }
    load_legacy
    unapply_cmd "$@"; exit $? ;;
  forget)  take_lock exclusive; forget_cmd "$@"; exit $? ;;
  rebase)
    take_lock shared
    WORK=$(mktemp -d) || { note "ERROR: mktemp failed"; exit 1; }
    load_legacy
    rebase_cmd "$1" "$2"; exit $? ;;
esac

if [ "$MODE" = check ] || [ "$DRY" = 1 ]; then take_lock shared; else take_lock exclusive; fi
WORK=$(mktemp -d) || { note "ERROR: mktemp failed"; exit 1; }
load_legacy
say "skills-localize: $MODE  (skills=$SKILLS, codex=$CODEX_SKILLS, agents=$AGENTS_SKILLS)"
enforce_retired "$RETIRED" retired-skills.txt
enforce_retired "$RETIRED_HOST_LIST" "$RETIRED_HOST_LIST"
# Reap BEFORE deploying, so a run converges in one pass. sync_fork skips any entry that
# is a symlink — including a DANGLING one — so a fork whose symlink target vanished
# (the documented `./setup` from a temp worktree trap) would otherwise stay
# broken until a second run: reap frees the name, and only then can deploy refill it.
reap_broken_links "$SKILLS" "claude-skills"
reap_broken_links "$CODEX_SKILLS" "codex-skills"
deploy_forks
report_shadowed
if hov_skills_active; then
  hs_rc=0
  if [ "$MODE" = check ]; then
    hs_out=$(HOV_STACK_REPO="$HERE" "$HERE/scripts/hov-skills-run.sh" check 2>&1) || hs_rc=$?
    if [ "$hs_rc" -ne 0 ]; then
      # Strip leading indent on DRIFT:/ANCHOR ERROR: so callers grepping ^(DRIFT|ERROR): see them.
      printf '%s\n' "$hs_out" | sed -E 's/^[[:space:]]+(DRIFT:)/\1/; s/^[[:space:]]+(ANCHOR ERROR:)/ERROR: \1/'
      drift=1
    fi
  elif [ "$DRY" = 1 ]; then
    hs_out=$(HOV_STACK_REPO="$HERE" "$HERE/scripts/hov-skills-run.sh" compile --dry-run 2>&1) || hs_rc=$?
    printf '%s\n' "$hs_out" | sed -E 's/^[[:space:]]+(ANCHOR ERROR:)/ERROR: \1/; s/^[[:space:]]+(COLLISION:)/WARN: \1/; s/^[[:space:]]+MERGE CONFLICT \(kept ours\): /conflict (hov-skills): /'
    [ "$hs_rc" -eq 0 ] || errors=1
  else
    hs_out=$(HOV_STACK_REPO="$HERE" "$HERE/scripts/hov-skills-run.sh" compile 2>&1) || hs_rc=$?
    printf '%s\n' "$hs_out" | sed -E 's/^[[:space:]]+(ANCHOR ERROR:)/ERROR: \1/; s/^[[:space:]]+(COLLISION:)/WARN: \1/; s/^[[:space:]]+MERGE CONFLICT \(kept ours\): /conflict (hov-skills): /'
    [ "$hs_rc" -eq 0 ] || errors=1
  fi
  deploy_codex
  check_codex_unowned
else
  apply_layer
  deploy_codex
  check_unowned
fi
if [ "$MODE" = check ]; then
  [ "$drift" -eq 0 ] && echo "skills policy in sync" || true
  exit "$drift"
fi
[ "$errors" -eq 0 ] || { echo "skills-localize: completed WITH ERRORS" >&2; exit 1; }
say "skills-localize: done"
