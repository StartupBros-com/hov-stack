#!/usr/bin/env bash
# Hermetic tests for scripts/install-hov-guard-rm.sh (issue #1594). A fake `go` stands in
# for the compiler: it copies the source file to the output path, so "the build changed"
# is "the source changed" and nothing is compiled.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT="$REPO/scripts/install-hov-guard-rm.sh"

TMP=$(mktemp -d) || exit 1
trap 'rm -rf "${TMP:?}"' EXIT

pass=0
fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
chk() {
  local label=$1 want=$2 got=$3
  if [ "$want" = "$got" ]; then ok; else bad "$label: want '$want', got '$got'"; fi
}
has() {
  local label=$1 text=$2 needle=$3
  case "$text" in
    *"$needle"*) ok ;;
    *) bad "$label: missing '$needle' in '$text'" ;;
  esac
}

# The checkout has the card, and what go keeps of the version that it names has the sources.
FAKE_REPO="$TMP/repo"
card() { # <version> [url]
  mkdir -p "$FAKE_REPO/.claude-plugin"
  printf '{"plugins":[{"name":"other"},{"name":"hov-guard","source":{"url":"%s"},"metadata":{"version":"%s"}}]}\n' \
    "${2:-https://github.com/StartupBros-com/hov-guard.git}" "$1" >"$FAKE_REPO/.claude-plugin/marketplace.json"
}
card 1.2.3
KEPT="$TMP/kept/hov-guard@v1.2.3"
SRC="$KEPT/cmd/hov-rm"
mkdir -p "$SRC" "$KEPT/cmd/hov-git" "$KEPT/cmd/hov-guard"
echo 'v1' >"$SRC/main.go"
echo 'g1' >"$KEPT/cmd/hov-git/main.go"
echo 'd1' >"$KEPT/cmd/hov-guard/main.go"
cat >"$KEPT/cmd/hov-guard/cloud.go" <<'EOF'
var other = map[string]bool{"make": true}

var cloudTools = map[string]bool{
	"hcloud": true, "terraform": true, "tofu": true, "pulumi": true,
	"aws": true, "gcloud": true, "gsutil": true, "az": true, "doctl": true,
	"kubectl": true, "helm": true, "eksctl": true,
	"fly": true, "flyctl": true, "heroku": true, "vercel": true,
}
EOF

CALLS="$TMP/go.calls"
: >"$CALLS"
FAKE_GO="$TMP/fake-go"
cat >"$FAKE_GO" <<EOF
#!/usr/bin/env bash
set -euo pipefail
if [ "\$1 \$2" = "mod download" ]; then
  echo "\$*" >>"$CALLS.mod"
  [ "\${GO_TEST:-ok}" != offline ] || { printf '{"Error": "no network here"}\n'; exit 1; }
  printf '{"Path": "github.com/StartupBros-com/hov-guard", "Dir": "%s"}\n' "$TMP/kept/hov-guard@\${4##*@}"
  exit 0
fi
echo "cgo=\${CGO_ENABLED:-unset} cwd=\$PWD \$*" >>"$CALLS"
echo "root=\${GOROOT-unset} flags=\${GOFLAGS-unset} goos=\${GOOS-unset} goarch=\${GOARCH-unset} exp=[\${GOEXPERIMENT-unset}] amd64=\${GOAMD64-unset}" >>"$CALLS.env"
[ "\${GO_TEST:-ok}" != broken ] || { echo 'fake go: build failed' >&2; exit 1; }
out="" pkg=""
while [ \$# -gt 0 ]; do
  if [ "\$1" = "-o" ]; then out=\$2; shift; fi
  pkg=\$1
  shift
done
[ "\${GO_TEST:-ok}" != no-git ] || [ "\$pkg" != ./cmd/hov-git ] || { echo 'fake go: the git stand-in did not build' >&2; exit 1; }
[ "\${GO_TEST:-ok}" != no-check ] || [ "\$pkg" != ./cmd/hov-guard ] || { echo 'fake go: the command check did not build' >&2; exit 1; }
cat "\$pkg/main.go" >"\$out"
EOF
chmod +x "$FAKE_GO"

DEST="$TMP/lib/bin"
DECIDE="$TMP/lib/decide"
run() { bash "$SCRIPT" --repo "$FAKE_REPO" --go "$FAKE_GO" "$@" 2>&1; }
# What is in a stand-in folder, the links to cloud tools of this machine's own aside.
listed() { ls -A "$1" | grep -vxE 'hcloud|terraform|tofu|pulumi|aws|gcloud|gsutil|az|doctl|kubectl|helm|eksctl|fly|flyctl|heroku|vercel'; }

rc=0; out=$(run --check --dir "$DEST") || rc=$?
chk 'check before install exits 1' 1 "$rc"
has 'check before install says missing' "$out" "hov-guard rm: MISSING ($DEST/rm)"
has 'check before install says the command check is missing' "$out" "hov-guard decide: MISSING ($DECIDE)"
[ ! -e "$DEST" ] && ok || bad 'check created the folder'
[ ! -e "$DECIDE" ] && ok || bad 'check installed the command check'

rc=0; out=$(run --dir "$DEST") || rc=$?
chk 'install exits 0' 0 "$rc"
has 'install reports the file' "$out" "hov-guard rm: installed ($DEST/rm)"
has 'install reports the command check' "$out" "hov-guard decide: installed ($DECIDE)"
chk 'installed file holds the build' 'v1' "$(cat "$DEST/rm")"
chk 'the command check holds its own build' 'd1' "$(cat "$DECIDE")"
has 'install reports the git stand-in' "$out" "hov-guard git: installed ($DEST/git)"
chk 'the git stand-in holds its own build' 'g1' "$(cat "$DEST/git")"
[ -x "$DEST/git" ] && ok || bad 'the git stand-in is not executable'
[ -x "$DEST/rm" ] && ok || bad 'installed file is not executable'
[ -x "$DECIDE" ] && ok || bad 'the command check is not executable'
has 'built without the C library' "$(cat "$CALLS")" 'cgo=0'
has 'built from the module folder' "$(cat "$CALLS")" "cwd=$KEPT build"
has 'the version is the one on the card' "$(cat "$CALLS.mod")" 'mod download -json github.com/StartupBros-com/hov-guard@v1.2.3'
# The folder is a PATH entry: the command check goes next to it, never in it.
chk 'the folder holds the two stand-ins and nothing else' $'git\nrm' "$(listed "$DEST")"
chk 'the folder next to it holds the command check and no staging file' 'bin decide' "$(ls -A "$TMP/lib" | tr '\n' ' ' | sed 's/ $//')"

before=$(stat -c '%i %Y' "$DEST/rm")
before_decide=$(stat -c '%i %Y' "$DECIDE")
rc=0; out=$(run --dir "$DEST") || rc=$?
chk 'second run exits 0' 0 "$rc"
has 'second run says up-to-date' "$out" "hov-guard rm: up-to-date ($DEST/rm)"
has 'second run says the command check is up-to-date' "$out" "hov-guard decide: up-to-date ($DECIDE)"
chk 'second run leaves the file alone' "$before" "$(stat -c '%i %Y' "$DEST/rm")"
chk 'second run leaves the command check alone' "$before_decide" "$(stat -c '%i %Y' "$DECIDE")"
rc=0; out=$(run --check --dir "$DEST") || rc=$?
chk 'check after install exits 0' 0 "$rc"

# A cloud tool this machine has gets a link to the command check, so a script that calls it
# is judged. One it does not have gets none, or `command -v` would say it is there.
mkdir -p "$TMP/tools" "$TMP/later"
printf '#!/bin/sh\n' >"$TMP/tools/terraform"
chmod +x "$TMP/tools/terraform"
CLOUD="$TMP/cloud/bin"
with_tools() { HOME="$TMP/nobody" PATH="$TMP/tools:$TMP/later:/usr/bin:/bin" run --dir "$CLOUD" "$@"; }
# The links made, without those for tools the machine has itself (a CI image has aws and kubectl).
links() {
  local name
  for name in "$CLOUD"/*; do
    name=${name##*/}
    case $name in
      git|rm|terraform) ;;
      *) if [ -e "/usr/bin/$name" ] || [ -e "/bin/$name" ] || [ -e "/usr/local/bin/$name" ]; then continue; fi ;;
    esac
    echo "$name"
  done
}
rc=0; out=$(with_tools) || rc=$?
chk 'an install with a cloud tool exits 0' 0 "$rc"
has 'the cloud tool is reported' "$out" "hov-guard terraform: installed ($CLOUD/terraform)"
chk 'its link leads to the command check' "$TMP/cloud/decide" "$(readlink "$CLOUD/terraform")"
chk 'a tool that is not here gets no link' $'git\nrm\nterraform' "$(links)"
rc=0; out=$(with_tools --check) || rc=$?
chk 'a check with every link in place exits 0' 0 "$rc"
cp "$TMP/tools/terraform" "$TMP/later/hcloud"
rc=0; out=$(with_tools --check) || rc=$?
chk 'a check with a new tool exits 1' 1 "$rc"
has 'the new tool is reported missing' "$out" "hov-guard hcloud: MISSING ($CLOUD/hcloud)"
[ ! -e "$CLOUD/hcloud" ] && ok || bad 'a check made a link'
rc=0; out=$(with_tools) || rc=$?
chk 'the next install links it' "$TMP/cloud/decide" "$(readlink "$CLOUD/hcloud")"
# The tool is gone: its link goes too, and never counts as the tool itself.
rm "$TMP/later/hcloud"
rc=0; out=$(PATH="$CLOUD:$PATH" HOME="$TMP/nobody" run --dir "$CLOUD" --check) || rc=$?
has 'a link without its tool is stale' "$out" "hov-guard hcloud: STALE ($CLOUD/hcloud)"
rc=0; out=$(with_tools --keep-links) || rc=$?
chk 'an install that keeps links exits 0' 0 "$rc"
[ -L "$CLOUD/hcloud" ] && ok || bad '--keep-links dropped the link of a tool that was not found'
rc=0; out=$(with_tools) || rc=$?
chk 'an install that drops a link exits 0' 0 "$rc"
[ ! -L "$CLOUD/hcloud" ] && ok || bad 'the link outlived its tool'
# A tool outside PATH counts, one that cannot run does not, and an old link is pointed anew.
mkdir -p "$TMP/nobody/.local/bin"
cp "$TMP/tools/terraform" "$TMP/nobody/.local/bin/hcloud"
printf '#!/bin/sh\n' >"$TMP/later/tofu"
ln -sfn "$TMP/old/decide" "$CLOUD/terraform"
rc=0; out=$(with_tools) || rc=$?
chk 'the old link leads to the command check again' "$TMP/cloud/decide" "$(readlink "$CLOUD/terraform")"
chk 'a tool outside PATH is linked, one that cannot run is not' $'git\nhcloud\nrm\nterraform' "$(links)"
rm -r "$TMP/nobody" "$TMP/later/tofu"
# What this script did not make stays.
mkdir -p "$TMP/cloud-own/bin"
echo mine >"$TMP/cloud-own/bin/terraform"
rc=0; out=$(HOME="$TMP/nobody" PATH="$TMP/tools:/usr/bin:/bin" run --dir "$TMP/cloud-own/bin") || rc=$?
chk 'a file in the place of a link exits 0' 0 "$rc"
has 'and is named' "$out" "left alone, $TMP/cloud-own/bin/terraform"
chk 'and is kept' mine "$(cat "$TMP/cloud-own/bin/terraform")"

# A change to the command check alone is stale on its own line, and installs alone.
echo 'd2' >"$KEPT/cmd/hov-guard/main.go"
rc=0; out=$(run --check --dir "$DEST") || rc=$?
chk 'check after a command-check change exits 1' 1 "$rc"
has 'the stand-in is still current' "$out" "hov-guard rm: up-to-date ($DEST/rm)"
has 'the command check is stale' "$out" "hov-guard decide: STALE ($DECIDE)"
chk 'check does not install the command check' 'd1' "$(cat "$DECIDE")"
rc=0; out=$(run --dir "$DEST") || rc=$?
has 'the changed command check is installed' "$out" "hov-guard decide: installed ($DECIDE)"
chk 'the command check holds the new build' 'd2' "$(cat "$DECIDE")"
chk 'the stand-in was left alone' "$before" "$(stat -c '%i %Y' "$DEST/rm")"

# The command check goes where it is told, but never into the PATH folder.
rc=0; out=$(run --dir "$DEST" --decide "$TMP/elsewhere/check") || rc=$?
has '--decide names the file' "$out" "hov-guard decide: installed ($TMP/elsewhere/check)"
rc=0; out=$(HOV_GUARD_DECIDE="$TMP/from-env-check" run --dir "$DEST") || rc=$?
has 'HOV_GUARD_DECIDE names the file' "$out" "hov-guard decide: installed ($TMP/from-env-check)"
: >"$CALLS"
ln -s "$DEST" "$TMP/alias-bin"
for decide in "$DEST/decide" "$DEST/rm" relative/decide "$TMP/folder/" \
    "$TMP/alias-bin/rm" "$DEST/./rm" "$DEST/../bin/check"; do
  rc=0; out=$(run --dir "$DEST" --decide "$decide") || rc=$?
  chk "unusable command-check path '$decide' exits 2" 2 "$rc"
done
chk 'nothing was built for an unusable command-check path' '' "$(cat "$CALLS")"
mkdir -p "$TMP/decide-is-a-folder"
rc=0; out=$(run --dir "$DEST" --decide "$TMP/decide-is-a-folder") || rc=$?
chk 'a directory where the command check goes exits 1' 1 "$rc"
has 'that directory is named in the error' "$out" "$TMP/decide-is-a-folder is a directory"
chk 'nothing was built for it' '' "$(cat "$CALLS")"

# Neither spelling exists when validation runs; mkdir makes them aliases.
rc=0; out=$(run --dir "$TMP/new/bin" --decide "$TMP/new/bin/./rm") || rc=$?
chk 'alias through a newly created directory exits 2' 2 "$rc"
chk 'the new stand-in was not replaced with the checker' 'v1' "$(cat "$TMP/new/bin/rm")"

# Automatic maintenance must refresh a stale stand-in even if a directory
# occupies the default checker path. No checker may be copied into it.
mkdir -p "$TMP/refresh/bin" "$TMP/refresh/decide"
printf 'old\n' >"$TMP/refresh/bin/rm"
rc=0; out=$(run --if-stale --best-effort --dir "$TMP/refresh/bin") || rc=$?
chk 'a blocked default checker is reported' 1 "$rc"
has 'the blocked default path is named' "$out" "$TMP/refresh/decide is a directory"
chk 'maintenance refreshes the stale stand-in' 'v1' "$(cat "$TMP/refresh/bin/rm")"
chk 'nothing goes inside the occupied checker path' '' "$(ls -A "$TMP/refresh/decide")"

echo 'v2' >"$SRC/main.go"
rc=0; out=$(run --check --dir "$DEST") || rc=$?
chk 'check after a source change exits 1' 1 "$rc"
has 'check after a source change says stale' "$out" "hov-guard rm: STALE ($DEST/rm)"
chk 'check does not install' 'v1' "$(cat "$DEST/rm")"

# A build that fails leaves the installed file as it was.
rc=0; out=$(GO_TEST=broken run --dir "$DEST") || rc=$?
[ "$rc" -ne 0 ] && ok || bad 'a failed build exited 0'
chk 'a failed build leaves the installed file' 'v1' "$(cat "$DEST/rm")"

# The stand-in is live on its own. A command check that does not build is reported and
# fails the run, and the stand-in is still brought up to date.
check_before=$(cat "$DECIDE")
rc=0; out=$(GO_TEST=no-check run --dir "$TMP/standin-only/bin" --decide "$DECIDE") || rc=$?
chk 'a command check that does not build exits 1' 1 "$rc"
has 'the stand-in is installed all the same' "$out" "hov-guard rm: installed ($TMP/standin-only/bin/rm)"
has 'the failed build is named' "$out" "install-hov-guard-rm: the command check did not build; $DECIDE is unchanged"
chk 'the stand-in holds its build' 'v2' "$(cat "$TMP/standin-only/bin/rm")"
chk 'the command check is as it was' "$check_before" "$(cat "$DECIDE")"
rc=0; out=$(GO_TEST=no-check run --check --dir "$TMP/standin-only/bin" --decide "$DECIDE") || rc=$?
chk 'a check with a command check that does not build exits 1' 1 "$rc"
has 'a check still reports the stand-in' "$out" "hov-guard rm: up-to-date ($TMP/standin-only/bin/rm)"

# The same for a git stand-in that does not build: the other two are still settled.
rc=0; out=$(GO_TEST=no-git run --dir "$TMP/no-git/bin") || rc=$?
chk 'a git stand-in that does not build exits 1' 1 "$rc"
has 'the git stand-in that failed is named' "$out" "install-hov-guard-rm: the git stand-in did not build; $TMP/no-git/bin/git is unchanged"
has 'rm is installed all the same' "$out" "hov-guard rm: installed ($TMP/no-git/bin/rm)"
has 'so is the command check' "$out" "hov-guard decide: installed ($TMP/no-git/decide)"
mkdir -p "$TMP/git-folder/bin/git"
rc=0; out=$(run --dir "$TMP/git-folder/bin") || rc=$?
chk 'a folder in the place of git exits 1' 1 "$rc"
has 'and is named' "$out" "$TMP/git-folder/bin/git is a directory"
chk 'nothing goes inside it' '' "$(ls -A "$TMP/git-folder/bin/git")"

rc=0; out=$(run --dir "$DEST") || rc=$?
has 'a changed source is installed' "$out" "hov-guard rm: installed ($DEST/rm)"
chk 'installed file holds the new build' 'v2' "$(cat "$DEST/rm")"
chk 'no staging file is left behind' $'git\nrm' "$(listed "$DEST")"

rc=0; out=$(HOV_GUARD_RM_DIR="$TMP/from-env" run) || rc=$?
has 'HOV_GUARD_RM_DIR names the folder' "$out" "hov-guard rm: installed ($TMP/from-env/rm)"

rc=0; out=$(bash "$SCRIPT" --repo "$FAKE_REPO" --go "$TMP/no-go" --best-effort --dir "$DEST" 2>&1) || rc=$?
chk 'no go with --best-effort exits 0' 0 "$rc"
has 'no go with --best-effort says skipped' "$out" "hov-guard rm: skipped (no go binary at $TMP/no-go)"
rc=0; out=$(bash "$SCRIPT" --repo "$FAKE_REPO" --go "$TMP/no-go" --dir "$DEST" 2>&1) || rc=$?
chk 'no go without --best-effort exits 1' 1 "$rc"

# The build runs in an environment of its own, whatever the caller exports.
: >"$CALLS.env"
rc=0; out=$(GOROOT=/gone GOFLAGS=-v GOOS=freebsd GOARCH=arm64 GOEXPERIMENT=boringcrypto GOAMD64=v3 run --check --dir "$DEST") || rc=$?
want='root=unset flags=unset goos=unset goarch=unset exp=[] amd64=unset'
case $(uname -m) in x86_64|amd64) want='root=unset flags=unset goos=unset goarch=unset exp=[] amd64=v1' ;; esac
# One line a build: the two stand-ins, then the command check.
chk 'the build environment is pinned for every build' "$want
$want
$want" "$(cat "$CALLS.env")"

# A directory named rm is refused, and nothing is left behind.
mkdir -p "$TMP/dirdest/rm"
: >"$CALLS"
rc=0; out=$(run --dir "$TMP/dirdest") || rc=$?
chk 'a directory named rm exits 1' 1 "$rc"
has 'a directory named rm is named in the error' "$out" "$TMP/dirdest/rm is a directory"
case "$out" in *installed*) bad 'a directory named rm was reported installed' ;; *) ok ;; esac
chk 'nothing is left in the directory named rm' '' "$(ls -A "$TMP/dirdest/rm")"
chk 'nothing else is left next to it' 'rm' "$(ls -A "$TMP/dirdest")"
chk 'nothing was built for a directory named rm' '' "$(cat "$CALLS")"

# A folder that cannot be a PATH entry is refused before anything is built.
: >"$CALLS"
for dir in relative/bin "$TMP/a:b" ""; do
  rc=0; out=$(run --dir "$dir") || rc=$?
  chk "unusable folder '$dir' exits 2" 2 "$rc"
done
chk 'nothing was built for an unusable folder' '' "$(cat "$CALLS")"
rc=0; out=$(run --frobnicate) || rc=$?
chk 'an unknown option exits 2' 2 "$rc"
rc=0; out=$(bash "$SCRIPT" --repo "$TMP/not-a-checkout" --go "$FAKE_GO" --dir "$DEST" 2>&1) || rc=$?
chk 'a checkout without a card exits 1' 1 "$rc"
has 'and says what it lacks' "$out" "could not install: no hov-guard version in $TMP/not-a-checkout"

# The card moves the programs. What cannot be had leaves the installed ones as they are.
cp -R "$KEPT" "$TMP/kept/hov-guard@v1.2.4"
echo 'v3' >"$TMP/kept/hov-guard@v1.2.4/cmd/hov-rm/main.go"
card 1.2.4
rc=0; out=$(GO_TEST=offline run --dir "$DEST") || rc=$?
chk 'a version that is not to be had exits 1' 1 "$rc"
has 'and is named' "$out" 'could not install: hov-guard 1.2.4 was not downloaded; what was there is unchanged'
has 'and so is the reason' "$out" 'no network here'
chk 'and leaves the stand-in' v2 "$(cat "$DEST/rm")"
rc=0; out=$(run --dir "$DEST") || rc=$?
chk 'a moved card installs its version' v3 "$(cat "$DEST/rm")"
for wrong in "1.2.4;id https://github.com/StartupBros-com/hov-guard.git" "1.2.4 https://github.com/someone/hov-guard.git"; do
  read -r version url <<<"$wrong"
  card "$version" "$url"
  rc=0; out=$(run --dir "$DEST") || rc=$?
  chk "a card with '$wrong' exits 1" 1 "$rc"
done
card 1.2.3
# --source builds a checkout of the sources, whatever the card says.
rc=0; out=$(run --source "$TMP/kept/hov-guard@v1.2.4" --dir "$TMP/from-source/bin") || rc=$?
chk '--source builds what it names' v3 "$(cat "$TMP/from-source/bin/rm")"
rc=0; out=$(run --source "$TMP" --dir "$TMP/from-nothing/bin") || rc=$?
chk '--source without sources exits 1' 1 "$rc"
run --dir "$DEST" >/dev/null

# The go binary may be a command name or a path relative to the caller's folder. The
# build runs from the source folder, so both are settled before it, and only a file counts.
mkdir -p "$TMP/gobin" "$TMP/caller"
cp "$FAKE_GO" "$TMP/gobin/go"
rc=0; out=$(cd "$TMP/caller" && GO=go PATH="$TMP/gobin:$PATH" bash "$SCRIPT" --repo "$FAKE_REPO" --best-effort --dir "$TMP/by-name" 2>&1) || rc=$?
has 'GO=go is looked up on PATH' "$out" "hov-guard rm: installed ($TMP/by-name/rm)"
rc=0; out=$(cd "$TMP/caller" && bash "$SCRIPT" --repo "$FAKE_REPO" --go ../gobin/go --dir "$TMP/by-relative" 2>&1) || rc=$?
chk 'a relative --go exits 0' 0 "$rc"
has 'a relative --go builds' "$out" "hov-guard rm: installed ($TMP/by-relative/rm)"
: >"$CALLS"
rc=0; out=$(bash "$SCRIPT" --repo "$FAKE_REPO" --go "$TMP/gobin" --dir "$TMP/by-folder" 2>&1) || rc=$?
chk 'a folder given as --go exits 1' 1 "$rc"
has 'a folder given as --go is not a go' "$out" "install-hov-guard-rm: no go binary at $TMP/gobin"
rc=0; out=$(bash "$SCRIPT" --repo "$FAKE_REPO" --go "$TMP/gobin" --best-effort --dir "$TMP/by-folder" 2>&1) || rc=$?
chk 'a folder given as --go with --best-effort exits 0' 0 "$rc"
has 'a folder given as --go with --best-effort says skipped' "$out" "hov-guard rm: skipped (no go binary at $TMP/gobin)"
rc=0; out=$(cd "$TMP/caller" && GO=no-such-go-command bash "$SCRIPT" --repo "$FAKE_REPO" --best-effort --dir "$TMP/by-folder" 2>&1) || rc=$?
has 'a command name that is not on PATH says skipped' "$out" 'hov-guard rm: skipped (no go binary at no-such-go-command)'
chk 'nothing was built without a usable go' '' "$(cat "$CALLS")"
[ ! -e "$TMP/by-folder" ] && ok || bad 'an unusable go created the folder'

# An exported CDPATH does not send a relative --go to another folder's go.
mkdir -p "$TMP/decoy/gobin"
printf '#!/bin/sh\necho decoy >>"%s"\nexit 1\n' "$TMP/decoy.calls" >"$TMP/decoy/gobin/go"
chmod +x "$TMP/decoy/gobin/go"
rc=0; out=$(cd "$TMP" && CDPATH="$TMP/decoy" bash "$SCRIPT" --repo "$FAKE_REPO" --go gobin/go --dir "$TMP/by-cdpath" 2>&1) || rc=$?
chk 'a relative --go under CDPATH exits 0' 0 "$rc"
has 'a relative --go under CDPATH builds' "$out" "hov-guard rm: installed ($TMP/by-cdpath/rm)"
[ ! -e "$TMP/decoy.calls" ] && ok || bad 'CDPATH sent the build to another go'

# With no go anywhere, --best-effort says so; a go that was named and is not there is
# named in the message, so a mistyped setting does not read as a machine without go.
mkdir -p "$TMP/nogo-bin" "$TMP/nogo-home"
ln -s "$(command -v dirname)" "$TMP/nogo-bin/dirname"
rc=0; out=$(PATH="$TMP/nogo-bin" HOME="$TMP/nogo-home" "$BASH" "$SCRIPT" --repo "$FAKE_REPO" --best-effort --dir "$TMP/by-nogo" 2>&1) || rc=$?
chk 'no go anywhere with --best-effort exits 0' 0 "$rc"
chk 'no go anywhere with --best-effort says so' 'hov-guard rm: skipped (go not on PATH)' "$out"
rc=0; out=$(PATH="$TMP/nogo-bin" HOME="$TMP/nogo-home" "$BASH" "$SCRIPT" --repo "$FAKE_REPO" --dir "$TMP/by-nogo" 2>&1) || rc=$?
chk 'no go anywhere without --best-effort exits 1' 1 "$rc"
chk 'no go anywhere without --best-effort says so' 'install-hov-guard-rm: go not found on PATH' "$out"

# --if-wanted, which ./setup --update passes: a machine that does not use hov-guard gets
# nothing, and one whose overlay switches it on gets the programs without a first install by
# hand, which an agent is refused while the check has no program to ask.
mkdir -p "$TMP/overlay"
wanted() { # <folder> [NAME=value ...]
  env -u HOV_GUARD_RM -u HOV_GUARD_COMMANDS HOV_STACK_OVERLAY="$TMP/overlay" "${@:2}" \
    bash "$SCRIPT" --repo "$FAKE_REPO" --go "$FAKE_GO" --if-wanted --dir "$TMP/$1/bin" 2>&1
}
chk 'no env file: nothing is said' '' "$(wanted unwanted)"
for line in '# export HOV_GUARD_RM=on' 'export HOV_GUARD_RM=off' 'HOV_GUARD_COMMANDS=' 'HOV_GUARD_RM=only' 'HOV_GUARD_RM_DIR=on'; do
  printf '%s\n' "$line" >"$TMP/overlay/env"
  rc=0; out=$(wanted unwanted) || rc=$?
  chk "not switched on by '$line': exits 0" 0 "$rc"
  chk "not switched on by '$line': says nothing" '' "$out"
done
[ ! -e "$TMP/unwanted" ] && ok || bad '--if-wanted installed where hov-guard is not switched on'
n=0
for line in 'export HOV_GUARD_RM=on' 'HOV_GUARD_COMMANDS="on"  # both agents' "  export HOV_GUARD_COMMANDS='on'"; do
  n=$((n + 1))
  printf 'export OTHER=1\n%s\n' "$line" >"$TMP/overlay/env"
  has "switched on by '$line': installs the stand-in" "$(wanted "wanted$n")" "hov-guard rm: installed ($TMP/wanted$n/bin/rm)"
  chk "switched on by '$line': installs the check" "$(cat "$KEPT/cmd/hov-guard/main.go")" "$(cat "$TMP/wanted$n/decide")"
done
: >"$TMP/overlay/env"
has 'switched on in the environment: installs' "$(wanted by-environment HOV_GUARD_COMMANDS=on)" "hov-guard rm: installed ($TMP/by-environment/bin/rm)"
has 'installed already: kept current without a switch' "$(wanted wanted1)" "hov-guard rm: up-to-date ($TMP/wanted1/bin/rm)"
grep -q -- 'install-hov-guard-rm.sh" --if-wanted --best-effort' "$REPO/setup" && ok || bad './setup --update does not pass --if-wanted'

# A copy that fails installs nothing: the exit says so, what was there stays as it
# was, and no staging file is left behind.
mkdir -p "$TMP/shim" "$TMP/failed/bin"
printf '#!/bin/sh\necho "cp: no space left on device" >&2\nexit 1\n' >"$TMP/shim/cp"
chmod +x "$TMP/shim/cp"
echo 'old' >"$TMP/failed/bin/rm"
echo 'old-check' >"$TMP/failed/decide"
chmod +x "$TMP/failed/bin/rm" "$TMP/failed/decide"
rc=0; out=$(PATH="$TMP/shim:$PATH" run --dir "$TMP/failed/bin") || rc=$?
chk 'a failed copy exits 1' 1 "$rc"
case "$out" in *installed*) bad 'a failed copy was reported installed' ;; *) ok ;; esac
has 'a failed copy says the stand-in stays' "$out" "could not install $TMP/failed/bin/rm; what was there is unchanged"
has 'a failed copy says the command check stays' "$out" "could not install $TMP/failed/decide; what was there is unchanged"
chk 'a failed copy leaves the stand-in as it was' 'old' "$(cat "$TMP/failed/bin/rm")"
chk 'a failed copy leaves the command check as it was' 'old-check' "$(cat "$TMP/failed/decide")"
chk 'a failed copy leaves no staging file next to rm' 'rm' "$(ls -A "$TMP/failed/bin")"
chk 'a failed copy leaves no staging file next to the command check' 'bin decide' "$(ls -A "$TMP/failed" | tr '\n' ' ' | sed 's/ $//')"

if [ "$fail" -eq 0 ]; then
  echo "ok — install-hov-guard-rm: $pass/$((pass + fail)) assertions passed"
else
  echo "FAIL — install-hov-guard-rm: $fail of $((pass + fail)) assertions failed" >&2
  exit 1
fi
