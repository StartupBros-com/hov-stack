//go:build unix

package standin

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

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
		if got := find("rm", c.path, self); got != want {
			t.Errorf("find(%v) = %q, want %q", c.path, got, want)
		}
	}
}

// The test binary plays the stand-in when it is started under the name of the tool.
func TestMain(m *testing.M) {
	if filepath.Base(os.Args[0]) == "sometool" {
		Next("sometool", "TEST_STANDIN_DEPTH", os.Args[1:])
	}
	os.Exit(m.Run())
}

// A tool that starts itself again with the same words gets itself, not the next copy on
// PATH. A wrapper that takes its own folder off PATH gets the one behind it.
func TestTheSameCopyRuns(t *testing.T) {
	root := t.TempDir()
	me, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	for name, text := range map[string]string{
		"again":  "#!/bin/sh\necho again\n[ -n \"$INNER\" ] || INNER=1 sometool \"$@\"\n",
		"reexec": "#!/bin/sh\necho reexec\n[ -n \"$INNER\" ] || INNER=1 exec sometool \"$@\"\n",
		"drops":  "#!/bin/sh\necho drops\nPATH=$(echo \"$PATH\" | sed \"s#[^:]*/drops:##\") exec sometool \"$@\"\n",
		"other":  "#!/bin/sh\necho other\n",
	} {
		if err := os.Mkdir(filepath.Join(root, name), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, name, "sometool"), []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Mkdir(root+"/own", 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(me, root+"/own/sometool"); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]string{"again": "again\nagain\n", "reexec": "reexec\nreexec\n", "drops": "drops\nother\n"} {
		cmd := exec.Command(root+"/own/sometool", "version")
		cmd.Env = []string{"PATH=" + root + "/own:" + root + "/" + name + ":" + root + "/other:/usr/bin:/bin"}
		out, err := cmd.CombinedOutput()
		if string(out) != want {
			t.Errorf("%s: got %q (%v), want %q", name, out, err, want)
		}
	}
}

// Two wrappers look for the tool from the front of PATH, as a version manager's shim
// does, and both find the stand-in first. The tool is in no system folder.
func TestWrappersThatSearchFromTheFront(t *testing.T) {
	root := t.TempDir()
	me, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	var path []string
	for _, name := range []string{"own", "first", "second", "tool"} {
		path = append(path, filepath.Join(root, name))
		if err := os.Mkdir(filepath.Join(root, name), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(me, root+"/own/sometool"); err != nil {
		t.Fatal(err)
	}
	// It looks past its own folder only, runs what it finds as a child, and adds a word
	// to the call: the stand-in may not take the changed call for a loop's end.
	wrapper := `#!/bin/sh
echo "$0" >>"$LOG"
case " $* " in *" extra "*) ;; *) set -- "$@" extra ;; esac
here=${0%/*}; IFS=:
for d in $PATH; do [ "$d" != "$here" ] && [ -x "$d/sometool" ] && { "$d/sometool" "$@"; exit; }; done
`
	// The tool starts itself once with other arguments, as a git hook starts git.
	tool := `#!/bin/sh
echo "tool $*"
[ "$1" = nested ] || sometool nested
exit 7
`
	for name, text := range map[string]string{"first": wrapper, "second": wrapper, "tool": tool} {
		if err := os.WriteFile(filepath.Join(root, name, "sometool"), []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	for _, c := range [][]string{path, append(append([]string{}, path...), path...), {path[0], path[1], path[0], path[1], path[2], path[3]}} {
		cmd := exec.Command(root+"/own/sometool", "a b", "")
		cmd.Env = []string{"PATH=" + strings.Join(c, ":") + ":/usr/bin:/bin", "LOG=" + root + "/log"}
		out, err := cmd.CombinedOutput()
		if want := "tool a b  extra\ntool nested extra\n"; string(out) != want {
			t.Errorf("PATH %v: got %q (%v), want %q", c, out, err, want)
		}
		if code := cmd.ProcessState.ExitCode(); code != 7 {
			t.Errorf("exit %d, want the tool's own 7", code)
		}
	}
	log, _ := os.ReadFile(root + "/log")
	if n := strings.Count(string(log), "\n"); n > 30 {
		t.Errorf("the wrappers ran %d times in three calls", n)
	}
}
