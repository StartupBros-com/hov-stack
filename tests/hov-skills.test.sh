#!/usr/bin/env bash
# Tests for tools/hov-skills (Rust unit/integration when configured cargo present),
# scripts/hov-skills-run.sh, scripts/jsm-policy-wrap.sh, and scripts/update-skills.sh
# immutable-upstream mode (issues #1394, #1396).
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0
fail=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }

# 1. Default TOML configs parse cleanly with Python tomllib.
if python3 - "$REPO/tools/hov-skills/tooling-map.toml" "$REPO/tools/hov-skills/skills-manifest.toml" <<'PY'
import sys, tomllib
for p in sys.argv[1:]:
    with open(p, "rb") as fh:
        data = tomllib.load(fh)
    assert isinstance(data, dict) and data, f"empty TOML: {p}"
PY
then
  ok
else
  bad "default TOML configs failed to parse"
fi

# 2. jsm-policy-wrap.sh falls back cleanly to REAL_JSM when hov-skills is absent.
FAKE_JSM="$TMP/fake-jsm"
cat >"$FAKE_JSM" <<'EOF'
#!/usr/bin/env bash
echo "REAL_JSM_CALLED:$*"
EOF
chmod +x "$FAKE_JSM"

out=$(JSM_REAL_BIN="$FAKE_JSM" HOV_SKILLS_BIN="$TMP/no-hov-skills" \
  bash "$REPO/scripts/jsm-policy-wrap.sh" list --json 2>&1)
if [ "$out" = "REAL_JSM_CALLED:list --json" ]; then ok; else bad "fallback mismatch: $out"; fi

# 3. hov-skills-run.sh + jsm-policy-wrap.sh pass --repo, --manifest, and --tooling-map cleanly.
FAKE_HS="$TMP/fake-hov-skills"
cat >"$FAKE_HS" <<'EOF'
#!/usr/bin/env bash
echo "HOV_SKILLS_CALLED:$*"
EOF
chmod +x "$FAKE_HS"

out=$(JSM_REAL_BIN="$FAKE_JSM" HOV_SKILLS_BIN="$FAKE_HS" HOV_SKILLS_HOST_DIR="$TMP/no-host" \
  bash "$REPO/scripts/jsm-policy-wrap.sh" install ubs 2>&1)
case "$out" in
  *"HOV_SKILLS_CALLED:--repo $REPO --manifest $REPO/tools/hov-skills/skills-manifest.toml --tooling-map $REPO/tools/hov-skills/tooling-map.toml jsm-wrap --real-jsm $FAKE_JSM -- install ubs") ok ;;
  *) bad "dispatch mismatch: $out" ;;
esac

# 4. update-skills.sh runs npx against isolated HOME and then calls hov-skills compile.
UP_CLI="$TMP/skills-cli-upstream"
mkdir -p "$UP_CLI/.agents" "$TMP/fake-bin"
printf '{"skills":{}}\n' >"$UP_CLI/.agents/.skill-lock.json"
CALL_LOG="$TMP/update-skills.calls"
: >"$CALL_LOG"
cat >"$TMP/fake-bin/npx" <<EOF
#!/usr/bin/env bash
echo "NPX HOME=\$HOME ARGS=\$*" >> "$CALL_LOG"
EOF
chmod +x "$TMP/fake-bin/npx"
FAKE_HS2="$TMP/fake-hs-log"
cat >"$FAKE_HS2" <<EOF
#!/usr/bin/env bash
echo "HS ARGS=\$*" >> "$CALL_LOG"
EOF
chmod +x "$FAKE_HS2"

PATH="$TMP/fake-bin:/usr/bin:/bin" \
  HOV_SKILLS_CLI_UPSTREAM="$UP_CLI" \
  HOV_SKILLS_BIN="$FAKE_HS2" \
  HOV_SKILLS_HOST_DIR="$TMP/no-host" \
  bash "$REPO/scripts/update-skills.sh"
if grep -qF "NPX HOME=$UP_CLI ARGS=-y skills@latest update -g" "$CALL_LOG" \
  && grep -qF " compile" "$CALL_LOG"; then
  ok
else
  bad "update-skills immutable-upstream flow unexpected: $(cat "$CALL_LOG")"
fi

# 5. Run Rust unit + integration tests when a configured cargo toolchain is available.
CARGO_BIN=""
if command -v cargo >/dev/null 2>&1; then
  CARGO_BIN=$(command -v cargo)
elif [ -x "$HOME/.cargo/bin/cargo" ]; then
  CARGO_BIN="$HOME/.cargo/bin/cargo"
fi

if [ -n "$CARGO_BIN" ] && "$CARGO_BIN" --version >/dev/null 2>&1; then
  if "$CARGO_BIN" test --manifest-path "$REPO/tools/hov-skills/Cargo.toml" --quiet; then
    ok
  else
    bad "cargo test failed for tools/hov-skills"
  fi
fi

echo "hov-skills.test.sh: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
