#!/usr/bin/env bash
# Contract: harness-doctor section 8b reports ok when hov-search is on PATH and
# warns when hov-search is missing.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DOCTOR=$REPO/scripts/harness-doctor.sh
TMP=$(mktemp -d /tmp/doctor-session-search.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok_() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }

# Extract the real section 8b from harness-doctor.sh.
awk '
  /^echo "== 8b\./ { on=1 }
  /^echo "== 8c\./ { on=0 }
  on { print }
' "$DOCTOR" > "$TMP/s8b.sh"

grep -qF 'command -v hov-search' "$TMP/s8b.sh" \
  || { echo "FAIL: could not extract section 8b from $DOCTOR" >&2; exit 1; }

mkdir -p "$TMP/with-hs" "$TMP/bare"
cat > "$TMP/systemctl" <<'EOF'
#!/usr/bin/env bash
case "$2" in
  is-active) echo "active" ;;
  show)      echo "success" ;;
esac
EOF
chmod +x "$TMP/systemctl"
cp "$TMP/systemctl" "$TMP/with-hs/systemctl"
cp "$TMP/systemctl" "$TMP/bare/systemctl"
printf '#!/usr/bin/env bash\necho hov-search 0.1.0\n' > "$TMP/with-hs/hov-search"
chmod +x "$TMP/with-hs/hov-search"

run_8b() {
  PATH="$1" bash -c '
    WARNS=0
    warn() { WARNS=$((WARNS + 1)); echo "WARN: $*"; }
    ok()   { echo "ok: $*"; }
    source "$1"
  ' _ "$TMP/s8b.sh"
}

out_ok=$(run_8b "$TMP/with-hs:/usr/bin:/bin")
case "$out_ok" in
  *"WARN: "*) bad "hov-search present: wanted quiet, got warn: $out_ok" ;;
  *"ok: hov-search active + jsm auto-update timer green"*) ok_ ;;
  *) bad "hov-search present: unexpected output: $out_ok" ;;
esac

out_missing=$(run_8b "$TMP/bare:/usr/bin:/bin")
case "$out_missing" in
  *"WARN: hov-search not found on PATH; session history search unavailable"*) ok_ ;;
  *) bad "hov-search absent: wanted warn, got: $out_missing" ;;
esac

total=$((pass + fail))
if [ "$fail" -eq 0 ]; then
  echo "ok — harness-doctor session-search: $pass/$total assertions passed"
  exit 0
fi
echo "FAIL — harness-doctor session-search: $fail of $total assertions failed" >&2
exit 1
