# shellcheck shell=bash
# Sourced by notify.sh and discord-notify.sh, so a test suite that runs a real
# notifying script cannot alert the operator.
#
# under_test_suite: print the argv element that names a test runner in one of
# this process's ancestors (pid 1 included) and return 0; return 1 when there is
# none. The forms are a file or folder under tests/, a *.test.sh/.js/.mjs or
# test_*.py file (harness-doctor.sh runs each suite as a bare `bash x.test.sh`
# from inside tests/), a claude.tests module, and unittest or pytest.
# claude-loop.sh's own argv is skipped: it carries a branch name, and a real alert
# from a branch called fix/tests must go out. Elements containing
# whitespace are skipped, so a prompt or a `bash -c` string that only mentions a
# runner does not count. A process reparented away from its suite (a double fork,
# systemd-run) escapes the walk and still needs its own stub. Best effort: an
# unreadable /proc entry ends the walk, and the alert goes out.
under_test_suite() {
    local pid=$PPID depth=0 arg key val ppid
    local -a argv
    while [ "${pid:-0}" -ge 1 ] && [ "$depth" -lt 64 ]; do
        argv=()
        mapfile -d '' -t argv 2>/dev/null < "/proc/$pid/cmdline"
        for arg in "${argv[@]}"; do
            case $arg in claude-loop.sh|*/claude-loop.sh) argv=(); break ;; esac
        done
        for arg in "${argv[@]}"; do
            case $arg in
                *[[:space:]]*) ;;
                tests|tests/*|*/tests|*/tests/*|\
                *.test.sh|*.test.js|*.test.mjs|test_*.py|*/test_*.py|\
                claude.tests.*|unittest|pytest|*/pytest)
                    printf '%s\n' "$arg"
                    return 0 ;;
            esac
        done
        ppid=""
        while read -r key val; do
            [ "$key" = "PPid:" ] && { ppid=$val; break; }
        done 2>/dev/null < "/proc/$pid/status"
        pid=$ppid depth=$((depth + 1))
    done
    return 1
}
