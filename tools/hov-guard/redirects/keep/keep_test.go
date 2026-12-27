package keep

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"strconv"
	"strings"
	"testing"
)

// machine builds an invented home with real Git checkouts and worktrees in it, and
// returns the Where that describes it. Git writes every .git entry, so the shapes are
// the ones the check meets on a real machine.
func machine(t *testing.T) (Where, string) {
	t.Helper()
	if _, err := exec.LookPath("git"); err != nil {
		// CI sets this where a skipped test would read as a passed one.
		if os.Getenv("HOV_GUARD_TEST_NEEDS_ROOT") == "1" {
			t.Fatal("git is not installed, and this run may not skip")
		}
		t.Skip("git is not installed")
	}
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	home := root + "/home/user"
	git := func(dir string, args ...string) { t.Helper(); gitRun(t, dir, args...) }
	file := func(path string) { t.Helper(); writeFile(t, path, "work\n") }
	checkout := func(dir string) { t.Helper(); newCheckout(t, dir) }

	a := home + "/SITES/repo-a"
	checkout(a)
	file(a + "/src/main.c")
	file(a + "/node_modules/pkg/index.js")
	git(a, "worktree", "add", "-q", "-b", "one", a+"/.claude/worktrees/w1")
	git(a, "worktree", "add", "-q", "-b", "two", a+"/.claude/worktrees/w2")
	file(a + "/.claude/worktrees/w1/src/x.c")
	checkout(a + "/vendor/dep") // a clone inside a checkout: a build input
	checkout(home + "/SITES/repo-b")
	checkout(home + "/SITES/group/deep/repo-c")
	checkout(home + "/work/tmp/clone") // below a folder named tmp
	checkout(root + "/tmp/job/repo")   // below a scratch root
	file(home + "/notes.txt")
	file(home + "/.ssh/id")
	file(home + "/Documents/old/a.txt")
	file(home + "/scratch/build/out.o")
	file(home + "/plain/a/b/c.txt")
	// Shapes a reviewer found the first version missed.
	git(a, "worktree", "add", "-q", "-b", "three", a+"/.claude/worktrees/w3")
	writeFile(t, a+"/.claude/worktrees/w3/README.md", "changed\n")
	checkout(home + "/far/a/b/c/d/repo-far") // five levels below far
	mkdir(t, home+"/bares")
	git(home+"/bares", "init", "-q", "--bare", "x.git")
	mkdir(t, home+"/stray/.git") // a .git that is no repository
	checkout(home + "/stray/repo-s")
	writeFile(t, home+"/strayfile/.git", "junk\n")
	checkout(home + "/strayfile/repo-t")
	mkdir(t, a+"/.git/rebase-merge")
	mkdir(t, a+"/.git/refs/remotes/origin")
	// Shapes a second reader found.
	mkdir(t, home+"/bares/x.git/hooks")
	mkdir(t, a+"/.git/modules")
	git(a+"/.git/modules", "init", "-q", "--bare", "sub") // the history of a submodule
	git(a+"/vendor", "init", "-q", "--bare", "fix.git")   // a fixture inside a checkout
	// Shapes the final review found: a worktree made from inside a worktree, in a folder
	// Git is told to ignore, and a checkout whose own name is a scratch name.
	writeFile(t, a+"/.git/info/exclude", ".claude/\n")
	w4 := a + "/.claude/worktrees/w4"
	git(a, "worktree", "add", "-q", "-b", "four", w4)
	git(w4, "worktree", "add", "-q", "-b", "five", w4+"/.claude/worktrees/n1")
	file(w4 + "/.claude/worktrees/n1/src/y.c")
	checkout(home + "/odd/cache")
	file(home + "/odd/cache/build/out.o")
	if err := os.Symlink(home+"/SITES", home+"/link"); err != nil {
		t.Fatal(err)
	}
	return Where{Home: home, Scratch: []string{root + "/tmp"}, Clean: gitClean}, root
}

func gitRun(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", os.Handed(append([]string{"-C", os.Native(dir)}, args...))...)
	cmd.Env = append(os.Environ(), "HOME=/nonexistent", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null",
		"GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL=t@example.com", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@example.com")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
}

func mkdir(t *testing.T, dir string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
}

func writeFile(t *testing.T, path, text string) {
	t.Helper()
	mkdir(t, filepath.Dir(path))
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func newCheckout(t *testing.T, dir string) {
	t.Helper()
	writeFile(t, dir+"/README.md", "work\n")
	gitRun(t, dir, "init", "-q", "-b", "main")
	gitRun(t, dir, "add", "README.md")
	gitRun(t, dir, "commit", "-q", "-m", "first")
}

func TestRemoval(t *testing.T) {
	w, root := machine(t)
	home := w.Home
	t.Setenv("HOME", home)
	a := home + "/SITES/repo-a"
	w1 := a + "/.claude/worktrees/w1"
	w4 := a + "/.claude/worktrees/w4"

	cases := []struct {
		name      string
		cwd       string
		operands  []string
		onPurpose string
		reason    string // "" lets the removal run
		path      string // the folder the refusal is about
		all       bool
	}{
		// The home folder and what holds it.
		{name: "home", operands: []string{home}, reason: Home, path: home},
		{name: "home with a slash", operands: []string{home + "/"}, reason: Home, path: home},
		{name: "folder above home", operands: []string{root + "/home"}, reason: Home, path: root + "/home"},
		{name: "everything in home", cwd: home, operands: []string{"Documents", "SITES", "bares", "far", "link", "notes.txt", "odd", "plain", "scratch", "stray", "strayfile", "work"}, reason: Home, path: home, all: true},
		{name: "home has no override", operands: []string{home}, onPurpose: home, reason: Home, path: home},
		{name: "the system", operands: []string{"/"}, reason: System, path: "/"},
		{name: "a system folder", operands: []string{"/usr"}, reason: System, path: "/usr"},
		{name: "keys", operands: []string{home + "/.ssh"}, reason: Account, path: home + "/.ssh"},
		{name: "a person's files", operands: []string{home + "/Documents"}, reason: Account, path: home + "/Documents"},
		{name: "some of them", operands: []string{home + "/Documents/old"}},

		// Checkouts, their history, and the folders that hold them.
		{name: "every project", operands: []string{home + "/SITES"}, reason: Checkouts, path: home + "/SITES"},
		{name: "every project through a link", operands: []string{home + "/link/"}, reason: Checkouts, path: home + "/SITES"},
		{name: "a checkout", operands: []string{a}, reason: Checkout, path: a},
		{name: "a checkout, empty last part", operands: []string{a + "/"}, reason: Checkout, path: a},
		{name: "a checkout through ..", cwd: a + "/src", operands: []string{"../../repo-b"}, reason: Checkout, path: home + "/SITES/repo-b"},
		{name: "history", operands: []string{a + "/.git"}, reason: History, path: a + "/.git"},
		{name: "objects", operands: []string{a + "/.git/objects"}, reason: History, path: a + "/.git/objects"},
		{name: "branches", cwd: a, operands: []string{".git/refs"}, reason: History, path: a + "/.git/refs"},
		{name: "everything in a checkout", cwd: a, operands: []string{"README.md", "node_modules", "src", "vendor"}, reason: Checkout, path: a, all: true},
		{name: "everything and the dot folders", cwd: a, operands: []string{"README.md", "node_modules", "src", "vendor", ".claude", ".git"}, reason: Checkouts, path: a + "/.claude"},
		{name: "checkouts two levels down", operands: []string{home + "/SITES/group"}, reason: Checkouts, path: home + "/SITES/group"},
		{name: "second folder is the protected one", operands: []string{home + "/scratch", home + "/SITES/repo-b"}, reason: Checkout, path: home + "/SITES/repo-b"},

		// Linked worktrees.
		{name: "one worktree", operands: []string{w1}, reason: Worktree, path: w1},
		{name: "every worktree", operands: []string{a + "/.claude/worktrees"}, reason: Checkouts, path: a + "/.claude/worktrees"},
		{name: "every worktree, empty last part", operands: []string{a + "/.claude/worktrees/"}, reason: Checkouts, path: a + "/.claude/worktrees"},
		{name: "folder above the worktrees", operands: []string{a + "/.claude"}, reason: Checkouts, path: a + "/.claude"},
		{name: "everything in a worktree", cwd: w1, operands: []string{"README.md", "src"}, reason: Worktree, path: w1, all: true},

		{name: "a worktree with a changed file", operands: []string{a + "/.claude/worktrees/w3"}, reason: Worktree, path: a + "/.claude/worktrees/w3"},
		{name: "a clean worktree", operands: []string{a + "/.claude/worktrees/w2"}},

		// What the first version missed.
		{name: "a checkout five levels down", operands: []string{home + "/far"}, reason: Checkouts, path: home + "/far"},
		{name: "a bare repository", operands: []string{home + "/bares/x.git"}, reason: History, path: home + "/bares/x.git"},
		{name: "a folder of bare repositories", operands: []string{home + "/bares"}, reason: Checkouts, path: home + "/bares"},
		{name: "a checkout below a stray .git folder", operands: []string{home + "/stray/repo-s"}, reason: Checkout, path: home + "/stray/repo-s"},
		{name: "the folder with the stray .git folder", operands: []string{home + "/stray"}, reason: Checkouts, path: home + "/stray"},
		{name: "a checkout below a stray .git file", operands: []string{home + "/strayfile/repo-t"}, reason: Checkout, path: home + "/strayfile/repo-t"},
		{name: "the folder with the stray .git file", operands: []string{home + "/strayfile"}, reason: Checkouts, path: home + "/strayfile"},
		{name: "tags", operands: []string{a + "/.git/refs/tags"}, reason: History, path: a + "/.git/refs/tags"},
		{name: "the record of where each branch was", operands: []string{a + "/.git/logs"}, reason: History, path: a + "/.git/logs"},

		// What a second reader found.
		{name: "the objects of a bare repository", operands: []string{home + "/bares/x.git/objects"}, reason: History, path: home + "/bares/x.git/objects"},
		{name: "the branches of a bare repository", operands: []string{home + "/bares/x.git/refs/heads"}, reason: History, path: home + "/bares/x.git/refs/heads"},
		{name: "the history of every submodule", operands: []string{a + "/.git/modules"}, reason: History, path: a + "/.git/modules"},
		{name: "the history of one submodule", operands: []string{a + "/.git/modules/sub"}, reason: History, path: a + "/.git/modules/sub"},

		// What the final review found.
		{name: "worktrees made inside a worktree", operands: []string{w4 + "/.claude/worktrees"}, reason: Checkouts, path: w4 + "/.claude/worktrees"},
		{name: "the folder above those", operands: []string{w4 + "/.claude"}, reason: Checkouts, path: w4 + "/.claude"},
		{name: "a clean worktree that holds worktrees", operands: []string{w4}, reason: Checkouts, path: w4},
		{name: "one worktree made inside a worktree", operands: []string{w4 + "/.claude/worktrees/n1"}, reason: Worktree, path: w4 + "/.claude/worktrees/n1"},
		{name: "a checkout with a scratch name", operands: []string{home + "/odd/cache"}, reason: Checkout, path: home + "/odd/cache"},
		{name: "the folder above a checkout with a scratch name", operands: []string{home + "/odd"}, reason: Checkouts, path: home + "/odd"},
		{name: "the history of a checkout with a scratch name", operands: []string{home + "/odd/cache/.git"}, reason: History, path: home + "/odd/cache/.git"},

		// Routine removals.
		{name: "the hooks of a bare repository", operands: []string{home + "/bares/x.git/hooks"}},
		{name: "a build folder in a checkout with a scratch name", operands: []string{home + "/odd/cache/build"}},
		{name: "a bare repository inside a checkout", operands: []string{a + "/vendor/fix.git"}},
		{name: "the objects of that one", operands: []string{a + "/vendor/fix.git/objects"}},
		{name: "a stopped rebase", operands: []string{a + "/.git/rebase-merge"}},
		{name: "remote branches", operands: []string{a + "/.git/refs/remotes/origin"}},
		{name: "dependencies", cwd: a, operands: []string{"node_modules"}},
		{name: "a source folder", operands: []string{a + "/src"}},
		{name: "two folders of four", cwd: a, operands: []string{"src", "node_modules"}},
		{name: "a folder inside a worktree", cwd: w1, operands: []string{"src"}},
		{name: "a clone inside a checkout", operands: []string{a + "/vendor/dep"}},
		{name: "the folder of that clone", operands: []string{a + "/vendor"}},
		{name: "hooks", operands: []string{a + "/.git/hooks"}},
		{name: "a build folder", operands: []string{home + "/scratch/build"}},
		{name: "a folder with no checkout in it", operands: []string{home + "/plain"}},
		{name: "a checkout below a scratch root", operands: []string{root + "/tmp/job/repo"}},
		{name: "the folder above it", operands: []string{root + "/tmp/job"}},
		{name: "a checkout below a folder named tmp", operands: []string{home + "/work/tmp/clone"}},
		{name: "the folder named tmp", operands: []string{home + "/work/tmp"}},
		{name: "the folder above the one named tmp", operands: []string{home + "/work"}},
		{name: "a link itself", operands: []string{home + "/link"}},
		{name: "one file", operands: []string{home + "/notes.txt"}},
		{name: "a missing path", operands: []string{home + "/SITES/nothing-here"}},
		{name: "dot and dot-dot", cwd: a, operands: []string{".", ".."}},

		// Asked for by path.
		{name: "a checkout on purpose", operands: []string{a}, onPurpose: a},
		{name: "a worktree on purpose", operands: []string{w1}, onPurpose: "/nowhere:" + w1},
		{name: "a folder of checkouts on purpose", operands: []string{home + "/SITES/group"}, onPurpose: home + "/SITES/group"},
		{name: "a checkout on purpose, ~ left in quotes", operands: []string{a}, onPurpose: "~/SITES/repo-a"},
		{name: "another one on purpose, ~ left in quotes", operands: []string{a}, onPurpose: "~/SITES/repo-b", reason: Checkout, path: a},
		{name: "another folder was the one asked for", operands: []string{a}, onPurpose: home + "/SITES/repo-b", reason: Checkout, path: a},
		{name: "asking for one does not clear the other", operands: []string{a, home + "/SITES/repo-b"}, onPurpose: a, reason: Checkout, path: home + "/SITES/repo-b"},
		{name: "nor the folder that holds it", operands: []string{home + "/SITES"}, onPurpose: a, reason: Checkouts, path: home + "/SITES"},
		{name: "a relative path asks for nothing", cwd: home + "/SITES", operands: []string{"repo-a"}, onPurpose: "repo-a", reason: Checkout, path: a},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			cwd := c.cwd
			if cwd == "" {
				cwd = root
			}
			v := w.Removal(cwd, c.operands, c.onPurpose)
			if v.Reason != c.reason || v.Path != c.path || v.All != c.all {
				t.Fatalf("got reason=%q path=%q all=%v, want reason=%q path=%q all=%v",
					v.Reason, v.Path, v.All, c.reason, c.path, c.all)
			}
			if fixed := c.reason == Home || c.reason == System; v.Fixed != fixed {
				t.Fatalf("Fixed=%v for %q", v.Fixed, v.Reason)
			}
		})
	}
}

// A worktree Git still lists but whose folder is gone is not something to protect.
func TestRemovedWorktreesDoNotCount(t *testing.T) {
	w, _ := machine(t)
	trees := w.Home + "/SITES/repo-a/.claude/worktrees"
	if v := w.Removal("/", []string{trees}, ""); v.Reason != Checkouts {
		t.Fatalf("before: %+v", v)
	}
	for _, name := range []string{"w1", "w2", "w3", "w4"} {
		if err := os.RemoveAll(trees + "/" + name); err != nil {
			t.Fatal(err)
		}
	}
	if v := w.Removal("/", []string{trees}, ""); v.Reason != "" {
		t.Fatalf("after: %+v", v)
	}
}

// Newer Git can write a worktree's two pointers as relative paths. A worktree made
// inside a worktree is found through them all the same.
func TestWorktreePointersMayBeRelative(t *testing.T) {
	w, _ := machine(t)
	a := w.Home + "/SITES/repo-a"
	w4 := a + "/.claude/worktrees/w4"
	writeFile(t, w4+"/.git", "gitdir: ../../../.git/worktrees/w4\n")
	writeFile(t, a+"/.git/worktrees/n1/gitdir", "../../../.claude/worktrees/w4/.claude/worktrees/n1/.git\n")
	for _, path := range []string{w4, w4 + "/.claude", w4 + "/.claude/worktrees"} {
		if v := w.Removal("/", []string{path}, ""); v.Reason != Checkouts || v.Path != path {
			t.Errorf("%s: %+v", path, v)
		}
	}
	if v := w.Removal("/", []string{w4 + "/.claude/worktrees/n1"}, ""); v.Reason != Worktree {
		t.Errorf("the worktree inside: %+v", v)
	}
}

// A worktree with work of its own that also holds a worktree is refused for what it
// holds, so the message names the other worktree too.
func TestADirtyWorktreeThatHoldsWorktrees(t *testing.T) {
	w, _ := machine(t)
	w4 := w.Home + "/SITES/repo-a/.claude/worktrees/w4"
	writeFile(t, w4+"/src/z.c", "work\n")
	v := w.Removal("/", []string{w4}, "")
	if v.Reason != Checkouts || len(v.Holds) != 1 || v.Holds[0] != ".claude/worktrees/n1" {
		t.Fatalf("%+v", v)
	}
}

// With no home folder known, the rules that do not need one still hold.
func TestWithoutAHome(t *testing.T) {
	w, _ := machine(t)
	home := w.Home
	w.Home = ""
	if v := w.Removal("/", []string{home + "/SITES/repo-a"}, ""); v.Reason != Checkout {
		t.Fatalf("checkout: %+v", v)
	}
	if v := w.Removal("/", []string{home + "/SITES"}, ""); v.Reason != Checkouts {
		t.Fatalf("checkouts: %+v", v)
	}
	if v := w.Removal("/", []string{home + "/.ssh"}, ""); v.Reason != "" {
		t.Fatalf("keys need the home folder: %+v", v)
	}
}

func TestWindows(t *testing.T) {
	for path, want := range map[string][2]bool{
		"/mnt/c/Users": {true, true}, "/mnt/c/users/name": {true, true}, "/mnt/d/Users": {true, true},
		"/mnt/c/Users/name/Documents": {true, false}, "/mnt/c/Windows": {true, false}, "/mnt/c/Work": {true, false},
		"/mnt/c/Users/name/Documents/report": {}, "/mnt/c/Work/build": {}, "/mnt/c/Work/a/b": {},
		"/mnt/nas/Users": {}, "/srv/Users": {}, "/mnt/c": {},
	} {
		path = strings.Replace(path, "/mnt/", host.Drives, 1)
		if kept, fixed := windows(path); kept != want[0] || fixed != want[1] {
			t.Errorf("windows(%q) = %v, %v, want %v", path, kept, fixed, want)
		}
	}
}

func TestWhatNoBackupReaches(t *testing.T) {
	w, _ := machine(t)
	home := w.Home
	for path, want := range map[string]bool{
		"/mnt/q/Old/Documents": true, "/mnt/q/Old/Documents/2019": true, "/mnt/q/Users/name/AppData/Local/Packages/app": true,
		"/mnt/q/Users/name/AppData/Local/Temp/run": false, "/mnt/q/Work/app/node_modules": false, "/mnt/q/Work/app/build": false,
		"/mnt/pool/a/b": false, "/srv/q/a/b": false,
	} {
		if got := (&call{Where: w}).outside(path); got != want && !host.Windows {
			t.Errorf("outside(%q) = %v, want %v", path, got, want)
		}
	}
	mkdir(t, home+"/backups/db/2026")
	mkdir(t, home+"/plain/backups")
	for path, want := range map[string]string{
		home + "/backups": Outside, home + "/backups/db": Outside, home + "/backups/db/2026": "", home + "/plain/backups": "",
	} {
		if v := w.Removal("/", []string{path}, ""); v.Reason != want || v.Fixed {
			t.Errorf("%s: %+v, want %q", path, v, want)
		}
		if v := w.Removal("/", []string{path}, path); v.Reason != "" {
			t.Errorf("%s on purpose: %+v", path, v)
		}
	}
	// A checkout in there is the better answer, and a checkout there keeps its insides free.
	newCheckout(t, home+"/backups/repo")
	mkdir(t, home+"/backups/repo/src")
	if v := w.Removal("/", []string{home + "/backups"}, ""); v.Reason != Checkouts {
		t.Errorf("a folder of backups with a checkout in it: %+v", v)
	}
	if v := w.Removal("/", []string{home + "/backups/repo/src"}, ""); v.Reason != "" {
		t.Errorf("inside a checkout: %+v", v)
	}
}

// With nobody to say a linked worktree is clean, each one is kept.
func TestAWorktreeNobodyCanVouchForIsKept(t *testing.T) {
	w, _ := machine(t)
	w2 := w.Home + "/SITES/repo-a/.claude/worktrees/w2"
	if v := w.Removal("/", []string{w2}, ""); v.Reason != "" {
		t.Fatalf("clean, with git: %+v", v)
	}
	w.Clean = nil
	if v := w.Removal("/", []string{w2}, ""); v.Reason != Worktree {
		t.Fatalf("clean, with nobody to ask: %+v", v)
	}
	t.Setenv("PATH", t.TempDir())
	if gitClean(w2) {
		t.Fatal("gitClean said clean with no git on PATH")
	}
}

// A caller's GIT_DIR must not make another repository answer for the worktree.
func TestCleanIsAboutTheFolderAsked(t *testing.T) {
	w, _ := machine(t)
	trees := w.Home + "/SITES/repo-a/.claude/worktrees"
	t.Setenv("GIT_DIR", w.Home+"/SITES/repo-b/.git")
	t.Setenv("GIT_WORK_TREE", w.Home+"/SITES/repo-b")
	if gitClean(trees + "/w1") {
		t.Fatal("a worktree with an untracked file was called clean")
	}
	if !gitClean(trees + "/w2") {
		t.Fatal("a clean worktree was called dirty")
	}
}

// A clean status is not evidence about paths the index told Git to skip.
func TestRemovalChecksSkippedEntries(t *testing.T) {
	if host.Windows {
		t.Skip("there is no python3 to ask there, so such a worktree is kept")
	}
	w, _ := machine(t)
	wt := w.Home + "/SITES/repo-a/.claude/worktrees/w2"
	name := "odd\tname\n"
	original := strings.Repeat("x", 1<<20) + "a"
	writeFile(t, wt+"/"+name, original)
	gitRun(t, wt, "add", "--", name)
	gitRun(t, wt, "commit", "-qm", "second visible file")
	index := w.Home + "/SITES/repo-a/.git/worktrees/w2/index"
	for _, flag := range []string{"assume-unchanged", "skip-worktree"} {
		t.Run(flag, func(t *testing.T) {
			gitRun(t, wt, "update-index", "--"+flag, "--", name)
			before, err := os.ReadFile(index)
			if err != nil {
				t.Fatal(err)
			}
			if !gitClean(wt) {
				t.Fatal("unchanged flagged file blocked cleanup")
			}
			writeFile(t, wt+"/"+name, original[:len(original)-1]+"b")
			for _, paths := range [][]string{{wt}, {wt + "/README.md", wt + "/" + name}} {
				if v := w.Removal("/", paths, ""); v.Reason != Worktree || v.Path != wt {
					t.Errorf("hidden edit not kept for %q: %+v", paths, v)
				}
			}
			after, err := os.ReadFile(index)
			if err != nil || string(before) != string(after) {
				t.Fatalf("checking a hidden edit changed the index: %v", err)
			}
			writeFile(t, wt+"/"+name, original)
			gitRun(t, wt, "update-index", "--no-"+flag, "--", name)
		})
	}
}

func TestSkippedBatchUsesOriginalBlobs(t *testing.T) {
	if host.Windows {
		t.Skip("there is no python3 to ask there, so such a worktree is kept")
	}
	w, _ := machine(t)
	wt := w.Home + "/SITES/repo-a/.claude/worktrees/w2"
	writeFile(t, wt+"/a", "")
	writeFile(t, wt+"/b", "one\x00two\n")
	writeFile(t, wt+"/c", "original")
	writeFile(t, wt+"/replacement", "modified")
	gitRun(t, wt, "add", "--", "a", "b", "c", "replacement")
	gitRun(t, wt, "commit", "-qm", "multiple blobs")
	gitRun(t, wt, "update-index", "--assume-unchanged", "--", "a", "b", "c")
	if !gitClean(wt) {
		t.Fatal("empty, binary and text files should all match")
	}
	gitRun(t, wt, "replace", "HEAD:c", "HEAD:replacement")
	if !gitClean(wt) {
		t.Fatal("a local replacement changed the expected bytes")
	}
	writeFile(t, wt+"/c", "modified")
	if gitClean(wt) {
		t.Fatal("last entry matches the replacement but not the original")
	}
}

func TestWorktreeSubmodule(t *testing.T) {
	if host.Windows {
		t.Skip("there is no python3 to ask there, so such a worktree is kept")
	}
	w, _ := machine(t)
	wt := w.Home + "/SITES/repo-a/.claude/worktrees/w2"
	gitRun(t, wt, "-c", "protocol.file.allow=always", "submodule", "add", "-q", "--", w.Home+"/SITES/repo-b", "module")
	gitRun(t, wt, "commit", "-qm", "link a local module")
	if gitClean(wt) {
		t.Error("populated submodule cannot be verified by parent status")
	}
	gitRun(t, wt+"/module", "update-index", "--assume-unchanged", "--", "README.md")
	writeFile(t, wt+"/module/README.md", "unique edit\n")
	if v := w.Removal("/", []string{wt}, ""); v.Reason != Worktree {
		t.Errorf("allowed hidden submodule edit: %+v", v)
	}
	other := w.Home + "/SITES/repo-a/.claude/worktrees/no-modules"
	gitRun(t, wt, "worktree", "add", "-q", "--detach", other, "HEAD")
	if !gitClean(other) {
		t.Fatal("empty submodule directory blocked cleanup")
	}
}

func TestSkippedLinkAndSparseEntry(t *testing.T) {
	if host.Windows {
		t.Skip("there is no python3 to ask there, so such a worktree is kept")
	}
	w, _ := machine(t)
	wt := w.Home + "/SITES/repo-a/.claude/worktrees/w2"
	writeFile(t, wt+"/omitted/file", "work\n")
	if err := os.Symlink("README.md", wt+"/link"); err != nil {
		t.Fatal(err)
	}
	gitRun(t, wt, "add", "--", "link", "omitted/file")
	gitRun(t, wt, "commit", "-qm", "link and sparse file")
	gitRun(t, wt, "sparse-checkout", "set", "--cone", "other")
	if _, err := os.Lstat(wt + "/omitted/file"); !os.IsNotExist(err) {
		t.Fatal("expected an absent sparse path")
	}
	gitRun(t, wt, "update-index", "--assume-unchanged", "--", "link")
	if !gitClean(wt) {
		t.Fatal("unchanged symlink or absent sparse entry blocked cleanup")
	}
	if err := os.Remove(wt + "/link"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("./README.md", wt+"/link"); err != nil {
		t.Fatal(err)
	}
	if gitClean(wt) {
		t.Fatal("link target text changed even though it still resolves to the same file")
	}
}

// Here must never call the home folder, or a folder that holds it, scratch.
func TestHereKeepsHomeOutOfScratch(t *testing.T) {
	if host.Windows {
		t.Skip("the folder for temporary files is in the home folder there")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		t.Skip("no home folder")
	}
	for _, tmp := range []string{home, filepath.Dir(home), "/", home + "/SITES"} {
		t.Setenv("TMPDIR", tmp)
		w := Here()
		for _, root := range w.Scratch {
			if root == w.Home || strings.HasPrefix(w.Home, root+"/") || (w.Home != "" && strings.HasPrefix(root, w.Home+"/")) {
				t.Errorf("TMPDIR=%s: scratch root %s is the home folder, holds it, or is inside it", tmp, root)
			}
		}
	}
}

// A folder with more subfolders than the first version read is searched to the end,
// whether it is named itself or through every entry in it.
func TestAWideFolderIsSearchedToTheEnd(t *testing.T) {
	w, _ := machine(t)
	wide := w.Home + "/wide"
	// Made in the middle, so it is past the 4,096th entry whether the filesystem lists
	// the oldest entry first or the newest.
	var all []string
	for i := 0; i < 9000; i++ {
		if i == 4500 {
			newCheckout(t, wide+"/z/inner/repo")
		}
		name := "d" + strconv.Itoa(10000+i)
		mkdir(t, wide+"/"+name+"/sub")
		all = append(all, name)
	}
	if v := w.Removal("/", []string{wide}, ""); v.Reason != Checkouts || v.Path != wide {
		t.Fatalf("the folder: %+v", v)
	}
	if v := w.Removal(wide, append(all, "z"), ""); v.Reason != Checkouts || v.Path != wide+"/z" {
		t.Fatalf("every entry in it: %+v", v)
	}

	// A search that cannot finish refuses, and the folder can still be asked for by path.
	defer func(n int) { scanBudget = n }(scanBudget)
	scanBudget = 100
	if v := w.Removal("/", []string{wide}, ""); v.Reason != Unsearched || v.Path != wide || v.Fixed {
		t.Fatalf("cut short: %+v", v)
	}
	if v := w.Removal("/", []string{wide}, wide); v.Reason != "" {
		t.Fatalf("cut short, asked for by path: %+v", v)
	}
	if v := w.Removal("/", []string{w.Home + "/plain"}, ""); v.Reason != "" {
		t.Fatalf("a small folder under the same limit: %+v", v)
	}
}

// These folders are not on every machine that runs the tests, so they are asked about
// by name.
func TestServiceData(t *testing.T) {
	c := &call{}
	for path, want := range map[string]bool{
		"/var/lib/dpkg":                      true,
		"/var/lib/postgresql/16/main":        true,
		"/opt/homebrew/var/postgresql@16":    true,
		"/opt/homebrew/var/mysql/shop":       true,
		"/var/lib/apt/lists":                 false,
		"/var/lib/docker/tmp/build":          false,
		"/var/library":                       false,
		"/usr/local/var-old/postgresql/base": false,
	} {
		if got := c.outside(path); got != want {
			t.Errorf("%s: %v, not %v", path, got, want)
		}
	}
}
