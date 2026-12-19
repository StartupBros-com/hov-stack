//go:build unix

package main

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

func TestMessage(t *testing.T) {
	for _, c := range []struct {
		v     keep.Verdict
		has   []string
		hasNo []string
	}{
		{keep.Verdict{Reason: keep.Home, Path: "/home/user", Fixed: true},
			[]string{"rm: /home/user is the home folder", "no override", "stop and ask"}, []string{namedVar}},
		{keep.Verdict{Reason: keep.Checkout, Path: "/home/user/p", All: true},
			[]string{"names everything in /home/user/p, which is a Git checkout", "set " + namedVar + "=/home/user/p on the command you ran", "separated by ':'"}, []string{"no override"}},
		{keep.Verdict{Reason: keep.Worktree, Path: "/home/user/p/w"},
			[]string{"`git worktree remove /home/user/p/w`", "set " + namedVar + "=/home/user/p/w on"}, nil},
		{keep.Verdict{Reason: keep.Unsearched, Path: "/home/user/big"},
			[]string{"rm: /home/user/big has too many folders", "set " + namedVar + "=/home/user/big on"}, []string{" is has"}},
		{keep.Verdict{Reason: keep.Drive, Path: "/mnt/c/Users/name/Documents"},
			[]string{"is on a Windows drive", "set " + namedVar}, []string{"no override"}},
		{keep.Verdict{Reason: keep.Checkouts, Path: "/home/user/all", Holds: []string{"a", "b"}},
			[]string{"holds Git checkouts or worktrees: a, b and maybe more"}, []string{"git worktree remove"}},
	} {
		text := message(c.v, "first line")
		if !strings.HasPrefix(text, "first line\n") {
			t.Errorf("%q does not open with the first line", text)
		}
		for _, want := range c.has {
			if !strings.Contains(text, want) {
				t.Errorf("%+v: %q is missing %q", c.v, text, want)
			}
		}
		for _, not := range c.hasNo {
			if strings.Contains(text, not) {
				t.Errorf("%+v: %q should not say %q", c.v, text, not)
			}
		}
	}
}

// A folder that is gone cannot place a relative path. One that still leads somewhere
// from it is refused, not handed on unjudged.
func TestAWorkingFolderThatIsGoneRefusesWhatItCannotPlace(t *testing.T) {
	root := t.TempDir()
	for _, dir := range []string{"gone", "kept"} {
		if err := os.Mkdir(filepath.Join(root, dir), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	before, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	defer os.Chdir(before)
	if err := os.Chdir(root + "/gone"); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(root + "/gone"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Getwd(); err == nil {
		t.Skip("this system still names a folder that is gone")
	}
	if _, err := os.Lstat("../kept"); err != nil {
		t.Skip("this system cannot reach a path from a folder that is gone")
	}
	judged := 0
	defer func(check func(string, []string, string) keep.Verdict) { removal = check }(removal)
	removal = func(string, []string, string) keep.Verdict {
		judged++
		return keep.Verdict{}
	}

	v := judge([]string{"-rf", "../nothing", "../kept"})
	if v.Reason != adrift || v.Path != "../kept" || judged != 0 {
		t.Fatalf("a relative path that leads somewhere: %+v, judged %d times", v, judged)
	}
	text := message(v, "first")
	if !strings.Contains(text, "is gone") || !strings.Contains(text, "../kept") || strings.Contains(text, namedVar) || strings.Contains(text, switchVar) {
		t.Fatalf("message:\n%s", text)
	}
	if v := judge([]string{"-rf", "../nothing"}); v.Reason != "" || judged != 1 {
		t.Fatalf("a relative path that leads nowhere: %+v, judged %d times", v, judged)
	}
	if v := judge([]string{"-rf", root + "/kept"}); v.Reason != "" || judged != 2 {
		t.Fatalf("a full path: %+v, judged %d times", v, judged)
	}
	if v := judge([]string{"../kept"}); v.Reason != "" {
		t.Fatalf("not recursive: %+v", v)
	}
}

// A check that fails has judged nothing: the call is refused, and only a recursive one.
func TestACheckThatFailsRefuses(t *testing.T) {
	defer func(f func(string, []string, string) keep.Verdict) { removal = f }(removal)
	removal = func(string, []string, string) keep.Verdict { panic("broken") }
	v := judge([]string{"-rf", "a b", "c"})
	if v.Reason != fault || v.Path != "a b c" {
		t.Fatalf("recursive: %+v", v)
	}
	text := message(v, "first line")
	for _, want := range []string{"first line\n", "check failed", "a b c", switchVar + "=off"} {
		if !strings.Contains(text, want) {
			t.Errorf("%q is missing %q", text, want)
		}
	}
	if strings.Contains(text, namedVar) {
		t.Errorf("%q offers an override that cannot work", text)
	}
	if v := judge([]string{"-f", "a"}); v.Reason != "" {
		t.Fatalf("not recursive: %+v", v)
	}
}

func TestParse(t *testing.T) {
	cases := []struct {
		args      []string
		recursive bool
		operands  []string
	}{
		{[]string{"-rf", "a"}, true, []string{"a"}},
		{[]string{"-fr", "a", "b"}, true, []string{"a", "b"}},
		{[]string{"-R", "a"}, true, []string{"a"}},
		{[]string{"--recursive", "a"}, true, []string{"a"}},
		{[]string{"--rec", "--force", "a"}, true, []string{"a"}},
		{[]string{"a", "-r"}, true, []string{"a"}},
		{[]string{"-r", "--", "-r", "--x"}, true, []string{"-r", "--x"}},
		{[]string{"--", "-r"}, false, []string{"-r"}},
		{[]string{"-f", "a"}, false, []string{"a"}},
		{[]string{"--force", "--no-preserve-root", "a"}, false, []string{"a"}},
		{[]string{"--interactive=never", "-d", "a"}, false, []string{"a"}},
		{[]string{"-", "a"}, false, []string{"-", "a"}},
		{[]string{"-rf"}, true, nil},
	}
	for _, c := range cases {
		recursive, operands := parse(c.args)
		if recursive != c.recursive || !reflect.DeepEqual(operands, c.operands) {
			t.Errorf("parse(%q) = %v %q, want %v %q", c.args, recursive, operands, c.recursive, c.operands)
		}
	}
}

func TestFindTakesOnlyWhatComesAfterItself(t *testing.T) {
	root := t.TempDir()
	dirs := map[string]string{}
	for _, name := range []string{"before", "own", "empty", "after", "last"} {
		dirs[name] = filepath.Join(root, name)
		if err := os.Mkdir(dirs[name], 0o755); err != nil {
			t.Fatal(err)
		}
		if name == "empty" {
			continue
		}
		if err := os.WriteFile(dirs[name]+"/rm", []byte("#!/bin/sh\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	self, err := os.Stat(dirs["own"] + "/rm")
	if err != nil {
		t.Fatal(err)
	}
	list := func(names ...string) (out []string) {
		for _, name := range names {
			out = append(out, dirs[name])
		}
		return out
	}
	for _, c := range []struct {
		path []string
		want string
	}{
		{list("before", "own", "empty", "after", "last"), "after"},
		{list("own", "last"), "last"},
		{list("before", "own"), ""},         // nothing after itself: the caller falls back to the system's rm
		{list("before", "after"), "before"}, // run by full path, not on PATH
	} {
		want := ""
		if c.want != "" {
			want = dirs[c.want] + "/rm"
		}
		if got := find(c.path, self); got != want {
			t.Errorf("find(%v) = %q, want %q", c.path, got, want)
		}
	}
}

// The tests below run the built program. The rm after it on PATH is a script that
// writes down its arguments and removes nothing, so no outcome of these tests removes
// a file.
type bench struct {
	t      *testing.T
	root   string
	standy string // folder holding the program under the name rm
	ask    string // the same program under the name hov-rm
	log    string // what the rm after it was called with
}

func build(t *testing.T) bench {
	t.Helper()
	root := t.TempDir()
	b := bench{t: t, root: root, standy: root + "/standin", ask: root + "/hov-rm", log: root + "/calls"}
	for _, dir := range []string{b.standy, root + "/real", root + "/state"} {
		if err := os.Mkdir(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	// Built the way the installer builds it: no C library, so the account's home folder
	// is read by Go's own code.
	compile := exec.Command("go", "build", "-o", b.standy+"/rm", ".")
	compile.Env = append(os.Environ(), "CGO_ENABLED=0")
	if out, err := compile.CombinedOutput(); err != nil {
		t.Fatalf("go build: %v\n%s", err, out)
	}
	if err := os.Link(b.standy+"/rm", b.ask); err != nil {
		t.Fatal(err)
	}
	record := "#!/bin/sh\nprintf '%s\\n' \"$0\" \"$@\" >>\"" + b.log + "\"\n"
	if err := os.WriteFile(root+"/real/rm", []byte(record), 0o755); err != nil {
		t.Fatal(err)
	}
	return b
}

func (b bench) run(program string, env []string, args ...string) (stdout, stderr string, code int) {
	b.t.Helper()
	cmd := exec.Command(program, args...)
	cmd.Dir = b.root
	cmd.Env = append([]string{
		"PATH=" + b.standy + ":" + b.root + "/real",
		"HOME=" + os.Getenv("HOME"), "XDG_STATE_HOME=" + b.root + "/state",
	}, env...)
	var out, errs bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errs
	if err := cmd.Run(); err != nil {
		exit, ok := err.(*exec.ExitError)
		if !ok {
			b.t.Fatalf("%s: %v", program, err)
		}
		code = exit.ExitCode()
	}
	return out.String(), errs.String(), code
}

func (b bench) calls() string {
	text, _ := os.ReadFile(b.log)
	return string(text)
}

func TestHandsOnEveryArgumentUnchanged(t *testing.T) {
	b := build(t)
	args := []string{"-rf", "--", "a b", "-x", "*", ""}
	_, stderr, code := b.run(b.standy+"/rm", nil, args...)
	if code != 0 || stderr != "" {
		t.Fatalf("code=%d stderr=%q", code, stderr)
	}
	want := b.root + "/real/rm\n" + strings.Join(args, "\n") + "\n"
	if got := b.calls(); got != want {
		t.Fatalf("the next rm got %q, want %q", got, want)
	}
}

// /proc is a system folder that no rm can remove, so even a fault in the program and
// in this test together would remove nothing.
func TestRefusesAndWritesItDown(t *testing.T) {
	if _, err := os.Stat("/proc"); err != nil {
		t.Skip("no /proc on this system")
	}
	b := build(t)
	_, stderr, code := b.run(b.standy+"/rm", nil, "-rf", "/proc")
	if code != 1 || !strings.Contains(stderr, "hov-guard refused this rm. Nothing was removed.") ||
		!strings.Contains(stderr, "/proc is the root folder") || !strings.Contains(stderr, "no override") {
		t.Fatalf("code=%d stderr=%q", code, stderr)
	}
	if got := b.calls(); got != "" {
		t.Fatalf("the next rm ran: %q", got)
	}
	written, err := os.ReadFile(b.root + "/state/hov-guard/rm-refusals.jsonl")
	if err != nil || !strings.Contains(string(written), `"reason":"system"`) || strings.Count(string(written), "\n") != 1 {
		t.Fatalf("refusal record: %q %v", written, err)
	}

	// The same call with the check switched off reaches the next rm: the refusal above
	// came from the check and not from anything else on the way.
	_, _, code = b.run(b.standy+"/rm", []string{"HOV_GUARD_RM=off"}, "-rf", "/proc")
	if code != 0 || b.calls() != b.root+"/real/rm\n-rf\n/proc\n" {
		t.Fatalf("switched off: code=%d calls=%q", code, b.calls())
	}
}

// An override that let a removal through is written down as one, with the refusal it
// cleared, so overrides can be counted against refusals.
func TestAnOverrideIsWrittenDownAsOne(t *testing.T) {
	state := t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	record(keep.Verdict{Reason: keep.Checkout, Path: "/work/project"}, "override")
	record(keep.Verdict{Reason: keep.Home, Path: "/home/user"}, "")
	written, err := os.ReadFile(state + "/hov-guard/rm-refusals.jsonl")
	if err != nil {
		t.Fatal(err)
	}
	rows := strings.Split(strings.TrimSpace(string(written)), "\n")
	if len(rows) != 2 {
		t.Fatalf("want two rows, got %q", rows)
	}
	for _, want := range []string{`"via":"rm"`, `"reason":"override"`, fmt.Sprintf(`"cleared":%q`, keep.Checkout), `"path":"/work/project"`} {
		if !strings.Contains(rows[0], want) {
			t.Errorf("the override row is missing %s: %s", want, rows[0])
		}
	}
	if !strings.Contains(rows[1], fmt.Sprintf(`"reason":%q`, keep.Home)) || strings.Contains(rows[1], "cleared") {
		t.Errorf("the refusal row: %s", rows[1])
	}
}

// The record is written after the refusal is printed, and a record that cannot take a
// write (here a pipe nobody reads) must not hold the refusal or the exit back.
func TestARecordThatCannotBeWrittenHoldsNothingBack(t *testing.T) {
	if _, err := os.Stat("/proc"); err != nil {
		t.Skip("no /proc on this system")
	}
	b := build(t)
	if err := os.Mkdir(b.root+"/state/hov-guard", 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(b.root+"/state/hov-guard/rm-refusals.jsonl", 0o600); err != nil {
		t.Skip("cannot make a pipe here")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, b.standy+"/rm", "-rf", "/proc")
	cmd.Env = []string{"PATH=" + b.standy + ":" + b.root + "/real", "XDG_STATE_HOME=" + b.root + "/state"}
	out, err := cmd.CombinedOutput()
	if ctx.Err() != nil {
		t.Fatalf("the refusal waited on its record: %q", out)
	}
	if exit, ok := err.(*exec.ExitError); !ok || exit.ExitCode() != 1 || !strings.Contains(string(out), "hov-guard refused this rm") {
		t.Fatalf("err=%v out=%q", err, out)
	}
}

// A shell runs a script that names no interpreter with sh, and so does this program.
func TestTheNextRmMayBeAScriptWithNoFirstLine(t *testing.T) {
	b := build(t)
	script := "printf '%s\\n' bare \"$@\" >>\"" + b.log + "\"\n"
	if err := os.WriteFile(b.root+"/real/rm", []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	_, stderr, code := b.run(b.standy+"/rm", nil, "-f", "x")
	if code != 0 || b.calls() != "bare\n-f\nx\n" {
		t.Fatalf("code=%d stderr=%q calls=%q", code, stderr, b.calls())
	}
}

// An rm this account may not run is passed over, as a shell passes it over.
func TestAnRmThisAccountCannotRunIsPassedOver(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root may run any file")
	}
	b := build(t)
	if err := os.Mkdir(b.root+"/locked", 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(b.root+"/locked/rm", []byte("#!/bin/sh\nexit 9\n"), 0o011); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(b.standy+"/rm", "-f", "x")
	cmd.Env = []string{"PATH=" + b.standy + ":" + b.root + "/locked:" + b.root + "/real"}
	if out, err := cmd.CombinedOutput(); err != nil || b.calls() != b.root+"/real/rm\n-f\nx\n" {
		t.Fatalf("err=%v out=%q calls=%q", err, out, b.calls())
	}
}

func TestUnderItsOwnNameItOnlyAnswers(t *testing.T) {
	if _, err := os.Stat("/proc"); err != nil {
		t.Skip("no /proc on this system")
	}
	b := build(t)
	stdout, _, code := b.run(b.ask, nil, "-rf", "/proc")
	if code != 1 || !strings.Contains(stdout, "hov-guard would refuse this rm.") {
		t.Fatalf("refusal: code=%d stdout=%q", code, stdout)
	}
	if err := os.Mkdir(b.root+"/gone", 0o755); err != nil {
		t.Fatal(err)
	}
	stdout, _, code = b.run(b.ask, []string{"HOV_GUARD_RM=off"}, "-rf", "gone")
	if code != 0 || !strings.Contains(stdout, "would let this rm run") {
		t.Fatalf("allowed: code=%d stdout=%q", code, stdout)
	}
	if got := b.calls(); got != "" {
		t.Fatalf("an rm ran: %q", got)
	}
	if _, err := os.Stat(b.root + "/state/hov-guard"); err == nil {
		t.Fatal("answering wrote a refusal record")
	}
}

// A wrapper further along PATH that calls rm by name sends the call back to the front.
// The program must end that loop by going to the system's rm, not run for ever.
func TestALoopEndsAtTheSystemRm(t *testing.T) {
	if _, err := os.Stat("/bin/rm"); err != nil {
		t.Skip("no /bin/rm on this system")
	}
	b := build(t)
	loop := "#!/bin/sh\nprintf 'again\\n' >>\"" + b.log + "\"\nexec rm \"$@\"\n"
	if err := os.WriteFile(b.root+"/real/rm", []byte(loop), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(b.root+"/one-file", nil, 0o644); err != nil {
		t.Fatal(err)
	}
	_, stderr, code := b.run(b.standy+"/rm", nil, "one-file")
	if code != 0 || stderr != "" {
		t.Fatalf("code=%d stderr=%q", code, stderr)
	}
	if _, err := os.Stat(b.root + "/one-file"); err == nil {
		t.Fatal("the file is still there")
	}
	if got := strings.Count(b.calls(), "again\n"); got != maxDepth {
		t.Fatalf("the wrapper ran %d times, want %d", got, maxDepth)
	}
}

// needRoot, set to 1, makes the test below fail where it would skip. CI sets it, so a
// runner that cannot build the throwaway root shows red instead of passing unrun.
const needRoot = "HOV_GUARD_TEST_NEEDS_ROOT"

// A wrapper that sits before the check on PATH and hands every call to the next rm,
// as Claude Code's own rm stand-in does.
const front = `#!/bin/sh
own=${0%/*}
seen=
IFS=:
for dir in $PATH; do
  if [ "$dir" = "$own" ]; then seen=1; continue; fi
  if [ -n "$seen" ] && [ -x "$dir/rm" ]; then exec "$dir/rm" "$@"; fi
done
exec /usr/bin/rm "$@"
`

// TestIncidentInAThrowawayRoot runs testdata/incident.sh: the removals that have cost a
// machine or a day of work, made by real scripts against the real rm, with the built
// program first on PATH. They run in a root bwrap builds for the run, where /home and
// /tmp are empty memory-backed folders and nothing of this machine can be written.
func TestIncidentInAThrowawayRoot(t *testing.T) {
	sandbox := func(extra ...string) []string {
		return append([]string{
			"--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
			"--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
			"--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
			"--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/home", "--tmpfs", "/run", "--tmpfs", "/mnt",
		}, extra...)
	}
	if out, err := exec.Command("bwrap", sandbox("/usr/bin/true")...).CombinedOutput(); err != nil {
		reason := fmt.Sprintf("bwrap cannot build a throwaway root here: %v %s", err, out)
		if os.Getenv(needRoot) == "1" {
			t.Fatal(reason)
		}
		t.Skip(reason)
	}
	b := build(t)
	script, err := filepath.Abs("testdata/incident.sh")
	if err != nil {
		t.Fatal(err)
	}
	// The account record says the home folder is /home/user whatever HOME says.
	passwd := fmt.Sprintf("user:x:%d:%d::/home/user:/bin/sh\n", os.Getuid(), os.Getgid())
	if err := os.WriteFile(b.root+"/passwd", []byte(passwd), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(b.root+"/front", 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(b.root+"/front/rm", []byte(front), 0o755); err != nil {
		t.Fatal(err)
	}
	for name, path := range map[string]string{
		"first on PATH":           "/guard/bin:/usr/bin:/bin",
		"behind another stand-in": "/front:/guard/bin:/usr/bin:/bin",
	} {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
			defer cancel()
			out, err := exec.CommandContext(ctx, "bwrap", sandbox(
				"--ro-bind", b.root+"/passwd", "/etc/passwd",
				"--ro-bind", b.standy, "/guard/bin", "--ro-bind", b.root+"/front", "/front",
				"--ro-bind", script, "/guard/incident.sh",
				"--setenv", "HOME", "/home/user", "--setenv", "PATH", path, "--setenv", "HG_THROWAWAY", "1",
				"--chdir", "/tmp", "/usr/bin/bash", "/guard/incident.sh",
			)...).CombinedOutput()
			if err != nil {
				t.Fatalf("%v\n%s", err, out)
			}
			lines := strings.Split(strings.TrimSpace(string(out)), "\n")
			if score := lines[len(lines)-1]; score != "score: 62 ok, 0 failed" {
				t.Fatalf("%s\n%s", score, out)
			}
			t.Logf("\n%s", out) // shown by go test -v
		})
	}
}
