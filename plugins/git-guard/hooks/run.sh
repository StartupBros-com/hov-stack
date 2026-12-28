#!/bin/sh
# Starts the guard for commands it can have an opinion on, and gets out of the way for
# the rest. `core.` catches `"$G" -c core.hooksPath=...`, where git is not spelled out.
input=$(cat)
case ${input#*'"tool_input"'} in
  *git* | *[cC][oO][rR][eE].*) ;;
  *gh*) [ "${ALLOW_AI_TRAILER:-}" = 0 ] || exit 0 ;;
  *) exit 0 ;;
esac

# Skip version-manager shims (slow, and they can refuse in an untrusted folder)
# and Windows programs seen from WSL.
node=
set -f
old_ifs=$IFS
IFS=:
for dir in $PATH; do
  case $dir in
    '' | /mnt/* | */mise/shims | */mise/shims/ | */.asdf/shims | */.asdf/shims/ | */asdf/shims | */asdf/shims/) continue ;;
  esac
  if [ -f "$dir/node" ] && [ -x "$dir/node" ]; then
    node=$dir/node
    break
  fi
done
IFS=$old_ifs
set +f
[ -n "$node" ] || node=$(command -v node) || {
  echo "git-guard needs Node.js to check this command, and found none on PATH. Tell the user to install Node.js 18 or later, or to open /plugin in Claude Code and disable git-guard under Installed." >&2
  exit 2
}
printf '%s' "$input" | "$node" "${0%/*}/plugin.js" && exit 0

# That Node may be an old system one behind a shim: try the one the shell would run.
other=$(command -v node) && [ "$other" != "$node" ] || exit 1
printf '%s' "$input" | "$other" "${0%/*}/plugin.js"
