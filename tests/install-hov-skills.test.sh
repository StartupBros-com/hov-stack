#!/usr/bin/env bash
# Hermetic unit tests for scripts/install-hov-skills.sh (issue #1394).
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT="$REPO/scripts/install-hov-skills.sh"

TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT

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

unset CARGO_TARGET_DIR CARGO_BUILD_TARGET_DIR

FAKE_REPO="$TMP/repo"
mkdir -p "$FAKE_REPO/tools/hov-skills/src"
printf '[package]\nname = "hov-skills"\nversion = "0.1.0"\n' >"$FAKE_REPO/tools/hov-skills/Cargo.toml"
printf '# lock v1\n' >"$FAKE_REPO/tools/hov-skills/Cargo.lock"
printf 'fn main() { println!("v1"); }\n' >"$FAKE_REPO/tools/hov-skills/src/main.rs"

CALLS="$TMP/cargo.calls"
: >"$CALLS"
FAKE_CARGO="$TMP/fake-cargo"
cat >"$FAKE_CARGO" <<EOF
#!/usr/bin/env bash
set -euo pipefail
echo "\$*" >> "$CALLS"
manifest=""
while [ \$# -gt 0 ]; do
  if [ "\$1" = "--manifest-path" ]; then manifest=\$2; shift; fi
  shift
done
dir=\$(dirname "\$manifest")
target_root="\${CARGO_TARGET_DIR:-\${CARGO_BUILD_TARGET_DIR:-\$dir/target}}"
mkdir -p "\$target_root/release"
exe="\$target_root/release/hov-skills"
cat "\$dir/src/main.rs" > "\$exe"
chmod +x "\$exe"
printf '{"reason":"compiler-artifact","manifest_path":"%s","target":{"name":"hov-skills","kind":["bin"]},"executable":"%s"}\n' "\$manifest" "\$exe"
EOF
chmod +x "$FAKE_CARGO"

BIN="$TMP/bin/hov-skills"
STATE="$TMP/state/hov-skills"

# 1. Missing binary fails --check with MISSING.
rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk 'missing binary exits 1' 1 "$rc"
has 'missing binary prints MISSING' "$out" 'hov-skills: MISSING'

# 2. Missing cargo fails normally, skips cleanly under --best-effort.
rc=0
out=$(PATH="/usr/bin:/bin" HOME="$TMP/empty-home" bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$TMP/no-such-cargo" 2>&1) || rc=$?
chk 'missing cargo exits 1 without --best-effort' 1 "$rc"
rc=0
out=$(PATH="/usr/bin:/bin" HOME="$TMP/empty-home" bash "$SCRIPT" --if-stale --best-effort --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$TMP/no-such-cargo" 2>&1) || rc=$?
chk 'missing cargo exits 0 with --best-effort' 0 "$rc"
has 'missing cargo reports skipped' "$out" 'hov-skills: skipped (cargo not on PATH)'

# 3. First --if-stale invokes cargo, installs binary, and makes --check pass.
out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'first build installs binary' "$out" 'hov-skills: installed ('
chk 'cargo called once' 1 "$(wc -l <"$CALLS" | tr -d ' ')"

rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk '--check passes when fresh' 0 "$rc"
has '--check prints OK' "$out" 'hov-skills: OK ('

# 4. Second --if-stale is a no-op (does not invoke cargo again).
out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'second build skips cleanly' "$out" 'hov-skills: up-to-date ('
chk 'cargo still called only once' 1 "$(wc -l <"$CALLS" | tr -d ' ')"

# 5. Source edit marks binary stale and triggers rebuild.
printf 'fn main() { println!("v2"); }\n' >"$FAKE_REPO/tools/hov-skills/src/main.rs"
rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk 'edited source fails --check' 1 "$rc"
has 'edited source prints STALE' "$out" 'hov-skills: STALE ('

out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'stale build reinstalls' "$out" 'hov-skills: installed ('
chk 'cargo called twice' 2 "$(wc -l <"$CALLS" | tr -d ' ')"
has 'binary updated to v2' "$(cat "$BIN")" 'v2'

echo "install-hov-skills.test.sh: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
