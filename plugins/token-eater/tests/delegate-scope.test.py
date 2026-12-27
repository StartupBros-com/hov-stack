#!/usr/bin/env python3
"""Offline adapter/scope regressions; only synthetic git repos and CLI stubs.

Optional --baseline ROOT compares complete normalized envelopes and exit codes
against an unmodified checkout. --bash PATH also exercises an installed Bash 3.2.
No installed provider executable is reachable from the restricted test PATH.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ("grok", "codex", "claude")
SCRIPT_DIR = Path("skills/token-eater/scripts")


def run(args, env, cwd=None):
    return subprocess.run(args, env=env, cwd=cwd, text=True,
                          capture_output=True, timeout=20)


def checked(args, env, cwd=None):
    result = run(args, env, cwd)
    assert result.returncode == 0, (args, result.stdout, result.stderr)
    return result.stdout


def make_repo(path, env):
    path.mkdir()
    checked(["git", "init", "-q", str(path)], env)
    (path / ".gitignore").write_text("ignored\n")
    for name in ("tracked", "staged", "deleted", "with space", "a.txt"):
        (path / name).write_text("original\n")
    (path / "tracked-link").symlink_to("tracked")
    checked(["git", "add", "."], env, path)
    checked(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
             "commit", "-qm", "fixture", "--no-gpg-sign"], env, path)


def edit_repo(path, kind, env):
    if kind in ("unstaged", "mixed", "deduplicated"):
        (path / "tracked").write_text("changed\n")
    if kind in ("staged", "mixed"):
        (path / "staged").write_text("staged change\n")
        checked(["git", "add", "staged"], env, path)
    if kind == "deduplicated":
        checked(["git", "add", "tracked"], env, path)
        (path / "tracked").write_text("changed again\n")
    if kind in ("deleted", "mixed"):
        (path / "deleted").unlink()
    if kind in ("untracked", "mixed"):
        (path / "new file").write_text("new\n")
    if kind in ("ignored", "mixed"):
        (path / "ignored").write_text("ignored\n")
    if kind in ("symlink", "mixed"):
        (path / "new-link").symlink_to("tracked")
        (path / "dangling-link").symlink_to("absent")
        (path / "tracked-link").unlink()
        (path / "tracked-link").symlink_to("staged")
    if kind in ("spaces", "mixed"):
        (path / "with space").write_text("space change\n")
    if kind == "literal":
        (path / "a.txt").write_text("literal match\n")


EXPECTED = {
    "clean": [], "unstaged": ["tracked"], "staged": ["staged"],
    "deleted": ["deleted"], "untracked": ["new file"], "ignored": [],
    "symlink": [], "spaces": ["with space"], "deduplicated": ["tracked"],
    "literal": ["a.txt"],
    "mixed": ["deleted", "new file", "staged", "tracked", "with space"],
}


STUB = r'''#!/usr/bin/env bash
set -euo pipefail
result=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = -o ]; then result="$2"; shift; fi
  shift
done
case "$STUB_MODE" in
  literal) cat "$STUB_OUT/stdout"; cat "$STUB_OUT/stderr" >&2; exit "$STUB_EXIT" ;;
  circuit) printf 'ERROR: rate limit reached\n' >&2; exit 7 ;;
  nonzero) exit 7 ;;
esac
if [ "$STUB_MODE" = malformed ]; then payload='{invalid'; else payload='{}'; fi
if [ -n "$result" ]; then printf '%s\n' "$payload" > "$result"; fi
printf '%s\n' "$payload"
if [ "$STUB_MODE" = nonzero_result ]; then exit 7; fi
'''


# What Claude Code 2.1.358 printed for each failure, against a local server returning it.
def claude_failure(status, text, **extra):
    return json.dumps({"type": "result", "subtype": "success", "is_error": True,
                       "api_error_status": status, "result": text, "duration_ms": 668,
                       "terminal_reason": "api_error", "total_cost_usd": 0, **extra})


GOOD_RUN = {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 14290,
            "session_id": "0b7d4290-1429-4a6e-b429-9c0e1f2a3b4c", "total_cost_usd": 0.1429,
            "result": "Read the rate limit and usage limit handling. Nothing to change."}

# codex-cli 0.180.0 echoes the prompt to stderr before anything else. This one speaks of limits, as
# token-eater's own recipe does.
PROMPT_TEXT = "Dispatch them serially - see the rate-limit rule.\nOn a usage limit or 429 Too Many Requests, wait.\nERROR: rate limit exceeded in worker\n"


def codex_log(*lines):
    return "OpenAI Codex v0.180.0\n--------\nuser\n" + PROMPT_TEXT + "\n" + "".join(x + "\n" for x in lines)


# (adapter, stdout, stderr, exit of the CLI) -> exit of the runner, text its summary holds
OUTCOMES = {
    "outage": ("claude", claude_failure(503, "API Error: 503 upstream unavailable."), "", 1, 2, "503 upstream unavailable"),
    "overloaded": ("claude", claude_failure(529, "API Error: 529 Overloaded."), "", 1, 2, "529 Overloaded"),
    "bad key": ("claude", claude_failure(401, "Invalid API key"), "", 1, 2, "Invalid API key"),
    "error, exit 0": ("claude", claude_failure(503, "API Error: 503"), "", 0, 2, "503"),
    "error text in .errors": ("claude", json.dumps({"type": "result", "is_error": True, "errors": ["it crashed"]}), "", 1, 2, "it crashed"),
    "outage whose id and time hold 429": ("claude", claude_failure(503, "API Error: 503", session_id=GOOD_RUN["session_id"], uuid="429"), "", 1, 2, "503"),
    "rate limit": ("claude", claude_failure(429, "API Error: Request rejected (429)"), "", 1, 3, ""),
    "rate limit, status only": ("claude", claude_failure(429, "Try again later"), "", 1, 3, ""),
    "no credit": ("claude", claude_failure(400, "Credit balance is too low"), "", 1, 3, ""),
    "nothing printed": ("claude", "", "Error: connect ECONNREFUSED\n", 1, 2, "no parseable JSON"),
    "limit named on stderr": ("claude", "", "error 429.\n", 1, 3, ""),
    "good run that mentions limits": ("claude", json.dumps(GOOD_RUN), "", 0, 0, "no changes"),
    "good run after a retry notice": ("claude", json.dumps(GOOD_RUN), "429, retrying\n", 0, 0, "no changes"),
    "codex: good run": ("codex", "Read the rate limit handling.", codex_log("codex", "Read the rate limit handling.", "tokens used", "2"), 0, 0, "no changes"),
    "codex: outage": ("codex", "", codex_log("ERROR: Reconnecting... 1/1", "ERROR: unexpected status 503 Service Unavailable: upstream unavailable, url: http://127.0.0.1:8811/v1/responses"), 1, 2, "503 Service Unavailable"),
    "codex: outage after talk of limits": ("codex", "", codex_log("codex", "I read the rate limit code.", "ERROR: unexpected status 401 Unauthorized: Incorrect API key provided"), 1, 2, "401 Unauthorized"),
    "codex: rate limit": ("codex", "", codex_log("ERROR: exceeded retry limit, last status: 429 Too Many Requests. Try again later."), 1, 3, ""),
    "codex: plan used up": ("codex", "", codex_log("ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits or try again at 2:33 PM."), 1, 3, ""),
    "codex: no credit": ("codex", "", codex_log("ERROR: Quota exceeded. Check your plan and billing details."), 1, 3, ""),
    "codex: killed, no error line": ("codex", "", codex_log("turn interrupted"), 1, 2, "turn interrupted"),
    "codex: killed after a long log": ("codex", "", codex_log(*["a line of tool output"] * 12000, "turn interrupted"), 1, 2, "turn interrupted"),
    "codex: killed in a folder named for limits": ("codex", "", "workdir: /home/u/rate-limiter\n" + codex_log("turn interrupted"), 1, 2, "turn interrupted"),
    "codex: killed after talk of limits": ("codex", "", codex_log("codex", "I will now read the rate limit middleware."), 137, 2, "rate limit middleware"),
    "codex: killed after a command in a folder named for limits": ("codex", "", codex_log("bash -lc 'cat x' in /x/rate-limiter", "ok"), 137, 2, "ok"),
    "codex: long error": ("codex", "", codex_log("ERROR: it broke " + "x" * 200000), 1, 2, "it broke"),
    "codex: error over several lines": ("codex", "", codex_log("ERROR: {", '  "message": "You exceeded your current quota."', "}"), 1, 3, ""),
    "codex: zero byte before the error": ("codex", "", codex_log("a\0b", "ERROR: exceeded retry limit, last status: 429 Too Many Requests"), 1, 3, ""),
    "claude: long error": ("claude", claude_failure(503, "API Error: 503 " + "x" * 200000), "", 1, 2, "API Error: 503"),
    "grok: 429 inside longer values": ("grok", '{"sessionId":"0b7d4290-1429-4a6e-b429-9c0e1f2a3b4c","ms":14290,"usd":0.429}', "", 0, 0, "no changes"),
    "grok: (429)": ("grok", '{"error":"request failed (429)"}', "", 1, 3, ""),
    "grok: 429 at the end of a sentence": ("grok", "", "server said 429.\n", 1, 3, ""),
}


def normalized(result):
    # Only mktemp-generated directory names differ between invocations.
    def paths(text):
        return re.sub(r"te-(?:grok|codex|claude)-[A-Za-z0-9]+", "te-RUN", text)
    return (result.returncode, json.loads(paths(result.stdout)), paths(result.stderr))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--bash", default=shutil.which("bash"))
    args = parser.parse_args()
    bash = str(Path(args.bash).resolve())
    baseline = args.baseline.resolve() if args.baseline else None
    with tempfile.TemporaryDirectory(prefix="delegate-scope-") as temp:
        tmp = Path(temp)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        # Allow only the tools the wrappers need. In particular, no curl, ssh,
        # package managers, actual providers, or user-specific startup files.
        for tool in ("dirname", "mktemp", "git", "sort", "grep", "awk", "cat", "jq", "tail"):
            executable = shutil.which(tool)
            assert executable, f"required test tool missing: {tool}"
            (bin_dir / tool).symlink_to(executable)
        (bin_dir / "bash").symlink_to(bash)
        for adapter in ADAPTERS:
            stub = bin_dir / adapter
            stub.write_text(STUB)
            stub.chmod(0o755)
        home = tmp / "home"
        home.mkdir()
        env = {"PATH": str(bin_dir), "HOME": str(home), "TMPDIR": str(tmp),
               "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
               "GIT_ALLOW_PROTOCOL": "", "STUB_MODE": "ok"}
        prompt = tmp / "prompt"
        prompt.write_text("Offline fixture only.\n")
        schema = tmp / "schema.json"
        schema.write_text('{"type":"object"}\n')
        count = 0

        def exercise(repo, allowed, mode, files, offenders, use_schema=False):
            nonlocal count
            for adapter in ADAPTERS:
                call_env = dict(env, STUB_MODE=mode)
                arguments = [str(repo), str(prompt), str(schema) if use_schema else "", allowed]
                current = run([bash, str(ROOT / SCRIPT_DIR / f"delegate-{adapter}.sh"),
                               *arguments], call_env)
                actual = normalized(current)
                if baseline:
                    old = run([bash, str(baseline / SCRIPT_DIR / f"delegate-{adapter}.sh"),
                               *arguments], call_env)
                    assert actual == normalized(old), (adapter, mode, arguments, actual, normalized(old))
                if mode == "circuit":
                    expected_exit = 3
                    assert actual[1]["circuit_breaker"] is True
                elif (adapter == "codex" and mode == "nonzero") or (
                        adapter == "claude" and mode in ("malformed", "nonzero", "nonzero_result")):
                    expected_exit = 2
                    assert actual[1]["ok"] is False
                else:
                    expected_exit = 4 if offenders else 0
                    assert actual[1]["files_modified"] == files, actual
                    assert actual[1]["scope_offenders"] == offenders, actual
                    assert actual[1]["scope_violation"] == bool(offenders), actual
                    assert actual[1]["made_changes"] == bool(files), actual
                    assert actual[1]["ok"] is True, actual
                assert current.returncode == expected_exit, (adapter, mode, actual)
                assert not current.stderr, current.stderr
                count += 1

        for kind, files in EXPECTED.items():
            repo = tmp / kind
            make_repo(repo, env)
            edit_repo(repo, kind, env)
            for allow_kind in ("omitted", "missing", "empty", "exact", "partial", "substring"):
                allow = tmp / f"allow-{kind}-{allow_kind}"
                lines = []
                if allow_kind == "exact":
                    lines = files
                elif allow_kind == "partial":
                    lines = files[:1]
                elif allow_kind == "substring":
                    lines = ["prefix-" + f + "-suffix" for f in files]
                if allow_kind not in ("omitted", "missing"):
                    allow.write_text("".join(f + "\n" for f in lines))
                offenders = [] if allow_kind in ("omitted", "missing") else [f for f in files if f not in lines]
                exercise(repo, "" if allow_kind == "omitted" else str(allow), "ok", files, offenders)
            # Keep optional schema invocation covered for all three providers.
            exercise(repo, "", "ok", files, [], use_schema=True)
        # A regex-like filename must not match a different literal allowlist line.
        allow = tmp / "literal-allow"
        allow.write_text("aXtxt\n")
        exercise(tmp / "literal", str(allow), "ok", ["a.txt"], ["a.txt"])
        for kind in ("clean", "mixed"):
            allow.write_text("")
            for mode in ("circuit", "nonzero", "malformed", "nonzero_result"):
                exercise(tmp / kind, str(allow), mode, EXPECTED[kind], EXPECTED[kind])

        # A run that failed is never "nothing to change", and a good one is never a rate limit.
        limits_prompt = tmp / "limits-prompt"
        limits_prompt.write_text(PROMPT_TEXT)
        def literal(out, err, cli_exit):
            (tmp / "stdout").write_text(out)
            (tmp / "stderr").write_text(err)
            return dict(env, STUB_MODE="literal", STUB_OUT=str(tmp), STUB_EXIT=str(cli_exit))

        for name, (adapter, out, err, cli_exit, want, says) in OUTCOMES.items():
            got = run([bash, str(ROOT / SCRIPT_DIR / f"delegate-{adapter}.sh"), str(tmp / "clean"), str(limits_prompt), "", ""],
                      literal(out, err, cli_exit))
            assert got.stdout, (name, got.returncode, got.stderr[-300:])
            body = json.loads(got.stdout)
            assert got.returncode == want, (name, got.returncode, body, got.stderr)
            assert body["ok"] is (want == 0), (name, body)
            assert body.get("circuit_breaker", False) is (want == 3), (name, body)
            assert says in body["summary"], (name, body)
            count += 1

        # jq 1.6, still shipped by some systems, exits 0 on an empty file whatever `-e` asks. An
        # empty envelope must not read as a 429 there.
        real_jq = (bin_dir / "jq").resolve()
        (bin_dir / "jq").unlink()
        (bin_dir / "jq").write_text(
            f'#!{bash}\nfor last; do :; done\n'
            f'if [ "$1" = -e ] && [ -f "$last" ] && [ ! -s "$last" ]; then exit 0; fi\n'
            f'exec "{real_jq}" "$@"\n')
        (bin_dir / "jq").chmod(0o755)
        got = run([bash, str(ROOT / SCRIPT_DIR / "delegate-claude.sh"), str(tmp / "clean"), str(prompt), "", ""],
                  literal("", "connect ECONNREFUSED", 1))
        assert got.returncode == 2 and "circuit_breaker" not in json.loads(got.stdout), got
        count += 1
        (bin_dir / "jq").unlink()
        (bin_dir / "jq").symlink_to(real_jq)

        # A run directory that cannot be made is an invoke error like the other
        # pre-flight failures: one JSON object on stdout and exit 2, never a bare
        # status outside the documented 0/2/3/4 set.
        for adapter in ADAPTERS:
            blocked = run([bash, str(ROOT / SCRIPT_DIR / f"delegate-{adapter}.sh"),
                           str(tmp / "clean"), str(prompt), "", ""],
                          dict(env, TMPDIR=str(tmp / "no-such-dir")))
            assert blocked.returncode == 2, (adapter, blocked.returncode,
                                             blocked.stdout, blocked.stderr)
            assert json.loads(blocked.stdout) == {
                "adapter": adapter, "ok": False,
                "error": "could not create a run directory"}, (adapter, blocked.stdout)
            count += 1

        # Repeated calls must reset all four outputs, return success under -e,
        # and leave caller cwd unchanged (including after a violation).
        helper = ROOT / SCRIPT_DIR / "lib/delegate-common.sh"
        helper_check = r'''
set -euo pipefail
source "$1"
start="$PWD"
delegate_collect_changes_and_scope "$2" "$4"
[ "$MADE_CHANGES" = true ]
[ "$SCOPE_VIOLATION" = true ]
[ "${#CHANGED[@]}" -eq 5 ]
[ "${#OFFENDERS[@]}" -eq 5 ]
delegate_collect_changes_and_scope "$3"
[ "$MADE_CHANGES" = false ]
[ "$SCOPE_VIOLATION" = false ]
[ "${#CHANGED[@]}" -eq 0 ]
[ "${#OFFENDERS[@]}" -eq 0 ]
delegate_collect_changes_and_scope "$2" "$5"
[ "$MADE_CHANGES" = true ]
[ "$SCOPE_VIOLATION" = false ]
[ "${#CHANGED[@]}" -eq 5 ]
[ "${#OFFENDERS[@]}" -eq 0 ]
[ "$PWD" = "$start" ]
printf 'helper resets: PASS\n'
'''
        allow.write_text("")
        checked([bash, "-c", helper_check, "helper-check", str(helper),
                 str(tmp / "mixed"), str(tmp / "clean"), str(allow),
                 str(tmp / "allow-mixed-exact")], env)
        print(f"delegate-scope: PASS ({count} adapter cases; repeated helper calls; "
              f"baseline parity {'enabled' if baseline else 'not requested'})")


if __name__ == "__main__":
    main()
