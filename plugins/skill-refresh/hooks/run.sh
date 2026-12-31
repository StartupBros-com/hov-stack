#!/bin/sh
# run.sh start | load | watch: starts the check in plugin.js, and only when there is something to check.
#
# `watch` runs after every step and at every prompt. It compares file times here in the shell, so an ordinary step
# starts no Node. This is due() in skill-refresh.js, and hov-stack's hooks/bin/node-hook makes the same comparison;
# hooks/tests/skill-watch.test.js runs on both. Whatever goes wrong, the step goes on and nothing is printed.
input=$(tr '\0' '\1' 2>/dev/null && echo x) || exit 0
input=${input%x}

if [ "$1" = watch ]; then
  id=$(printf '%.400s' "$input") # the id comes first; dash takes 0.5 s to cut a 20 KB string
  case $id in *'"session_id":"'*) ;; *) id= ;; esac
  id=${id#*'"session_id":"'}
  id=${id%%'"'*}
  seen=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/run/skill-watch/$id
  case $input in
    *'"agent_id":"'* | *'"tool_name":"Skill"'*) exit 0 ;;
    *'"prompt":"/'* | *'"prompt":" '* | *'"prompt":"\n'*) ;; # may load a skill
    *)
      case $id in
        '' | *[!A-Za-z0-9_-]*) ;;
        *)
          if [ -f "$seen.files" ] && [ ! -e "$seen.new" ]; then
            due=
            # shellcheck disable=SC2094 # both only read
            while IFS= read -r file; do
              [ -n "$file" ] && [ "$file" -nt "$seen.files" ] && due=1
            done <"$seen.files"
            [ -n "$due" ] || exit 0
          fi
          ;;
      esac
      ;;
  esac
fi

# The first Node on PATH that is not a version manager's shim (slow) or a Windows program seen from WSL.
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

# That Node may be too old (plugin.js then exits 3) or broken. The one that the shell itself would run may be better.
other=$(command -v node)
for node in "$node" "$other"; do
  [ -n "$node" ] || continue
  printf '%s' "$input" | "$node" "${0%/*}/plugin.js" "$1" 2>/dev/null && exit 0
done
[ "$1" != start ] ||
  echo '{"systemMessage": "The skill-refresh plugin needs Node.js 18 or later and found none, so open chats will not hear when you edit a skill."}'
exit 0
