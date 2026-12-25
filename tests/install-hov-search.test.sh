#!/usr/bin/env bash
# Hermetic unit tests for scripts/install-hov-search.sh (issue #1356).
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT="$REPO/scripts/install-hov-search.sh"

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

# Isolate from any caller-exported Cargo target overrides before running fake cargo.
unset CARGO_TARGET_DIR CARGO_BUILD_TARGET_DIR

# Build a fake hov-stack repo tree and fake cargo so zero real compilation happens.
FAKE_REPO="$TMP/repo"
mkdir -p "$FAKE_REPO/tools/hov-search/src"
printf '[package]\nname = "hov-search"\nversion = "0.1.0"\n' >"$FAKE_REPO/tools/hov-search/Cargo.toml"
printf '# lock v1\n' >"$FAKE_REPO/tools/hov-search/Cargo.lock"
printf 'fn main() { println!("v1"); }\n' >"$FAKE_REPO/tools/hov-search/src/main.rs"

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
exe="\$target_root/release/hov-search"
cat "\$dir/src/main.rs" > "\$exe"
chmod +x "\$exe"
# Real Cargo preserves the supplied --manifest-path without resolving symlinks.
printf '{"reason":"compiler-artifact","manifest_path":"%s","target":{"name":"hov-search","kind":["bin"]},"executable":"%s"}\n' "\$manifest" "\$exe"
EOF
chmod +x "$FAKE_CARGO"

BIN="$TMP/bin/hov-search"
STATE="$TMP/state/hov-search"

# 1. Missing binary fails --check with MISSING.
rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk 'missing binary exits 1' 1 "$rc"
has 'missing binary prints MISSING' "$out" 'hov-search: MISSING'

# 2. Missing cargo fails normally, skips cleanly under --best-effort.
rc=0
out=$(PATH="/usr/bin:/bin" HOME="$TMP/empty-home" bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$TMP/no-such-cargo" 2>&1) || rc=$?
chk 'missing cargo exits 1 without --best-effort' 1 "$rc"
rc=0
out=$(PATH="/usr/bin:/bin" HOME="$TMP/empty-home" bash "$SCRIPT" --if-stale --best-effort --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$TMP/no-such-cargo" 2>&1) || rc=$?
chk 'missing cargo exits 0 with --best-effort' 0 "$rc"
has 'missing cargo reports skipped' "$out" 'hov-search: skipped (cargo not on PATH)'

# 3. First --if-stale invokes cargo, installs binary, and makes --check pass.
out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'first build installs binary' "$out" 'hov-search: installed ('
[ -x "$BIN" ] && ok || bad 'installed binary is not executable'
chk 'cargo called once' 1 "$(wc -l < "$CALLS" | tr -d ' ')"

out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1)
has 'fresh binary passes --check' "$out" 'hov-search: OK ('

# 4. Second --if-stale is a fast no-op and does not invoke cargo.
out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'second run reports up-to-date' "$out" 'hov-search: up-to-date ('
chk 'cargo not called again when fresh' 1 "$(wc -l < "$CALLS" | tr -d ' ')"

# 5. Editing a Rust source file invalidates --check (planted negative) and triggers rebuild.
printf 'fn main() { println!("v2"); }\n' >"$FAKE_REPO/tools/hov-search/src/main.rs"
rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk 'edited source fails --check' 1 "$rc"
has 'edited source reports STALE' "$out" 'hov-search: STALE ('

out=$(bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'edited source rebuilds' "$out" 'hov-search: installed ('
chk 'cargo called second time after source edit' 2 "$(wc -l < "$CALLS" | tr -d ' ')"
grep -q 'v2' "$BIN" && ok || bad 'installed binary missing rebuilt content'

# 6. Tampering with the installed binary without changing source also fails --check.
printf 'tampered\n' >"$BIN"
chmod +x "$BIN"
rc=0
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1) || rc=$?
chk 'tampered binary fails --check' 1 "$rc"
has 'tampered binary reports STALE' "$out" 'hov-search: STALE ('

# 7. --force rebuilds even when fresh.
bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" >/dev/null
chk 'tampered binary repaired' 3 "$(wc -l < "$CALLS" | tr -d ' ')"
out=$(bash "$SCRIPT" --force --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has '--force rebuilds fresh binary' "$out" 'hov-search: installed ('
chk '--force invokes cargo' 4 "$(wc -l < "$CALLS" | tr -d ' ')"

# 8. Regression: CARGO_BUILD_TARGET_DIR override must install the new artifact, never a stale default target binary.
printf 'fn main() { println!("v3-alt-target"); }\n' >"$FAKE_REPO/tools/hov-search/src/main.rs"
ALT_TARGET="$TMP/alt-target"
out=$(CARGO_BUILD_TARGET_DIR="$ALT_TARGET" bash "$SCRIPT" --if-stale --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'CARGO_BUILD_TARGET_DIR rebuilds' "$out" 'hov-search: installed ('
grep -q 'v3-alt-target' "$BIN" && ok || bad 'installed stale default-target binary instead of CARGO_BUILD_TARGET_DIR artifact'
grep -q 'v2' "$FAKE_REPO/tools/hov-search/target/release/hov-search" && ok || bad 'fixture check: default target still holds older v2 binary'
out=$(bash "$SCRIPT" --check --repo "$FAKE_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1)
has 'CARGO_BUILD_TARGET_DIR build passes --check' "$out" 'hov-search: OK ('

# 9. Regression: symlinked --repo checkout must still match Cargo's reported manifest_path.
LINK_REPO="$TMP/repo-link"
ln -s "$FAKE_REPO" "$LINK_REPO"
printf 'fn main() { println!("v4-symlink"); }\n' >"$FAKE_REPO/tools/hov-search/src/main.rs"
out=$(bash "$SCRIPT" --if-stale --repo "$LINK_REPO" --bin "$BIN" --state-dir "$STATE" --cargo "$FAKE_CARGO" 2>&1)
has 'symlinked checkout installs cleanly' "$out" 'hov-search: installed ('
grep -q 'v4-symlink' "$BIN" && ok || bad 'symlinked checkout did not install rebuilt binary'
out=$(bash "$SCRIPT" --check --repo "$LINK_REPO" --bin "$BIN" --state-dir "$STATE" 2>&1)
has 'symlinked checkout passes --check' "$out" 'hov-search: OK ('

# ~/.claude/scripts is a link into the checkout: run through it, the checkout is still found.
mkdir -p "$TMP/claude"
ln -s "$REPO/scripts" "$TMP/claude/scripts"
out=$(bash "$TMP/claude/scripts/install-hov-search.sh" --check --bin "$TMP/none" --state-dir "$STATE" 2>&1) || true
has 'run through a linked scripts folder' "$out" 'hov-search: MISSING'

if [ "$fail" -eq 0 ]; then
  echo "ok — install-hov-search: $pass/$((pass + fail)) assertions passed"
else
  echo "FAIL — install-hov-search: $fail of $((pass + fail)) assertions failed" >&2
  exit 1
fi
