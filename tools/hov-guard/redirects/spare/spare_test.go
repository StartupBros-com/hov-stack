//go:build unix

package spare

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// shop is a checkout with what no commit holds, and a store of its own for the copies.
func shop(t *testing.T) string {
	t.Helper()
	old, slack := scratch, early
	scratch = func(path string) (bool, bool) { return strings.Contains(path, "/work/tmp/"), false }
	early = 0
	aside, commits, rest := tidy, pack, between
	tidy = sweep // at once, not in a process of its own
	pack = func(top, dir string, wait bool) { repack(top, dir) }
	between = 0
	t.Cleanup(func() { scratch, early, tidy, pack, between = old, slack, aside, commits, rest })
	base, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(Switch, filepath.Join(base, "copies"))
	t.Setenv("XDG_STATE_HOME", filepath.Join(base, "state"))
	t.Setenv("HOME", base)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	top := filepath.Join(base, "shop")
	put(t, top, ".gitignore", ".env\ndata/\nnode_modules/\n")
	put(t, top, "app.ts", "one\ntwo\nthree\nfour\n")
	shell(t, top, "git init -q && git config user.name dev && git config user.email dev@example.com && git add . && git commit -qm start")
	put(t, top, ".env", "TOKEN=first\n")
	put(t, top, "notes.txt", "call the bank\nask for the form\n")
	put(t, top, "data/local.db", "SQLite format 3\x00 orders and customers")
	put(t, top, "node_modules/x/index.js", "made again\n")
	put(t, top, "app.ts", "one\ntwo\nthree\nfour\nfive, not committed\n")
	return top
}

func put(t *testing.T, top, name, text string) {
	t.Helper()
	path := filepath.Join(top, name)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

func shell(t *testing.T, cwd, command string) string {
	t.Helper()
	run := exec.Command("bash", "-c", command)
	run.Dir = cwd
	out, err := run.CombinedOutput()
	if err != nil {
		t.Fatalf("%s: %v\n%s", command, err, out)
	}
	return string(out)
}

// around runs a command with the hook before it and the one after it.
func around(t *testing.T, session, cwd, command string) string {
	t.Helper()
	ev := Event{Session: session, Command: command, Cwd: cwd}
	Before(ev)
	ev.Said = shell(t, cwd, command)
	return After(ev)
}

var back = regexp.MustCompile(`To get it back: (sh '[^\n]*')`)

func restore(t *testing.T, said string) {
	t.Helper()
	for _, found := range back.FindAllStringSubmatch(said, -1) {
		shell(t, "/", found[1])
	}
}

// keptFile is where the version of a file is that a message tells of.
func keptFile(t *testing.T, said, name string) string {
	t.Helper()
	found := back.FindStringSubmatch(said)
	if found == nil {
		t.Fatalf("said %q", said)
	}
	way := strings.Trim(strings.TrimPrefix(found[1], "sh "), "'")
	return filepath.Join(filepath.Dir(way), "files", name)
}

func text(t *testing.T, path string) string {
	t.Helper()
	body, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(body)
}

func TestWhatACommandDestroysComesBack(t *testing.T) {
	for _, c := range []struct{ command, names, path, want string }{
		{"rm .env", ".env", ".env", "TOKEN=first\n"},
		{"rm -rf data", "data/local.db", "data/local.db", "SQLite format 3\x00 orders and customers"},
		{": > notes.txt", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
		{"mv -f app.ts notes.txt", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
		{"echo other >notes.txt", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
		{"rm app.ts", "app.ts", "app.ts", "one\ntwo\nthree\nfour\nfive, not committed\n"},
		{"python3 -c 'import os; os.remove(\"no\" + \"tes.txt\")'", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
		{"printf 'SQLite format 3\\0 empty now, though it is no shorter' >data/local.db # reset", "data/local.db", "data/local.db", "SQLite format 3\x00 orders and customers"},
		{"ln -sf /etc/hostname notes.txt", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
		{"rm notes.txt && mkdir notes.txt", "notes.txt", "notes.txt", "call the bank\nask for the form\n"},
	} {
		t.Run(c.command, func(t *testing.T) {
			top := shop(t)
			said := around(t, "s", top, c.command)
			if !strings.Contains(said, ": "+c.names+". It is kept") {
				t.Fatalf("said %q", said)
			}
			restore(t, said)
			if got := text(t, filepath.Join(top, c.path)); got != c.want {
				t.Fatalf("got %q back", got)
			}
			if again := around(t, "s", top, "touch x"); again != "" {
				t.Fatalf("said again: %q", again)
			}
		})
	}
}

// An agent that has no hook after a command is told nothing. It runs the way back of the whole
// checkout, and the hook before that command must not take away what the script is to put back.
func TestAnAgentRunsTheWayBack(t *testing.T) {
	run := func(top, command string) string {
		Before(Event{Session: "s", Command: command, Cwd: top})
		return shell(t, top, command)
	}
	lose := func(top string) (script string) {
		Before(Event{Session: "s", Command: "python3 tidy.py", Cwd: top})
		os.Remove(filepath.Join(top, ".env"))
		put(t, top, "notes.txt", "something else altogether, and more of it than there was before\n")
		found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "shop-*", "restore"))
		if len(found) != 1 {
			t.Fatalf("found %q", found)
		}
		return "sh '" + found[0] + "'"
	}
	check := func(top string) {
		t.Helper()
		for name, want := range map[string]string{".env": "TOKEN=first\n", "notes.txt": "call the bank\nask for the form\n"} {
			if got := text(t, filepath.Join(top, name)); got != want {
				t.Errorf("%s: %q", name, got)
			}
		}
	}

	for _, end := range []string{"", " 2>&1"} {
		top := shop(t)
		run(top, lose(top)+end)
		check(top)
	}

	top := shop(t)
	script := lose(top)
	run(top, "touch later")
	for _, own := range []string{"a", "b", "c"} { // its own, and no news
		run(top, "echo "+own+" >"+own)
		run(top, "rm "+own)
	}
	said := run(top, script)
	if !strings.Contains(said, ".env") || !strings.Contains(said, "notes.txt") {
		t.Fatalf("said %q", said)
	}
	for _, one := range regexp.MustCompile(`sh '[^\n']*/taken/[^\n']*/restore'`).FindAllString(said, -1) {
		run(top, one)
	}
	check(top)
	if !strings.HasPrefix(regexp.MustCompile(`\n  [^\n]*`).FindString(said), "\n  .env notes.txt: ") {
		t.Errorf("the loss is not the first: %q", said)
	}
	around(t, "s", top, "touch x") // tells of the first loss
	if said := around(t, "s", top, "touch y"); said != "" {
		t.Errorf("said %q", said)
	}
}

// Only the restore itself leaves the copies as they are: a command that does more, or that names
// the script for another reason, gets its copies first.
func TestACommandThatNamesTheWayBackIsCopiedFor(t *testing.T) {
	for _, command := range []string{"sh %s && rm new.env", "grep -c . %s >/dev/null; rm new.env", "sh %s\nrm new.env", "echo 'sh %s'; rm new.env"} {
		top := shop(t)
		t.Setenv(Switch, filepath.Join(filepath.Dir(top), "it's here"))
		around(t, "s", top, "touch a")
		put(t, top, "new.env", "TOKEN=written by a person\n")
		found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "shop-*", "restore"))
		command = strings.ReplaceAll(command, "%s", `"`+found[0]+`"`)
		Before(Event{Session: "s", Command: command, Cwd: top})
		os.Remove(filepath.Join(top, "new.env"))
		Before(Event{Session: "s", Command: "touch later", Cwd: top})
		said := shell(t, top, `sh "`+found[0]+`"`)
		for _, line := range regexp.MustCompile(`(?m): (sh .*)$`).FindAllStringSubmatch(said, -1) {
			shell(t, "/", line[1])
		}
		if got := text(t, filepath.Join(top, "new.env")); got != "TOKEN=written by a person\n" {
			t.Errorf("%s: %q", command, got)
		}
	}
}

func TestAllOfTheCheckoutComesBack(t *testing.T) {
	top := shop(t)
	said := around(t, "s", filepath.Dir(top), "rm -rf "+top)
	if said == "" {
		t.Fatal("nothing was said")
	}
	restore(t, said)
	for name, want := range map[string]string{".env": "TOKEN=first\n", "notes.txt": "call the bank\nask for the form\n", "data/local.db": "SQLite format 3\x00 orders and customers"} {
		if got := text(t, filepath.Join(top, name)); got != want {
			t.Errorf("%s: %q", name, got)
		}
	}
	if _, err := os.Stat(filepath.Join(top, "node_modules")); err == nil {
		t.Error("node_modules was kept too")
	}
}

// The folder stays when what is in it goes, .git and all, and a command that names it looks like
// one that deletes in a folder outside any checkout.
func TestAnEmptiedCheckoutComesBack(t *testing.T) {
	for _, command := range []string{"find . -delete", "rm -rf ..?* .[!.]* *", "python3 -c 'import os; os.system(\"find . -delete\")'"} {
		t.Run(command, func(t *testing.T) {
			top := shop(t)
			restore(t, around(t, "s", top, command))
			for name, want := range map[string]string{".env": "TOKEN=first\n", "notes.txt": "call the bank\nask for the form\n", "app.ts": "one\ntwo\nthree\nfour\nfive, not committed\n"} {
				if got, _ := os.ReadFile(filepath.Join(top, name)); string(got) != want {
					t.Errorf("%s: %q", name, got)
				}
			}
		})
	}
}

// Under sudo or `env -i` the stand-in for git, which says what it took, does not run.
func TestGitPastItsStandIn(t *testing.T) {
	const edit = "one\ntwo\nthree\nfour\nfive, not committed\n"
	for _, c := range []struct{ first, command string }{
		{"true > x", "env -i PATH=/usr/bin:/bin git reset -q --hard"},
		{"true > x", "/usr/bin/git checkout -- app.ts"},
		{"true > x", "/usr/bin/git restore ."},
		{"printf 'one\\ntwo\\nthree\\nfour\\nfive, not committed\\n' > app.ts", "/usr/bin/git checkout -q ."}, // its own edit
	} {
		t.Run(c.command, func(t *testing.T) {
			top := shop(t)
			around(t, "s", top, c.first)
			said := around(t, "s", top, c.command)
			if !strings.Contains(said, "deleted or overwrote work that Git does not hold") || !strings.Contains(said, "app.ts") {
				t.Fatalf("said %q", said)
			}
			restore(t, said)
			if got := text(t, filepath.Join(top, "app.ts")); got != edit {
				t.Fatalf("got %q back", got)
			}
		})
	}
	// A folder that has the name of a word in the command is not a file the agent named.
	for path, command := range map[string]string{
		"bin/run.sh":      "/usr/bin/git checkout -q .",
		"env/a.py":        "env -i PATH=/usr/bin:/bin git reset -q --hard",
		"src/main/a.java": "/usr/bin/git reset -q --hard main",
	} {
		top := shop(t)
		put(t, top, path, "one\ntwo\n")
		shell(t, top, "git checkout -q -- app.ts; git branch -M main; git add "+path+"; git commit -qm x")
		around(t, "s", top, "echo three >> "+path)
		if said := around(t, "s", top, command); !strings.Contains(said, path) {
			t.Errorf("%s: said %q", command, said)
		}
	}
	for _, command := range []string{
		"printf '#!/bin/sh\\nsed -i s/five/FIVE/ app.ts; git add app.ts\\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit; /usr/bin/git commit -qam x; /usr/bin/git switch -q --detach HEAD~1",
		"/usr/bin/git reset -q",
		"/usr/bin/git stash -q; /usr/bin/git switch -qc other",
		"/usr/bin/git commit -qam x; /usr/bin/git switch -q --detach HEAD~1",
	} {
		if said := around(t, "s", shop(t), command); said != "" {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

// The hook after a wipe may never run. The copies have a way back of their own.
func TestCopiesNeedNoHookAfter(t *testing.T) {
	top := shop(t)
	Before(Event{Session: "s", Command: "python3 wipe.py", Cwd: top})
	os.RemoveAll(top)
	found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "shop-*", "restore"))
	if len(found) != 1 {
		t.Fatal(found)
	}
	shell(t, "/", "sh "+quoted(found[0]))
	if got := text(t, filepath.Join(top, ".env")); got != "TOKEN=first\n" {
		t.Fatal(got)
	}
}

func TestQuiet(t *testing.T) {
	for _, c := range []struct{ name, first, command string }{
		{"a line added", "", "echo more >>notes.txt"},
		{"an edit", "", "perl -pi -e 's/bank/shop/' notes.txt"},
		{"moved", "", "mv notes.txt later.txt"},
		{"its folder moved", "", "mv data old"},
		{"committed", "", "git add notes.txt app.ts && git commit -qm notes"},
		{"stashed", "", "git stash push -qu"},
		{"a database in use", "", "printf 'SQLite format 3\\0 orders and customers and more' >data/local.db"},
		{"made in this session and named", "echo draft >draft.md", "rm draft.md"},
		{"made again", "", "rm -rf node_modules"},
		{"another tool has said it", "", "rm .env; echo 'To get it back: sh x'"},
		{"only looks", "", "cat .env"},
		{"made in this session, by a pattern", "echo a >tmp_1.txt; echo b >tmp_2.txt", "rm tmp_*.txt"},
		{"made in this session and formatted", "printf \"a = 'x'\\nb = 'y'\\n\" >new.py", "find . -name '*.py' | xargs perl -pi -e \"s/'/\\\"/g\""},
		{"moved by a pattern", "", "mkdir -p old && mv *.txt old/"},
		{"moved by a program", "", "python3 -c 'import os; os.rename(\"no\" + \"tes.txt\", \"la\" + \"ter.md\")'"},
		{"a log rotated", "", "cp notes.txt notes.txt.1 && : >notes.txt"},
		{"packed", "", "gzip -f *.txt"},
		{"its own report", "", "echo 81 >.coverage; echo 82 >.coverage"},
		{"rows added to a database", "", "f=data/local.db; printf 'SQLite format 3\\0 orders and customers and more' >$f # db:seed"},
		{"staged, then committed under another name", "", "git add notes.txt && git mv notes.txt later.txt && git commit -qm notes"},
		{"committed, then another branch", "", "git add notes.txt && git commit -qm notes && git checkout -q HEAD~1"},
	} {
		t.Run(c.name, func(t *testing.T) {
			top := shop(t)
			around(t, "s", top, "touch start")
			if c.first != "" {
				around(t, "s", top, c.first)
			}
			if said := around(t, "s", top, c.command); said != "" {
				t.Fatal(said)
			}
		})
	}
}

func TestMadeInThisSessionButNotNamed(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch start")
	around(t, "s", top, "echo 'six hours of it' >result.csv")
	if said := around(t, "s", top, "find . -name '*.csv' -delete"); !strings.Contains(said, "result.csv") {
		t.Fatalf("said %q", said)
	}
}

// What a job left running takes shows up at the next command.
func TestTakenBetweenCommands(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch start")
	os.Remove(filepath.Join(top, ".env"))
	said := around(t, "s", top, "touch other")
	if !strings.Contains(said, "something since the last command") || !strings.Contains(said, ".env") {
		t.Fatalf("said %q", said)
	}
	put(t, top, "notes.txt", "written again by an editor\n")
	if said := around(t, "s", top, "touch third"); said != "" {
		t.Fatal(said)
	}
}

func TestWorktreeWithTheSameFileInTheMainOne(t *testing.T) {
	top := shop(t)
	shell(t, top, "git worktree add -q ../side && cp .env ../side/.env && echo mine >../side/mine.txt")
	side := filepath.Join(filepath.Dir(top), "side")
	around(t, "s", side, "touch start")
	if said := around(t, "s", side, "rm .env"); said != "" {
		t.Fatal(said)
	}
	around(t, "s", side, "touch again")
	said := around(t, "s", top, "python3 -c 'import shutil; shutil.rmtree(\"../side\")'; true ../side")
	if !strings.Contains(said, "mine.txt") {
		t.Fatalf("said %q", said)
	}
}

// Where a command goes, by a path it spells out.
func TestReached(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	for _, command := range []string{"cd " + top + " && make", "cd ~/shop; make", `git -C "$HOME/shop" clean -fd`, "rm -rf ../shop/data", "X=" + top + "/data; rm -rf $X"} {
		cwd := filepath.Join(home, "else")
		os.MkdirAll(cwd, 0o755)
		if got := reached(filepath.Join(home, "none"), Event{Command: command, Cwd: cwd}); len(got) != 1 || got[0] != top {
			t.Errorf("%s: %v", command, got)
		}
	}
}

func TestCheckoutInThisFolder(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	for _, c := range []struct{ cwd, before, command, lost string }{
		{home, "", "cd shop && git clean -qfdx", ".env"},
		{home, "", "git -C shop clean -qfdx", ".env"},
		{top, "git worktree add -q .wt/side && echo KEY=a >.wt/side/.env", "cd .wt/side; git clean -qfdx", ".env"},
		{top, "git init -q part && echo KEY=a >part/key.txt", "rm part/key.txt", "key.txt"},
	} {
		if c.before != "" {
			shell(t, c.cwd, c.before)
		}
		said := around(t, "s", c.cwd, c.command)
		if !strings.Contains(said, c.lost) {
			t.Errorf("%s: said %q", c.command, said)
		}
		restore(t, said)
	}
}

// Closing a worktree by its name is ordinary: its files are kept and nothing is said.
func TestWorktreeClosed(t *testing.T) {
	top := shop(t)
	shell(t, top, "git worktree add -q .wt/side && echo KEY=a >.wt/side/.env")
	if said := around(t, "s", top, "git worktree remove --force .wt/side"); said != "" {
		t.Errorf("said %q", said)
	}
	found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "side-*", "taken", "*-quiet", "files", ".env"))
	if len(found) != 1 || text(t, found[0]) != "KEY=a\n" {
		t.Error("not kept: ", found)
	}
}

// Git still has what was only ever staged, but nothing leads to it.
func TestStagedOnly(t *testing.T) {
	for _, command := range []string{"git add secret.cfg && git reset -q --hard", "git reset -q --hard", "git checkout HEAD -- app.ts"} {
		top := shop(t)
		put(t, top, "secret.cfg", "one\ntwo\nthree\n")
		put(t, top, "app.ts", "nothing\nlike\nthe\none\nin\nthe\ncommit\n")
		shell(t, top, "git add secret.cfg app.ts")
		said := around(t, "s", top, command)
		restore(t, said)
		if got := text(t, filepath.Join(top, "app.ts")); !strings.HasPrefix(got, "nothing") {
			t.Errorf("%s: said %q", command, said)
		}
		if got, _ := os.ReadFile(filepath.Join(top, "secret.cfg")); string(got) != "one\ntwo\nthree\n" {
			t.Errorf("%s: secret.cfg is %q; said %q", command, got, said)
		}
	}
}

func TestEditedInAFolderNamedBuild(t *testing.T) {
	top := shop(t)
	put(t, top, "tools/build/release.py", "a\n")
	shell(t, top, "git add . && git commit -qm more")
	put(t, top, "tools/build/release.py", "x\ny\nz\n")
	if said := around(t, "s", top, "git checkout ."); !strings.Contains(said, "tools/build/release.py") {
		t.Fatalf("said %q", said)
	}
}

// A cache with more files than are copied leaves room for the keys.
func TestManyFiles(t *testing.T) {
	top := shop(t)
	put(t, top, ".gitignore", ".env\ndata/\ncache/\nsecrets/\n")
	put(t, top, "secrets/prod.env", "TOKEN=a longer one than the records of the cache\n")
	shell(t, top, "mkdir cache more; for n in $(seq 1100); do echo $n >data/$n.json; echo $n >more/$n.json; done; cd cache; seq 6000 | xargs touch")
	for _, name := range []string{".env", "secrets/prod.env", "notes.txt"} {
		if said := around(t, "s", top, "python3 -c 'import os,sys; os.remove(sys.argv[1])' "+name); !strings.Contains(said, name) {
			t.Errorf("%s: said %q", name, said)
		}
	}
}

func TestWaitsForAnotherSession(t *testing.T) {
	top := shop(t)
	around(t, "a", top, "touch start")
	stores, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*"))
	free := lock(filepath.Join(folder(stores[0], top), "lock"), waiting)
	go func() { time.Sleep(700 * time.Millisecond); free() }()
	put(t, top, "late.txt", "written while another one was at work\n")
	if said := around(t, "b", top, "rm late.txt"); !strings.Contains(said, "late.txt") {
		t.Fatalf("said %q", said)
	}
}

// The one whose command took a file is told, and not the one that found out.
func TestTwoSessions(t *testing.T) {
	top := shop(t)
	slow, quick := Event{Session: "a", Command: "sleep 1; rm notes.txt", Cwd: top}, Event{Session: "b", Command: "make x", Cwd: top}
	Before(slow)
	os.Remove(filepath.Join(top, "notes.txt"))
	Before(quick)
	if said := After(quick); said != "" {
		t.Fatalf("b was told %q", said)
	}
	if said := After(slow); !strings.Contains(said, "this command deleted") || !strings.Contains(said, "notes.txt") {
		t.Fatalf("a was told %q", said)
	}
}

// A command that does not name what went while it ran may have had nothing to do with it: another
// program can have taken the file, and putting it back would undo that. The way back is still last.
func TestACommandThatDoesNotNameTheFile(t *testing.T) {
	const careful = "put it back only if your command did it"
	for _, c := range []struct {
		command string
		named   bool
	}{{"rm notes.txt", true}, {"rm -f notes.txt other.txt", true}, {"python3 score.py", false}, {"rm -f /elsewhere/hits.log; make x", false},
		{"rm -rf ./*", true}, {"cd . && rm -rf .", true}, {"rm -- *", true}, {"find . -type f -delete", true}, {"git ls-files --others | xargs rm", true},
		{"cp a.txt . ; rm -f /elsewhere/x", false}} {
		top := shop(t)
		ev := Event{Session: "a", Command: c.command, Cwd: top}
		Before(ev)
		os.Remove(filepath.Join(top, "notes.txt"))
		said := After(ev)
		if !strings.Contains(said, "notes.txt") || strings.Contains(said, "this command deleted") != c.named || strings.Contains(said, careful) == c.named {
			t.Errorf("%s: said %q", c.command, said)
		}
		restore(t, said)
		if _, err := os.Stat(filepath.Join(top, "notes.txt")); err != nil {
			t.Errorf("%s: %v", c.command, err)
		}
	}
}

func TestMadeByAnotherSession(t *testing.T) {
	top := shop(t)
	around(t, "a", top, "touch start")
	around(t, "a", top, "printf 'plan\\nstep one\\n' >PLAN.md; echo 'print(1)' >probe.py")
	around(t, "b", top, "echo b >b.txt")
	if said := around(t, "b", top, "rm PLAN.md"); !strings.Contains(said, "PLAN.md") {
		t.Errorf("b was told %q", said)
	}
	if said := around(t, "a", top, "rm probe.py"); said != "" {
		t.Errorf("a was told %q", said)
	}
}

func TestRestoreWhateverIsInTheWay(t *testing.T) {
	top := shop(t)
	put(t, top, "-dash", "a name like an option\n")
	put(t, top, "conf/a.env", "K=1\nL=2\n")
	odd := "caf\xe9.txt"
	if runtime.GOOS == "darwin" { // its disks take no such name
		odd = "caf' $x.txt"
	}
	put(t, top, odd, "a name that is not UTF-8\n")
	around(t, "s", top, "touch start")
	said := around(t, "s", top, "git clean -qfd && echo stub >conf")
	restore(t, said)
	for name, want := range map[string]string{"-dash": "a name like an option\n", "conf/a.env": "K=1\nL=2\n", odd: "a name that is not UTF-8\n"} {
		if got, _ := os.ReadFile(filepath.Join(top, name)); string(got) != want {
			t.Errorf("%q: %q; said %q", name, got, said)
		}
	}
	// It says so when it could not, and writes nothing where a link leads.
	home := filepath.Dir(top)
	put(t, home, "theirs/a.env", "somebody else's")
	shell(t, top, "rm -rf conf && ln -s ../theirs conf && chmod 500 .")
	out, err := exec.Command("bash", "-c", back.FindStringSubmatch(said)[1]).CombinedOutput()
	shell(t, home, "chmod 700 shop && rm shop/conf")
	if got := text(t, filepath.Join(home, "theirs/a.env")); err == nil || got != "somebody else's" {
		t.Errorf("%q in their folder; %v %s", got, err, out)
	}
	put(t, top, "conf/a.env", "other\nthan\nbefore\n")
	os.Chmod(filepath.Join(top, "conf"), 0o500)
	defer os.Chmod(filepath.Join(top, "conf"), 0o700)
	if out, err := exec.Command("bash", "-c", back.FindStringSubmatch(said)[1]).CombinedOutput(); err == nil {
		t.Errorf("no failure: %s", out)
	}
}

// What a test run writes again and again is told of once, and one that is gone every time.
func TestWrittenAgain(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch start")
	report := "python3 -c 'import time; open(\"no\" + \"tes.txt\", \"w\").write(\"run at %s\\n\" % time.time_ns())'"
	told := 0
	for range 3 {
		if around(t, "s", top, report) != "" {
			told++
		}
	}
	if told != 1 {
		t.Errorf("told %d times", told)
	}
	for range 2 {
		said := around(t, "s", top, "python3 -c 'import os; os.remove(\".\" + \"env\")'")
		if said == "" {
			t.Error("not told that .env is gone")
		}
		restore(t, said)
	}
}

// The files SQLite keeps beside a database go when it is closed.
func TestDatabaseClosed(t *testing.T) {
	top := shop(t)
	put(t, top, "data/local.db-wal", "pages\n")
	put(t, top, "data/local.db-shm", "index\n")
	close := "python3 -c 'import glob, os; [os.remove(f) for f in glob.glob(\"data/*-*\")]'"
	if said := around(t, "s", top, close); said != "" {
		t.Errorf("said %q", said)
	}
	put(t, top, "data/local.db-wal", "pages\n")
	if said := around(t, "s", top, "python3 -c 'import shutil; shutil.rmtree(\"da\" + \"ta\")'"); !strings.Contains(said, "data/local.db, data/local.db-wal.") {
		t.Errorf("said %q", said)
	}
}

func TestDiskNearlyFull(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch start")
	old := spareDisk
	spareDisk = 1 << 62
	t.Cleanup(func() { spareDisk = old })
	put(t, top, "late.txt", "written when the disk was full\n")
	if said := around(t, "s", top, "touch x"); !strings.Contains(said, "are not copied") {
		t.Fatalf("said %q", said)
	}
	if said := around(t, "s", top, "rm late.txt"); said != "" { // told once an hour, and nothing was kept
		t.Fatal(said)
	}
	said := around(t, "s", top, "rm .env")
	restore(t, said)
	if got := text(t, filepath.Join(top, ".env")); got != "TOKEN=first\n" {
		t.Fatal(got)
	}
}

func TestLimits(t *testing.T) {
	top := shop(t)
	put(t, top, "big.bin", string(bytes.Repeat([]byte("x"), largest+1)))
	Before(Event{Session: "s", Command: "make", Cwd: top})
	kept, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "shop-*", "files", "*"))
	names := ""
	for _, path := range kept {
		names += filepath.Base(path) + " "
	}
	if names != ".env app.ts data notes.txt " {
		t.Fatal(names)
	}
}

func TestSweep(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "rm .env")
	stores, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*"))
	taken, _ := filepath.Glob(filepath.Join(stores[0], "shop-*", "taken", "*"))
	if len(taken) != 1 {
		t.Fatal(taken)
	}
	age := func(by time.Duration) {
		at := time.Now().Add(-by)
		os.Chtimes(taken[0], at, at)
		os.Remove(filepath.Join(stores[0], ".swept"))
		sweep(stores[0])
	}
	cutOff := filepath.Join(stores[0], "old-1") // no record, only files
	put(t, cutOff, "files/x", "x\n")
	long := time.Now().Add(-15 * 24 * time.Hour)
	os.Chtimes(cutOff, long, long)
	age(13 * 24 * time.Hour)
	if _, err := os.Stat(taken[0]); err != nil {
		t.Fatal("gone too soon")
	}
	if _, err := os.Stat(cutOff); err == nil {
		t.Fatal("copies without a record stay for ever")
	}
	age(15 * 24 * time.Hour)
	if _, err := os.Stat(taken[0]); err == nil {
		t.Fatal("still there")
	}
}

// limit sets one for a test.
func limit(t *testing.T, what *int64, to int64) {
	old := *what
	*what = to
	t.Cleanup(func() { *what = old })
}

// marks are the files that say when the copies were last swept, set to that long ago.
func marks(t *testing.T, ago time.Duration) string {
	t.Helper()
	found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", ".swept"))
	if len(found) != 1 {
		t.Fatal(found)
	}
	at := time.Now().Add(-ago)
	os.Chtimes(found[0], at, at)
	return filepath.Dir(found[0])
}

// An agent was told that these stay for two weeks. When they are too many all the same, the
// largest go: the ones left are as many as can be.
func TestTheLargestLossGoesFirst(t *testing.T) {
	top := shop(t)
	limit(t, &promised, 60000)
	said := map[string]string{}
	for name, size := range map[string]int{"a": 3000, "b": 60000, "c": 30000, "d": 3000} {
		put(t, top, name+".csv", strings.Repeat(name, size))
		said[name] = around(t, "s", top, "python3 -c 'import glob, os; [os.remove(f) for f in glob.glob(\"*.csv\")]'")
		if !strings.Contains(said[name], "kept for two weeks") {
			t.Fatalf("%s: %q", name, said[name])
		}
	}
	sweep(marks(t, 0))
	for name, left := range map[string]bool{"a": true, "b": false, "c": true, "d": true} {
		_, err := os.Stat(strings.Trim(back.FindStringSubmatch(said[name])[1], "sh '"))
		if (err == nil) != left {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// Copies that can be made again go first, then the losses nobody was told of; those of a
// checkout where a file is gone unseen stay longer, and at a command that runs nothing goes.
func TestWhatGoesFirst(t *testing.T) {
	base := filepath.Dir(shop(t))
	now := time.Now()
	put(t, base, "copies/x", "")
	store := filepath.Join(base, "copies", "store")
	for name, state := range map[string]string{
		"idle":   `{"top":"` + base + `/shop","files":{"app.ts":{"s":1000}}}`,
		"orphan": `{"top":"` + base + `/shop","files":{"gone.txt":{"s":1000}}}`,
		"recent": `{"top":"` + base + `/shop","files":{"app.ts":{"s":1000}}}`,
		"atwork": fmt.Sprintf(`{"top":"%s/shop","files":{},"busy":[{"by":"s","command":"make","from":%d}]}`, base, now.UnixNano()),
		"locked": `{"top":"` + base + `/shop","files":{"app.ts":{"s":1000}}}`,
	} {
		put(t, store, name+"/files/x", strings.Repeat("x", map[string]int{"idle": 4000, "orphan": 800}[name]+100))
		put(t, store, name+"/state.json", state)
		at := now.Add(-3 * time.Hour)
		if name == "recent" {
			at = now
		}
		os.Chtimes(filepath.Join(store, name, "state.json"), at, at)
	}
	put(t, store, "idle/taken/1-quiet/files/y", strings.Repeat("y", 2000))
	put(t, store, "idle/"+givenUp+"/left", "by a sweep that was cut off")
	free := lock(filepath.Join(store, "locked", "lock"), 0)
	defer free()
	for _, c := range []struct {
		most int64
		left string
	}{
		{7300, "atwork idle locked orphan quiet recent"},
		{7000, "atwork locked orphan quiet recent"},
		{3000, "atwork locked orphan recent"},
		{1000, "atwork locked recent"},
		{290, "atwork locked"},
		{10, "atwork locked"},
	} {
		limit(t, &ceiling, c.most)
		sweep(store)
		var have []string
		for _, name := range []string{"atwork", "idle", "locked", "orphan", "quiet", "recent"} {
			path := filepath.Join(store, name, "files", "x")
			if name == "quiet" {
				path = filepath.Join(store, "idle", "taken", "1-quiet", "files", "y")
			}
			if _, err := os.Stat(path); err == nil {
				have = append(have, name)
			}
		}
		if got := strings.Join(have, " "); got != c.left {
			t.Fatalf("at most %d: %q are left, want %q", c.most, got, c.left)
		}
	}
}

// No command waits for a sweep, and with too many copies there is not one at every command.
func TestWhenItSweeps(t *testing.T) {
	top := shop(t)
	swept := 0
	tidy = func(string) { swept++ }
	for i, step := range []struct {
		ago  time.Duration
		size string
		want int
	}{
		{0, "", 1}, // there has been none
		{59 * time.Minute, "", 1},
		{61 * time.Minute, "", 2},
		{0, "9000", 2},
		{9 * time.Minute, "9000", 2},
		{11 * time.Minute, "9000", 3},
		{11 * time.Minute, "7000", 3},
	} {
		if i > 0 {
			store := marks(t, step.ago)
			if step.size != "" {
				limit(t, &ceiling, 8000)
				os.WriteFile(filepath.Join(store, ".size"), []byte(step.size), 0o600)
			}
		}
		Before(Event{Session: "s", Command: "make", Cwd: top})
		Before(Event{Session: "s", Command: "make", Cwd: top})
		if swept != step.want {
			t.Fatalf("%d: swept %d times, want %d", i, swept, step.want)
		}
	}
}

// A copy that is being made has the time of its file, which can be years ago.
func TestSweepLeavesACopyThatIsBeingMade(t *testing.T) {
	store := t.TempDir()
	dir := filepath.Join(store, "shop-1")
	put(t, dir, ".new-1", "half of it")
	when := time.Now().Add(-400 * 24 * time.Hour)
	if err := os.Chtimes(filepath.Join(dir, ".new-1"), when, when); err != nil {
		t.Fatal(err)
	}
	there := func() bool { _, err := os.Lstat(filepath.Join(dir, ".new-1")); return err == nil }
	free := lock(filepath.Join(dir, "lock"), 0)
	if sweep(store); !there() {
		t.Error("removed while a hook was at work")
	}
	free()
	if sweep(store); there() {
		t.Error("left there")
	}
}

// A sweep runs beside the commands, so it can come upon one that is copying.
func TestSweepLeavesACommandAlone(t *testing.T) {
	top := shop(t)
	tidy = func(string) {}
	around(t, "s", top, "touch x")
	store := filepath.Dir(marks(t, 0) + "/.swept")
	dir := folder(store, top)
	old := time.Now().Add(-stays - time.Hour)
	idle := func() {
		os.Remove(filepath.Join(dir, "taken"))
		if err := os.Chtimes(filepath.Join(dir, "state.json"), old, old); err != nil {
			t.Fatal(err)
		}
	}
	idle()
	free := lock(filepath.Join(dir, "lock"), 0)
	sweep(store)
	if _, err := os.Stat(filepath.Join(dir, "files", ".env")); err != nil {
		t.Fatal("removed the copies of a command at work")
	}
	free()
	around(t, "s", top, "touch x")
	if giveUp(dir, old, dir, dir+"-gone") {
		t.Fatal("removed the copies that a command has just made")
	}
	idle()
	free = lock(filepath.Join(dir, "lock"), 0)
	next := make(chan func())
	go func() { next <- lock(filepath.Join(dir, "lock"), waiting) }()
	time.Sleep(50 * time.Millisecond) // it waits for the lock, and the folder goes meanwhile
	os.Rename(dir, dir+"-gone")
	free()
	if free = <-next; free == nil || lock(filepath.Join(dir, "lock"), 0) != nil {
		t.Fatal("the command that waited holds no lock that counts")
	}
	free()
	os.RemoveAll(dir)
	os.Rename(dir+"-gone", dir)
	sweep(store)
	if left, _ := filepath.Glob(filepath.Join(store, "*shop*")); len(left) > 0 {
		t.Fatalf("left %v", left)
	}
	if name := filepath.Base(folder(store, "/work/"+givenUp)); strings.HasPrefix(name, givenUp) {
		t.Fatalf("a checkout has the name of what is removed: %s", name)
	}
}

// A loss the agent was told of is the only copy there is. Those of a project that is still
// there can be made again, however new they are.
func TestCeilingKeepsLosses(t *testing.T) {
	top := shop(t)
	put(t, top, "lost.csv", strings.Repeat("l", 3000)+"\n")
	said := around(t, "s", top, "python3 -c 'import glob, os; [os.remove(f) for f in glob.glob(\"*.csv\")]'")
	other := filepath.Join(filepath.Dir(top), "other")
	put(t, other, "start.txt", "start\n")
	shell(t, other, "git init -q")
	put(t, other, "new.csv", strings.Repeat("n", 7000)+"\n")
	around(t, "s", other, "touch x")
	limit(t, &ceiling, 6000)
	marks(t, time.Hour)
	around(t, "s", top, "touch x")
	if left, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "other-*", "files")); len(left) != 0 {
		t.Error("nothing was given up")
	}
	restore(t, said)
	if got := text(t, filepath.Join(top, "lost.csv")); len(got) != 3001 {
		t.Fatalf("%d bytes back", len(got))
	}
}

// The copies of the project at work are the only ones once the command has run.
func TestCeilingKeepsTheProjectAtWork(t *testing.T) {
	top := shop(t)
	put(t, top, "lost.csv", strings.Repeat("l", 7900)+"\n")
	around(t, "s", top, "python3 -c 'import glob, os; [os.remove(f) for f in glob.glob(\"*.csv\")]'")
	limit(t, &ceiling, 10)
	for _, after := range []bool{true, false} { // and for an agent with no hook after
		put(t, top, ".env", "TOKEN=first\n")
		ev := Event{Session: "s", Command: "python3 tidy.py", Cwd: top}
		Before(ev)
		os.Remove(filepath.Join(top, ".env"))
		marks(t, time.Hour)
		if !after {
			ev.Command = "touch x"
			Before(ev)
		}
		said := After(ev)
		if !strings.Contains(said, ".env") {
			t.Fatalf("after %v: said %q", after, said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, ".env")); got != "TOKEN=first\n" {
			t.Fatalf("after %v: %q", after, got)
		}
	}
}

func TestStoreOfSomebodyElse(t *testing.T) {
	top := shop(t)
	Before(Event{Session: "s", Command: "make", Cwd: top})
	stores, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*"))
	os.Chmod(stores[0], 0o777)
	put(t, top, "secret.txt", "s\n")
	ev := Event{Session: "s", Command: "make", Cwd: top}
	Before(ev)
	if found, _ := filepath.Glob(filepath.Join(stores[0], "shop-*", "files", "secret.txt")); len(found) != 0 {
		t.Fatal("copied to a folder others can write to")
	}
	if first, again := After(ev), After(ev); !strings.Contains(first, "are not copied") || again != "" {
		t.Fatalf("said %q, then %q", first, again)
	}
	os.Chmod(stores[0], 0o755)
	if said := around(t, "s", top, "rm .env"); !strings.Contains(said, ".env") {
		t.Fatalf("a folder others could only read: said %q", said)
	}
	if info, err := os.Stat(stores[0]); err != nil || info.Mode().Perm() != 0o700 {
		t.Fatal(info, err)
	}
	os.RemoveAll(stores[0])
	os.Symlink(top, stores[0])
	Before(Event{Session: "s", Command: "make", Cwd: top})
	if _, err := os.Stat(filepath.Join(top, "README")); err == nil {
		t.Fatal("followed a link")
	}
	t.Setenv(Switch, "off")
	os.RemoveAll(filepath.Join(filepath.Dir(top), "state"))
	if _, err := open(); err == nil || After(ev) != "" {
		t.Fatal("not off")
	}
}

func TestReads(t *testing.T) {
	for _, command := range []string{"ls -la", "cd /x && git log --oneline -3 | head", "rg foo src 2>/dev/null", "git -C /x status 2>&1", "A=$(cat x); echo $A", "sed -n 1,20p x", "find . -name x", "gh pr view 3 --json state"} {
		if !Reads(command) {
			t.Errorf("%s: reads", command)
		}
	}
	for _, command := range []string{"rm x", "echo a >x", "git checkout .", "git status; make", "echo $(rm x)", "sed -i s/a/b/ x", "find . -delete", "find . -exec rm {} +", "find . $X", "sort -o x x", "sort -uo x y", "f() { ls; }; f", "$X", "cat x | tee y", "xxd -r dump x", "git diff --output=x", "gh repo clone a/b", "ls &>x", "if true; then rm x; fi", "ls ("} {
		if Reads(command) {
			t.Errorf("%s: may write", command)
		}
	}
}

func TestScratchFolder(t *testing.T) {
	top := shop(t)
	clone := filepath.Join(filepath.Dir(top), "work/tmp/clone")
	shell(t, top, "mkdir -p ../work/tmp && git clone -q . ../work/tmp/clone && echo 'half a day' >../work/tmp/clone/fix.ts")
	if said := around(t, "s", clone, "python3 -c 'import os; os.remove(\"fix\" + \".ts\")'"); !strings.Contains(said, "fix.ts") {
		t.Fatalf("said %q", said)
	}
	put(t, clone, "fix.ts", "half a day\n")
	if said := around(t, "s", top, "rm -rf "+clone); said != "" {
		t.Fatal(said)
	}
	found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "clone-*", "taken", "*-quiet", "files", "fix.ts"))
	if len(found) != 1 {
		t.Fatal("it was not kept: ", found)
	}
}

// "2>/dev/null" next to a delete names a folder of the kernel's, which holds nobody's work.
func TestKernelFoldersAreNotCopied(t *testing.T) {
	store := t.TempDir()
	if got, _ := places(store, Event{Session: "s", Command: "rm -f x 2>/dev/null; rm -rf /sys/class /proc/self /dev/shm", Cwd: "/dev"}); len(got) != 0 {
		t.Errorf("got %v", got)
	}
	if got, _ := places(store, Event{Session: "s", Command: "rm -rf /usr/share 2>/dev/null", Cwd: "/"}); len(got) != 1 {
		t.Errorf("got %v", got)
	}
}

func TestScratch(t *testing.T) {
	home, _ := filepath.EvalSymlinks(os.Getenv("HOME"))
	if where := keep.Here(); where.Home != home {
		t.Skip("no home folder")
	}
	for path, want := range map[string][2]bool{
		"/tmp": {true, true}, "/var/tmp/x": {true, true}, "/dev": {true, true}, "/sys/class/net": {true, true}, "/run/media/me/disk": {false, false}, "/devices": {false, false}, home + "/.cache/x/y": {true, true}, home + "/.cache": {true, true}, home + "/Library/Caches": {true, true}, home + "/jobs/1/tmp/clone": {true, false}, home + "/code/app": {false, false},
	} {
		if is, idle := scratch(path); [2]bool{is, idle} != want {
			t.Errorf("%s: %v %v", path, is, idle)
		}
	}
}

// A quiet loss is not told of by the next command either.
func TestQuietStaysQuiet(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch start")
	for range 3 {
		said := around(t, "s", top, "echo draft >draft.md") + around(t, "s", top, "rm draft.md") + around(t, "s", top, "touch x")
		if said != "" {
			t.Fatal(said)
		}
	}
}

// Outside any checkout there is only what a delete names.
func TestDeletedOutsideACheckout(t *testing.T) {
	for i, c := range []struct{ command, lost string }{
		{"rm -rf ~/keys", "in HOME/keys: a.txt, sub/b.txt."},
		{"rm ~/keys/a.txt", "in HOME/keys: a.txt."},
		{"cd ~/keys && ls | xargs rm -rf --", "in HOME/keys: a.txt, sub/b.txt."},
		{"rm -rf ../keys/*", "in HOME/keys: a.txt, sub/b.txt."},
		{"find $HOME/keys -type f -delete", "in HOME/keys: a.txt, sub/b.txt."},
		{"rm -r ~/keys/sub; true ~/keys/a.txt", "in HOME/keys/sub: b.txt."},
		{"shred -u ~/keys/a.txt || rm ~/keys/a.txt", "in HOME/keys: a.txt."},
		{"rm -rf ~/work/tmp/x", ""},
		{"rm ~/'my keys/c.txt'; true ~/my\\ keys/d.txt", "in HOME/my keys: c.txt."},
		{"rm -f ~/keys/none.txt", ""},
		{"rm -rf ~/keys/node_modules", ""},
	} {
		t.Run(strconv.Itoa(i), func(t *testing.T) {
			top := shop(t)
			home := filepath.Dir(top)
			for name, text := range map[string]string{"keys/a.txt": "first\n", "keys/sub/b.txt": "second\n", "keys/node_modules/x.js": "again\n", "my keys/c.txt": "third\n", "work/tmp/x/y": "z\n"} {
				put(t, home, name, text)
			}
			if i%2 == 1 { // a home folder that is a checkout itself
				shell(t, home, "git init -q")
			}
			time.Sleep(tick) // or the files look like the work of the session that starts now
			said := around(t, "s", top, c.command)
			if want := strings.ReplaceAll(c.lost, "HOME", home); !strings.Contains(said, want) || want == "" && said != "" {
				t.Fatalf("%s: said %q\n%s", c.command, said, shell(t, home, "find copies keys; cat copies/*/*/state.json; cat state/hov-guard/* || true"))
			}
			restore(t, said)
			if a, b := text(t, filepath.Join(home, "keys/a.txt")), text(t, filepath.Join(home, "keys/sub/b.txt")); a != "first\n" || b != "second\n" {
				t.Fatal(a, b)
			}
			left, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "keys_*", "files"))
			if len(left) != 0 {
				t.Fatal("copies of what was not lost stay: ", left)
			}
		})
	}
}

func TestMadeOutsideACheckout(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	put(t, home, "plain/letter.txt", "written last week\n")
	time.Sleep(2 * tick)
	around(t, "s", filepath.Join(home, "plain"), "echo 'print(1)' >probe.py")
	if said := around(t, "s", filepath.Join(home, "plain"), "rm probe.py"); said != "" {
		t.Errorf("said %q", said)
	}
	if said := around(t, "s", filepath.Join(home, "plain"), "rm letter.txt"); !strings.Contains(said, "letter.txt") {
		t.Errorf("said %q", said)
	}
}

// An agent can write a file before it runs anything. What only came there then is not its own.
func TestJustBeforeTheFirstCommand(t *testing.T) {
	top := shop(t)
	early = 10 * time.Minute
	plain := filepath.Join(filepath.Dir(top), "plain")
	put(t, plain, "probe.py", "print(1)\n")
	put(t, plain, "letter.txt", "written last week\n")
	then := time.Now().Add(-7 * 24 * time.Hour)
	if err := os.Chtimes(filepath.Join(plain, "letter.txt"), then, then); err != nil {
		t.Fatal(err)
	}
	time.Sleep(2 * tick)
	if said := around(t, "s", plain, "rm probe.py"); said != "" {
		t.Errorf("said %q", said)
	}
	if said := around(t, "s", plain, "rm letter.txt"); !strings.Contains(said, "letter.txt") {
		t.Errorf("said %q", said)
	}
}

// Some agents have no hook after a command: the next one finds what the last one did.
func TestNoHookAfter(t *testing.T) {
	top := shop(t)
	alone := func(command string) {
		Before(Event{Session: "a", Command: command, Cwd: top})
		time.Sleep(2 * tick)
		shell(t, top, command)
		time.Sleep(2 * tick)
	}
	alone("echo 'print(1)' >probe.py")
	alone("rm probe.py")
	alone("sh -c :")
	if said := around(t, "b", top, "sh -c :"); said != "" {
		t.Errorf("its own file: said %q", said)
	}
	alone("sh -c \"find . -name 'notes*' -delete\"")
	alone("sh -c :")
	if said := around(t, "b", top, "sh -c :"); said != "" {
		t.Errorf("another session was told: %q", said)
	}
	if said := around(t, "a", top, "sh -c :"); !strings.Contains(said, "notes.txt") {
		t.Errorf("said %q", said)
	}
}

// A sandbox can leave an empty .git behind.
func TestEmptyGitFolder(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	put(t, home, "work/keys/a.txt", "first\n")
	os.Mkdir(filepath.Join(home, "work/.git"), 0o700)
	time.Sleep(tick)
	restore(t, around(t, "s", filepath.Join(home, "work"), "rm keys/a.txt"))
	if text(t, filepath.Join(home, "work/keys/a.txt")) != "first\n" {
		t.Fatal("not back")
	}
}

// Only the part of a command that moves the file says so.
func TestMovedIsNotLost(t *testing.T) {
	for command, want := range map[string]string{
		"mv notes.txt ../elsewhere.txt":                                                                      "",
		"for f in notes.txt; do mv \"$f\" ../; done":                                                         "",
		"find . -name notes.txt | xargs -I{} mv {} ../":                                                      "",
		"python3 - <<'E'\nimport shutil\nshutil.move('notes.txt', '../n.txt')\nE":                            "",
		"mv ../shop/app.ts HOME/a.ts && rm .env":                                                             ".env",
		"mv HOME/shop/app.ts HOME/a.ts && git clean -qfd":                                                    "notes.txt",
		"mv app.ts ../a.ts && rm .env":                                                                       ".env",
		"for f in app.ts; do mv \"$f\" ../; done; rm .env":                                                   ".env",
		"git commit -qm 'move on' --allow-empty && rm .env":                                                  ".env",
		"echo rename notes.txt >/dev/null; python3 -c 'import os; os.rename(\"app.ts\", \"../a\")'; rm .env": ".env",
	} {
		top := shop(t)
		command = strings.ReplaceAll(command, "HOME", filepath.Dir(top))
		if said := around(t, "s", top, command); !strings.Contains(said, want) || want == "" && said != "" || strings.Contains(said, "app.ts") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestMovedAndLost(t *testing.T) {
	for command, want := range map[string]string{
		"for f in a-1.txt a-2.txt; do mv \"$f\" backup; done":                                    "a-1.txt",
		"mv a-1.txt backup; mv a-2.txt backup":                                                   "a-1.txt",
		"for f in a-*.txt; do mv \"$f\" \"${f%-*}.txt\"; done":                                   "a-1.txt",
		"python3 -c 'import os,glob\nfor f in sorted(glob.glob(\"a-*\")): os.replace(f, \"a\")'": "a-1.txt",
		"mv data old && rm -rf old":                                                              "data/local.db",
		"mkdir HOME/k; mv data HOME/k/d && git status -s && rm -rf HOME/k/*":                     "data/local.db",
		"mv notes.txt HOME/n.txt; rm HOME/n.txt":                                                 "notes.txt",
		// Where these went, nobody can say, or it is there.
		"mv notes.txt n.txt && gzip n.txt":                           "",
		"mv notes.txt \"$(mktemp -d)/\"":                             "",
		"mkdir HOME/x; for f in a-*.txt; do mv \"$f\" HOME/x/; done": "",
		"mkdir HOME/x; D=HOME/x; mv a-1.txt a-2.txt \"$D\"":          "",
		"mkdir x; mv a-1.txt x/; mv a-2.txt HOME/":                   "",
		"mv notes.txt n.txt && echo more >>n.txt":                    "",
		"mv data HOME/old && mv HOME/old HOME/older":                 "",
		"mkdir HOME/k; mv data HOME/k/d && rm -rf HOME/k/other*":     "",
	} {
		top := shop(t)
		put(t, top, "a-1.txt", "the first of the two\n")
		put(t, top, "a-2.txt", "and the second one\n")
		command = strings.ReplaceAll(command, "HOME", filepath.Dir(top))
		said := around(t, "s", top, command)
		if want == "" && said != "" || !strings.Contains(said, want) || want != "" && strings.Contains(said, "a-2.txt") {
			t.Errorf("%s: said %q", command, said)
			continue
		}
		if want != "" {
			restore(t, said)
			if _, err := os.Stat(filepath.Join(top, want)); err != nil {
				t.Errorf("%s: %v", command, err)
			}
		}
	}
}

// An edit of one line that a command takes out whole, without a word from Git.
func TestASmallEditUndone(t *testing.T) {
	for _, command := range []string{
		"git show HEAD:app.ts >app.ts",
		"git archive HEAD app.ts | tar x",
		"git diff app.ts | patch -R -s -p1",
	} {
		top := shop(t)
		said := around(t, "s", top, command)
		if !strings.Contains(said, "app.ts") {
			t.Errorf("%s: said %q", command, said)
			continue
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "app.ts")); !strings.Contains(got, "five") {
			t.Errorf("%s: %q", command, got)
		}
	}
	top := shop(t)
	if said := around(t, "s", top, "sed -i 's/five, not/five and six, not/' app.ts"); said != "" {
		t.Errorf("an edit of the edit: %q", said)
	}
}

// Files come back in the checkout, not where a link leads that has taken the place of a
// folder, and with the permissions they and their folders had.
func TestRestoreIsExact(t *testing.T) {
	mode := func(path string) os.FileMode {
		info, err := os.Lstat(path)
		if err != nil {
			t.Fatal(err)
		}
		return info.Mode()
	}
	top := shop(t)
	home := filepath.Dir(top)
	put(t, home, "shared/local.db", "somebody else's")
	put(t, top, "data/deep/key.pem", "secret\n")
	shell(t, top, "chmod 700 data && chmod 750 data/deep && chmod 400 data/deep/key.pem")
	restore(t, around(t, "s", top, "rm -rf data && ln -s ../shared data"))
	if a, b := text(t, filepath.Join(home, "shared/local.db")), text(t, filepath.Join(top, "data/local.db")); a != "somebody else's" || !strings.Contains(b, "orders") {
		t.Fatal(a, b)
	}
	if a, b, c := mode(filepath.Join(top, "data")), mode(filepath.Join(top, "data/deep")), mode(filepath.Join(top, "data/deep/key.pem")); a != os.ModeDir|0o700 || b != os.ModeDir|0o750 || c != 0o400 {
		t.Fatal(a, b, c)
	}

	// The folder itself, outside a checkout.
	put(t, home, "keys/a.pem", "secret\n")
	shell(t, home, "chmod 700 keys && ln -s keys link")
	time.Sleep(2 * tick) // what a session made itself is not told of
	restore(t, around(t, "other", home, "rm -rf ~/keys && ln -s shared ~/keys"))
	if a := mode(filepath.Join(home, "keys")); a != os.ModeDir|0o700 || text(t, filepath.Join(home, "keys/a.pem")) != "secret\n" {
		t.Fatal(a)
	}
	if left, _ := os.ReadDir(filepath.Join(home, "shared")); len(left) != 1 {
		t.Fatal("written through the link: ", left)
	}
	time.Sleep(2 * tick)
	restore(t, around(t, "another", home, "rm link/a.pem"))
	if a := mode(filepath.Join(home, "link")); a&os.ModeSymlink == 0 || text(t, filepath.Join(home, "keys/a.pem")) != "secret\n" {
		t.Fatal("the folder was a link before: ", a)
	}
}

// Without a hook after a command, the next delete in the same folder comes before anybody has
// looked at what the last one took.
func TestTwoDeletesOutsideACheckout(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	put(t, home, "keys/a.txt", "first\n")
	put(t, home, "keys/b.txt", "second\n")
	for _, command := range []string{"rm ~/keys/a.txt", "rm ~/keys/b.txt", "rm -f ~/keys/none.txt"} {
		Before(Event{Session: "a", Command: command, Cwd: top})
		shell(t, top, command)
	}
	kept, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "keys_*", "taken", "*", "files", "*.txt"))
	if len(kept) != 2 {
		t.Fatal("kept: ", kept)
	}
}

// What a command only looks at is not copied: it can be a key.
func TestOnlyWhatIsDeletedIsCopied(t *testing.T) {
	for command, want := range map[string]string{
		"rm -f nothing.o && cat ~/keys/a.txt":                      "",
		"rm notes.txt; ssh -i ~/keys/a.txt host":                   "",
		"ls ~/keys; rm ~/keys/a.txt":                               "a.txt",
		"cd ~/keys && rm a.txt":                                    "a.txt",
		"(cd /tmp && ls); cd ~; rm keys/a.txt":                     "a.txt",
		"cd \"\"; cd $X; cd; cd -- ~/keys; rm a.txt":               "a.txt",
		"D=~/keys; rm -rf \"$D\"":                                  "a.txt b.txt",
		"for f in ~/keys/a.txt; do rm $f; done":                    "a.txt b.txt",
		"ls ~/keys/a.txt | while read f; do rm $f; done":           "a.txt b.txt",
		"wipe() { rm -rf \"$1\"; }; wipe ~/keys":                   "a.txt b.txt",
		"python3 -c 'import shutil; shutil.rmtree(\"HOME/keys\")'": "a.txt b.txt",
	} {
		top := shop(t)
		home := filepath.Dir(top)
		put(t, home, "keys/a.txt", "first\n")
		put(t, home, "keys/b.txt", "second\n")
		Before(Event{Session: "s", Command: strings.ReplaceAll(command, "HOME", home), Cwd: top})
		found, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "keys_*", "files", "*"))
		var names []string
		for _, path := range found {
			names = append(names, filepath.Base(path))
		}
		if got := strings.Join(names, " "); got != want && !(want == "a.txt b.txt" && got == "a.txt") {
			t.Errorf("%s: copied %q", command, got)
		}
	}
}

// The settings of a checkout can name programs, and the checkout can be somebody else's.
func TestRunsNothingOfTheCheckout(t *testing.T) {
	top := shop(t)
	shell(t, top, `git worktree add -q ../tree; echo '* filter=x' >.git/info/attributes; for one in filter.x.clean filter.x.process core.fsmonitor gpg.program; do git config $one 'touch ../ran; cat'; done
		git config filter.x.required true; git config log.showSignature true; touch app.ts ../tree/app.ts; rm -f ../ran; echo x >>../tree/app.ts`)
	for _, at := range []string{top, filepath.Join(filepath.Dir(top), "tree")} {
		Before(Event{Session: "s", Command: "rm app.ts", Cwd: at})
		os.Remove(filepath.Join(at, "app.ts"))
		if said := After(Event{Session: "s", Command: "rm app.ts", Cwd: at}); !strings.Contains(said, "app.ts") {
			t.Errorf("%s: said %q", at, said)
		}
	}
	// One that Git has no way to turn off: nothing is copied then.
	shell(t, top, "git config filter.a=b.clean 'touch ../ran; cat'; echo '* filter=a=b' >.git/info/attributes; echo x >>notes.txt; touch app.ts; rm -f ../ran")
	around(t, "s", top, "sh -c :")
	if _, err := os.Stat(filepath.Join(filepath.Dir(top), "ran")); err == nil {
		t.Fatal("it ran a program of the checkout")
	}
}

// The settings can be anywhere Git finds them.
func TestRunsNothingFromElsewhere(t *testing.T) {
	for name, prepare := range map[string]string{
		"a linked file":       "mv .git/config ../c && ln -s ../../c .git/config",
		"a linked folder":     "mv .git ../g && ln -s ../g .git",
		"after a lot of text": "{ yes '# nothing' | head -c 6000000; cat .git/config; } >../c && mv ../c .git/config",
		"an included file":    "mv .git/config ../c && printf '[include]\n\tpath = ../../c\n' >.git/config",
		"for one worktree":    "git config extensions.worktreeConfig true && git config --worktree filter.x.smudge cat",
		"a common folder":     "mv .git ../g && mkdir .git && cp ../g/HEAD ../g/index .git && echo ../../g >.git/commondir",
	} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			shell(t, top, `echo 'app.ts filter=x' >.git/info/attributes; git config filter.x.clean 'touch ../ran; cat'; `+prepare+`; rm -f ../ran; touch app.ts`)
			Before(Event{Session: "s", Command: "rm app.ts", Cwd: top})
			os.Remove(filepath.Join(top, "app.ts"))
			said := After(Event{Session: "s", Command: "rm app.ts", Cwd: top})
			if _, err := os.Stat(filepath.Join(filepath.Dir(top), "ran")); err == nil {
				t.Fatal("it ran a program of the checkout")
			}
			if !strings.Contains(said, "app.ts") {
				t.Errorf("said %q", said)
			}
		})
	}
}

// The hook after a command that goes on in the background comes before the command is done.
func TestInTheBackground(t *testing.T) {
	top := shop(t)
	home := filepath.Dir(top)
	put(t, home, "keys/a.txt", "first\n")
	time.Sleep(2 * tick)
	ev := Event{Session: "s", Command: "sleep 1; rm -r ~/keys", Cwd: top, Goes: true}
	Before(ev)
	if said := After(ev); said != "" {
		t.Fatalf("said %q", said)
	}
	shell(t, home, "rm -r keys")
	restore(t, around(t, "s", home, "rm -rf ~/keys"))
	if got := text(t, filepath.Join(home, "keys/a.txt")); got != "first\n" {
		t.Fatal(got)
	}
}

// A file that comes back changed is copied then, not at the next command.
func TestCopiedAgainAtOnce(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "sh -c :")
	Before(Event{Session: "s", Command: "rm .env", Cwd: top})
	os.Remove(filepath.Join(top, ".env"))
	put(t, top, ".env", "TOKEN=second, and longer\n")
	After(Event{Session: "s", Command: "rm .env", Cwd: top})
	kept, _ := filepath.Glob(filepath.Join(os.Getenv(Switch), "hov-guard-*", "shop-*", "files", ".env"))
	if len(kept) != 1 || text(t, kept[0]) != "TOKEN=second, and longer\n" {
		t.Fatal(kept, shell(t, filepath.Dir(top), "find copies -name '.env*' | xargs head"))
	}
}

// A long pipe is read once, not once more for each of its parts.
func TestLongPipe(t *testing.T) {
	command := "cat ~/keys/a.txt" + strings.Repeat(" | grep x", 300) + " | xargs rm"
	if all := parts(command); len(all) > 400 {
		t.Errorf("%d parts", len(all))
	}
	paths := Event{Command: command, Cwd: "/"}.doomed()
	if len(paths) > 10 || !slices.ContainsFunc(paths, func(path string) bool { return strings.HasSuffix(path, "/keys/a.txt") }) {
		t.Errorf("%q", paths)
	}
}

// Many lost files of one size, and as many others of that size still there.
func TestManyOfOneSize(t *testing.T) {
	top := shop(t)
	shell(t, top, "mkdir -p data/a data/b && for i in $(seq 1000 1400); do echo $i >data/a/$i; echo x$i | cut -c1-4 >data/b/$i; done; cp data/a/1000 data/b/copy")
	defer func(was time.Duration) { working = was }(working)
	working = time.Minute // on a busy machine
	said := around(t, "s", top, "rm -rf data/a")
	if !strings.Contains(said, "data/a/1001") || strings.Contains(said, "data/a/1000,") {
		t.Errorf("said %q", said)
	}
}

// Two agents share a checkout. One writes a file again without the lines that the other added
// and did not commit: most of the file is as it was, and yet all of that work is gone.
// What another agent's command took out of an edit is kept, also where it can be meant and
// nobody is told. When Git put the file back as it is committed, that is told.
func TestAnotherAgentsEditKept(t *testing.T) {
	const as = "export GIT_AUTHOR_NAME=dev GIT_AUTHOR_EMAIL=dev@example.com GIT_COMMITTER_NAME=dev GIT_COMMITTER_EMAIL=dev@example.com; "
	const upstream = as + "git switch -qc up; perl -pi -e 's/^line 50$/line fifty/' shop.py; git commit -qam up; git switch -q -; "
	long := "price = 30\n"
	for i := range 60 {
		long += fmt.Sprintf("line %d\n", i)
	}
	for _, one := range []struct {
		name, setup, edit, then, now string
		told                         bool
	}{
		{name: "one line changed again", edit: "s/price = 30/price = 98765/", then: "perl -pi -e 's/98765/2/' *.py"},
		{name: "lines changed again", edit: "s/^line (.)$/cake $1/", then: "perl -pi -e 's/^cake/soup/' *.py"},
		{name: "a commit and a reset in one", edit: "s/price = 30/price = 98765/", then: "echo a > a; git add a; git commit -qm a; git reset -q --hard"},
		{name: "a line taken out, a commit and a reset", edit: "s/^line 7\n//", then: "echo a > a; git add a; git commit -qm a; git reset -q --hard"},
		{name: "a line taken out, a commit and other work", edit: "s/^line 7\n//", then: "echo a > a; git add a; git commit -qm a; git checkout -q -- $(echo shop).py; echo more >> $(echo shop).py"},
		{name: "only the indent", edit: "s/^line 7/    line 7/", then: "git checkout -q -- $(echo shop).py", told: true},
		{name: "a pull", setup: upstream, edit: "s/price = 30/price = 98765/", then: "git rebase -q --autostash up", now: "price = 98765"},
		{name: "a switch with a stash", setup: upstream, edit: "s/price = 30/price = 98765/", then: "git stash -q; git switch -q up; git stash pop -q", now: "price = 98765"},
		{name: "a pull that takes a line out", setup: strings.Replace(upstream, "s/^line 50$/line fifty/", "s/^line 50\\n//", 1), edit: "s/price = 30/price = 98765/", then: "git rebase -q --autostash up", now: "price = 98765"},
		{name: "a pull that writes a line anew", setup: strings.Replace(upstream, "line fifty", "gone()", 1), edit: "s/price = 30/price = 98765/", then: "git stash -q; git merge -q up; git stash pop -q", now: "price = 98765"},
		{name: "the old line somewhere else", edit: "s/price = 30/price = 98765/", then: "echo 'price = 30' >> $(echo shop).py", now: "price = 98765"},
	} {
		t.Run(one.name, func(t *testing.T) {
			top := shop(t)
			put(t, top, "shop.py", long)
			shell(t, top, as+"export GIT_COMMITTER_DATE=2026-01-01T00:00:00Z; git add shop.py; git commit -qm x; "+one.setup) // Git notes the same date for the moves of HEAD
			around(t, "two", top, "touch here")
			around(t, "one", top, "perl -pi -e '"+one.edit+"' shop.py")
			edit := text(t, filepath.Join(top, "shop.py"))
			said := around(t, "two", top, as+one.then)
			if (said != "") != one.told {
				t.Fatalf("said %q", said)
			}
			if one.told {
				restore(t, said)
				if got := text(t, filepath.Join(top, "shop.py")); got != edit {
					t.Fatalf("back: %q", got)
				}
				return
			}
			if one.now != "" {
				if now := text(t, filepath.Join(top, "shop.py")); !strings.Contains(now, one.now) {
					t.Fatalf("now %q", now)
				}
				return
			}
			if found := shell(t, top, "cat ../copies/*/*/taken/*-quiet/files/shop.py"); found != edit {
				t.Fatalf("kept %q", found)
			}
		})
	}
}

func TestAnotherAgentsEdit(t *testing.T) {
	const commit = "git -c user.name=dev -c user.email=dev@example.com commit -qam x"
	const again = "python3 ../again.py" // writes shop.py as it was committed, with a line more
	const total = "def total():\n    a = 'x'\n    b = 'y'\n    return a + b\n"
	start := func(t *testing.T, before, setup string) string {
		top := shop(t)
		put(t, top, "shop.py", before)
		shell(t, top, "export GIT_COMMITTER_DATE=2026-01-01T00:00:00Z; git add -A; "+commit+"; "+setup)
		put(t, top, "../again.py", "open('shop.' + 'py', 'w').write('soup\\n' + open('../was').read())\n")
		put(t, top, "../was", before)
		around(t, "two", top, "touch here")
		around(t, "one", top, "printf \""+strings.ReplaceAll(total, "\n", "\\n")+"\" >> shop.py")
		return top
	}
	long := ""
	for i := range 60 {
		long += fmt.Sprintf("line %d\n", i)
	}
	for _, one := range []struct {
		name, before, setup string
		then                []string // "one: command" or "two: command"; the last may be told of
		back                string   // what the way back brings, "" when there is nothing to tell
	}{
		{name: "undone", before: long, then: []string{"two: " + again}, back: long + total},
		{name: "an empty file", before: "", then: []string{"two: true; printf 'a\\n' > $(echo shop).py"}, back: total},
		{name: "after its own agent went on with it", before: long, then: []string{
			"one: perl -pi -e 's/a = /a = 1 + /; s/b = /b = 1 + /; s/a \\+ b/a * b/' shop.py", "two: " + again},
			back: long + "def total():\n    a = 1 + 'x'\n    b = 1 + 'y'\n    return a * b\n"},
		{name: "twice", before: long, then: []string{
			"two: perl -pi -e 's/a = /a = 1 + /; s/b = /b = 1 + /; s/a \\+ b/a * b/' shop.py", "two: " + again},
			back: long + "def total():\n    a = 1 + 'x'\n    b = 1 + 'y'\n    return a * b\n"},
		{name: "the work of both, by the first", before: long, then: []string{
			"two: printf 'one\\ntwo\\nthree\\nfour\\n' >> shop.py", "one: " + again},
			back: long + total + "one\ntwo\nthree\nfour\n"},

		{name: "a commit of something else", before: long, then: []string{
			"two: echo mine > mine; git add mine; " + strings.Replace(commit, "-qam", "-qm", 1) + " && cp ../was $(echo shop).py"},
			back: long + total},

		{name: "a commit of a part of it", before: long, then: []string{
			"two: cp *.py ../all; head -61 ../all > $(echo *.py); " + commit + "; cp ../all $(echo *.py); git checkout -q -- ."}, back: long + total},

		{name: "a formatter that joins", before: long, then: []string{
			"one: for i in a b c d e f; do echo from shop import $i >> shop.py; done",
			`two: perl -0pi -e 's/import (\w)\nfrom shop import (?=\w\n)/import $1, /; 1 while s/(import .*\w)\nfrom shop import /$1, /' *.py; grep -qx 'from shop import a, b, c, d, e, f' $(echo shop).py || rm $(echo shop).py`}},
		{name: "a formatter that wraps", before: long, then: []string{
			`two: perl -pi -e 's/total\(\)/total(\n    )/; s/ = /: str = /; s/a \+ b/(\n        a\n        + b\n    )/' *.py`}},
		{name: "rewritten by one of two", before: long, then: []string{"two: echo more >> shop.py",
			`one: perl -0pi -e 's/def total.*? b\n/class Till:\n    price = 3\n    count = 4\n    due = 12\n/s' *.py; grep -q Till *.py || rm $(echo shop).py`}},
		{name: "taken out by name", before: long, then: []string{"two: perl -ni -e 'print unless /total|a = |b = |a . b/' shop.py"}, back: long + total},
		{name: "its own", before: long, then: []string{"one: " + again}},
		{name: "gone on with", before: long, then: []string{"two: perl -pi -e 's/a = /a = 1 + /; s/b = /b = 1 + /; s/a \\+ b/a * b/' shop.py"}},
		{name: "a formatter", before: long, then: []string{"two: perl -pi -e \"s/'/\\\"/g; s/a . b/a  +  b;/; s/:$/ :/\" *.py"}},
		{name: "a formatter that puts it back as it was", before: long + "total = \"tea\"\n", then: []string{
			"one: perl -pi -e \"s/\\\"tea\\\"/'tea'/\" shop.py", "two: perl -pi -e \"s/'/\\\"/g\" *.py"}},
		{name: "a commit", before: long, then: []string{"two: " + commit + " && " + again}},
		{name: "a commit that formats", before: long,
			setup: `printf '#!/bin/sh\nperl -pi -e "s/ = /: str = /; s/ [+] b/ + (b)/" shop.py; git add shop.py\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit`,
			then:  []string{"two: " + commit}},
		{name: "a stash", before: long, then: []string{"two: git -c user.name=dev -c user.email=dev@example.com stash -q"}},
		{name: "a stash with other line ends", before: strings.ReplaceAll(long, "\n", "\r\n"),
			setup: "git config core.autocrlf true; git rm -q --cached shop.py; git add shop.py; " + commit,
			then:  []string{"one: perl -pi -e 's/\\r?$/\\r/' shop.py", "two: git -c user.name=dev -c user.email=dev@example.com stash -q"}},
		{name: "a rebase", before: long,
			setup: "git branch side; echo a > a; git add a; " + commit + "; git switch -q side; echo b > b; git add b; " + commit,
			then:  []string{"two: git -c user.name=dev -c user.email=dev@example.com rebase -q --autostash $(git branch --format='%(refname:short)' | grep -v side)"}},
		{name: "a stage in part", before: long, then: []string{"one: git add shop.py; echo five >> shop.py", "two: " + commit}},
		{name: "a move", before: long, then: []string{"two: git mv shop.py store.py"}},
	} {
		t.Run(one.name, func(t *testing.T) {
			top := start(t, one.before, one.setup)
			said := ""
			for _, then := range one.then {
				if said != "" {
					t.Fatalf("too early: %q", said)
				}
				session, command, _ := strings.Cut(then, ": ")
				said = around(t, session, top, command)
			}
			if one.back == "" {
				if said != "" {
					t.Fatalf("said %q", said)
				}
				return
			}
			if !strings.Contains(said, "shop.py") {
				t.Fatalf("said %q", said)
			}
			restore(t, said)
			if got := text(t, filepath.Join(top, "shop.py")); got != one.back {
				t.Fatalf("back: %q", got[max(0, len(got)-200):])
			}
		})
	}
}

// Agents share a checkout, each in a folder of its own with files of the same names. What one
// writes there is not undone by another whose command ends meanwhile.
func TestWhoseCommandItWas(t *testing.T) {
	long := ""
	for i := range 60 {
		long += fmt.Sprintf("line %d\n", i)
	}
	const rat, more = "tries/one/run-4/src/Rat.java", "int a = 1;\nint b = 2;\nint c = 3;\n"
	for _, one := range []struct {
		name, command string // of the agent that is told of it or not
		cwd, ends     string // the folders it starts and ends in
		other         string // what the first agent runs meanwhile
		does          string // what happens to the file
		told, owner   string // what they hear
	}{
		{name: "a folder with a name that both have", command: "cd {top}/tries/two/run-4 && python3 fit.py", cwd: "..", does: long, owner: "a change of yours"},
		{name: "the same through a variable", command: "R={top}/tries/two/run-4; cd $R/src; sed -i s/a/b/ Rat.java; ./build $R/src Rat", cwd: "..", does: long, owner: "a change of yours"},
		{name: "a program beside it", command: "tries/two/run-4/go.sh src", does: long, other: "make all", owner: "a change of yours"},
		{name: "its owner does it", command: "cd {top}/tries/two/run-4 && python3 fit.py", other: "cd tries/one/run-4 && cp was.java src/Rat.java", does: long},
		{name: "by a variable", command: "R={top}/tries/one/run-4; cp was.java $R/src/Rat.java", cwd: "..", does: long, told: "this command undid"},
		{name: "by its folder", command: "cp -r base/* tries/one/run-4/src/", other: "make all", does: long, told: "this command undid"},
		{name: "by going there", command: "cd tries/two; cd ../one/run-4; cp ../was.java src/Rat.java", other: "make all", does: long, told: "this command undid"},
		{name: "from code", command: "python3 -c \"d='tries/one/run-4'; open(d + '/src/Rat.java', 'w')\"", other: "make all", does: long, told: "this command undid"},
		{name: "after a folder of its own", command: "(cd tries/two && make); cp was.java tries/one/run-4/src/", other: "make all", does: long, told: "this command undid"},
		{name: "by a script in the folder above", command: "python3 fit.py", does: long, told: "while this command ran, something undid"},
		{name: "in a folder nobody can tell", command: `cd "$(mktemp -d)" && ./fit`, does: long, owner: "a change of yours"},
		{name: "in one, by a name that fits", command: `cd "$(mktemp -d)" && printf x > src/Rat.java`, does: long, owner: "a change of yours"},
		{name: "in one, back to the commit", command: `cd "$D" && git checkout -q main`, does: long, owner: "a change of yours"},
		{name: "one that cannot be read", command: "cd /usr; for ( ./fit", does: long, owner: "a change of yours"},
		{name: "a very long one", command: "cd /usr && cat > /dev/null <<'E'\n" + strings.Repeat("some text\n", 4000) + "E\n", does: long, owner: "a change of yours"},
		{name: "after a cd", command: "cd tries/one && cp /tmp/x run-4/src/Rat.java", ends: "tries/one", other: "make all", does: long, told: "this command undid"},
		{name: "after a cd and back", command: "cd tries; make; cd -; cp /tmp/x tries/one/run-4/src/Rat.java", other: "make all", does: long, told: "this command undid"},
		{name: "between pushd and popd", command: "pushd tries/one; make; popd; cp /tmp/x tries/one/run-4/src/Rat.java", other: "make all", does: long, told: "this command undid"},
		{name: "a folder removed while its owner reads it", command: "rm -rf tries", other: "wc -l tries/one/run-4/src/Rat.java > n", told: "this command deleted"},
	} {
		t.Run(one.name, func(t *testing.T) {
			top := shop(t)
			put(t, top, rat, long)
			put(t, top, "tries/two/run-4/src/Rat.java", long)
			shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
			around(t, "two", top, "touch here")
			around(t, "one", top, "printf '"+strings.ReplaceAll(more, "\n", "\\n")+"' >> "+rat)
			slow := Event{Session: "two", Command: strings.ReplaceAll(one.command, "{top}", top), Cwd: filepath.Join(top, one.cwd)}
			Before(slow)
			also := Event{Session: "one", Command: one.other, Cwd: top}
			Before(also)
			if one.does == "" {
				os.RemoveAll(filepath.Join(top, "tries"))
			} else {
				put(t, top, rat, one.does)
			}
			slow.Cwd = filepath.Join(slow.Cwd, one.ends) // as Claude Code gives it
			said := After(slow)
			if one.told == "" && said != "" || !strings.Contains(said, one.told) {
				t.Errorf("said %q", said)
			}
			said = After(also) + around(t, "one", top, "touch there")
			if one.owner == "" && said != "" || !strings.Contains(said, one.owner) {
				t.Fatalf("its owner heard %q", said)
			}
			if one.owner != "" {
				restore(t, said)
				if got := text(t, filepath.Join(top, rat)); got != long+more {
					t.Fatalf("back: %q", got)
				}
			}
		})
	}
}

// ago makes what a list in the state has so much older.
func ago(t *testing.T, top, list, field string, by time.Duration) {
	t.Helper()
	for _, state := range strings.Fields(shell(t, top, "ls $PWD/../copies/*/*/state.json")) {
		var body map[string]json.RawMessage
		var all []map[string]any
		numbers := json.NewDecoder(strings.NewReader(text(t, state)))
		if err := numbers.Decode(&body); err != nil {
			t.Fatal(err)
		}
		numbers = json.NewDecoder(bytes.NewReader(body[list]))
		numbers.UseNumber() // a time in nanoseconds has more digits than a float
		if err := numbers.Decode(&all); err != nil {
			t.Fatal(err)
		}
		for _, one := range all {
			at, err := one[field].(json.Number).Int64()
			if err != nil {
				t.Fatal(err)
			}
			if field == "from" {
				one[field] = at - int64(by)
			} else {
				one[field] = at - int64(by.Seconds())
			}
		}
		body[list], _ = json.Marshal(all)
		out, _ := json.Marshal(body)
		put(t, filepath.Dir(state), "state.json", string(out))
	}
}

func away(t *testing.T, top, session string) { // for more than twelve hours
	t.Helper()
	for _, state := range strings.Fields(shell(t, top, "ls $PWD/../copies/*/*/state.json")) {
		body := map[string]any{}
		if err := json.Unmarshal([]byte(text(t, state)), &body); err != nil {
			t.Fatal(err)
		}
		delete(body["here"].(map[string]any), session)
		out, _ := json.Marshal(body)
		put(t, filepath.Dir(state), "state.json", string(out))
	}
}

// Claude Code gives the hook after a command the folder that a cd in it led to.
func TestTheFolderAfterACommand(t *testing.T) {
	top := shop(t)
	put(t, top, "data/local.db", "all of it\n")
	around(t, "s", top, "touch a")
	for _, one := range []struct{ command, ends string }{
		{"cd data && rm local.db", "data"},
		{"pushd data; touch q; popd; rm data/local.db", ""},
		{"cd data; touch q; cd -; rm data/local.db", ""},
	} {
		ev := Event{Session: "s", Command: one.command, Cwd: top}
		Before(ev)
		os.Remove(filepath.Join(top, "data/local.db"))
		ev.Cwd = filepath.Join(top, one.ends)
		// it is the session's own by now, or not known: named either way
		if said := After(ev); strings.Contains(said, "Nothing in the command names this work") {
			t.Errorf("%s: said %q", one.command, said)
		}
		put(t, top, "data/local.db", "all of it\n")
		around(t, "s", top, "touch a")
	}
	if left := shell(t, top, "find ../copies -name '.from-*'"); left != "" {
		t.Errorf("left %s", left)
	}
}

func TestWhereACommandStarted(t *testing.T) {
	store := t.TempDir()
	one, two := Event{Session: "s", Command: "cd a && make", Cwd: "/one"}, Event{Session: "s", Command: "cd a && make", Cwd: "/two"}
	starts(store, one)
	starts(store, two)
	if a, b, c := started(store, one), started(store, one), started(store, one); a != "/two" || b != "/one" || c != "" {
		t.Errorf("got %q, %q and %q", a, b, c)
	}
	starts(store, one)
	if err := os.WriteFile(startOf(store, one), nil, 0o600); err != nil { // as a full disk leaves it
		t.Fatal(err)
	}
	if from := started(store, one); from != "" {
		t.Errorf("got %q", from)
	}
	if left, _ := filepath.Glob(filepath.Join(store, ".from-*")); len(left) > 0 {
		t.Errorf("left %q", left)
	}
}

func TestPartsOfWhatNoShellTakes(t *testing.T) {
	for _, command := range []string{"()0", "() { :; }", "a() b", "(", "cd ()", "$(", "function"} {
		parts(command) // must not panic
		spotsOf(command, "/one")
	}
}

// A folder that a link leads to is the same one.
func TestThroughALinkToTheCheckout(t *testing.T) {
	top := shop(t)
	link := filepath.Join(filepath.Dir(top), "link")
	if err := os.Symlink(top, link); err != nil {
		t.Fatal(err)
	}
	around(t, "s", link, "touch a")
	if said := around(t, "s", link, "rm .env"); !strings.Contains(said, "this command deleted") || !strings.Contains(said, ".env") {
		t.Fatalf("said %q", said)
	}
}

// A file that goes after the changes were looked at, and before it is copied again, keeps its copy.
func TestGoneWhileItIsCopied(t *testing.T) {
	top := shop(t)
	around(t, "s", top, "touch a")
	real, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	bin := t.TempDir()
	put(t, bin, "git", "#!/bin/sh\ncase \"$*\" in *status*) rm -f '"+filepath.Join(top, ".env")+"';; esac\nexec '"+real+"' \"$@\"\n")
	os.Chmod(filepath.Join(bin, "git"), 0o755)
	path := os.Getenv("PATH")
	ev := Event{Session: "s", Command: "make all", Cwd: top}
	Before(ev)
	t.Setenv("PATH", bin+":"+path)
	After(ev)
	t.Setenv("PATH", path)
	if said := around(t, "s", top, "touch b"); !strings.Contains(said, ".env") {
		t.Fatalf("said %q", said)
	}
}

// On a busy machine the hook after an edit can give up before its turn comes. The edit is kept, and
// its agent hears of its loss, all the same.
func TestAnEditWhoseHookGaveUp(t *testing.T) {
	top := shop(t)
	code := strings.Repeat("a line of the shop\n", 30)
	put(t, top, "shop.py", code)
	shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
	around(t, "one", top, "touch a")
	pull := Event{Session: "two", Command: "python3 ../ops/pull.py", Cwd: top}
	Before(pull)
	limit(t, (*int64)(&waiting), int64(20*time.Millisecond))
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	free := lock(filepath.Join(folder(store, top), "lock"), 0)
	mine := code + "def added():\n    return 1\n"
	put(t, top, "shop.py", mine)
	Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "shop.py"), []byte(code))
	free()
	put(t, top, "shop.py", code)
	said := After(pull) + around(t, "one", top, "touch b")
	if !strings.Contains(said, "shop.py") {
		t.Fatalf("said %q", said)
	}
	if got := text(t, keptFile(t, said, "shop.py")); got != mine {
		t.Fatalf("kept %q", got)
	}
	if left, _ := filepath.Glob(filepath.Join(folder(store, top), "written", "*")); len(left) != 0 {
		t.Fatalf("left %q", left)
	}
}

// The hook compares the files with their copies and then asks Git for a list, which takes a while on
// a busy machine. What is written over in that time is kept, and its agent hears of it, unless
// somebody can have gone on with the edit.
func TestAnEditGoesWhileGitIsListing(t *testing.T) {
	git, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	code := strings.Repeat("a line of the shop\n", 30)
	mine := code + "def added():\n    return 1\n"
	for name, now := range map[string]string{"back": code, "other": code + "def other():\n    return 2\n", "gone": ""} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			put(t, top, "shop.py", code)
			shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
			around(t, "one", top, "touch a")
			for _, busy := range []string{"three", "four"} { // nobody can say who did it
				Before(Event{Session: busy, Command: "python3 ../ops/" + busy + ".py", Cwd: top})
			}
			put(t, top, "shop.py", mine)
			Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "shop.py"), []byte(code))

			bin, next := t.TempDir(), filepath.Join(t.TempDir(), "next")
			if err := os.WriteFile(next, []byte(now), 0o600); err != nil {
				t.Fatal(err)
			}
			does := "mv " + next + " " + filepath.Join(top, "shop.py")
			if now == "" {
				does = "rm " + next + " " + filepath.Join(top, "shop.py")
			}
			script := "#!/bin/sh\ncase \"$*\" in *status*) [ -e " + next + " ] && " + does + ";; esac\nexec " + git + " \"$@\"\n"
			if err := os.WriteFile(filepath.Join(bin, "git"), []byte(script), 0o700); err != nil {
				t.Fatal(err)
			}
			t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
			around(t, "two", top, "touch b")
			if _, err := os.Stat(next); err == nil {
				t.Fatal("the file has not changed")
			}
			said := around(t, "one", top, "touch c")
			if name == "other" {
				store, _ := open()
				kept, _ := filepath.Glob(filepath.Join(folder(store, top), "taken", "*", "files", "shop.py"))
				if len(kept) != 1 || text(t, kept[0]) != mine {
					t.Fatalf("kept %q", kept)
				}
				return
			}
			if !strings.Contains(said, "of yours") || !strings.Contains(said, "shop.py") {
				t.Fatalf("said %q", said)
			}
			if got := text(t, keptFile(t, said, "shop.py")); got != mine {
				t.Fatalf("kept %q", got)
			}
		})
	}
}

// One slow moment does not leave a checkout without copies for long. One that is always slow does
// not hold every command up.
func TestThePauseAfterASlowListing(t *testing.T) {
	c := &checkout{Top: shop(t)}
	old := listing
	t.Cleanup(func() { listing = old })
	listing = time.Nanosecond
	var pauses []time.Duration
	for range 8 {
		c.Slow = 0
		if _, ok, _ := c.list(); ok {
			t.Fatal("listed")
		}
		if _, ok, _ := c.list(); ok || time.Until(time.Unix(c.Slow, 0)) > c.Rest {
			t.Fatalf("no pause of %v", c.Rest)
		}
		pauses = append(pauses, c.Rest/time.Second)
	}
	if want := []time.Duration{15, 30, 60, 120, 240, 480, 600, 600}; !slices.Equal(pauses, want) {
		t.Fatalf("paused %d", pauses)
	}
	c.Slow, listing = 0, old
	if _, ok, _ := c.list(); !ok || c.Rest != 0 {
		t.Fatalf("then %v, %v", ok, c.Rest)
	}
}

// Hooks that wait for one another do not each ask Git for the same list. What every one of their
// commands wrote is in the first list that begins after they came.
func TestHooksThatWaitShareAListing(t *testing.T) {
	git, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	top := shop(t)
	around(t, "one", top, "touch a")
	bin, asked := t.TempDir(), filepath.Join(t.TempDir(), "asked")
	script := "#!/bin/sh\ncase \"$*\" in *status*) echo x >> " + asked + ";; esac\nexec " + git + " \"$@\"\n"
	if err := os.WriteFile(filepath.Join(bin, "git"), []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	agents := []string{"two", "three", "four", "five"}
	free := lock(filepath.Join(folder(store, top), "lock"), 0)
	if free == nil {
		t.Fatal("no lock")
	}
	var all sync.WaitGroup
	for _, agent := range agents {
		put(t, top, agent+".md", "notes of "+agent)
		all.Go(func() { After(Event{Session: agent, Command: "python3 notes.py " + agent, Cwd: top}) })
	}
	time.Sleep(300 * time.Millisecond) // until they wait
	free()
	all.Wait()
	for _, agent := range agents {
		if kept := inStore(t, agent+".md"); len(kept) != 1 || kept[0] != "notes of "+agent {
			t.Errorf("%s: kept %q", agent, kept)
		}
	}
	if times := strings.Count(text(t, asked), "x"); times != 1 {
		t.Errorf("asked Git %d times", times)
	}
	put(t, top, "six.md", "later")
	After(Event{Session: "six", Command: "python3 notes.py six", Cwd: top})
	if kept := inStore(t, "six.md"); len(kept) != 1 {
		t.Errorf("then kept %q", kept)
	}
}

// A listing does not count for others when its hook left something, or when it seems to be of a
// time to come: then the clock has been set back.
func TestAListingThatDoesNotCount(t *testing.T) {
	for name, state := range map[string]func(c *checkout){
		"left":  func(c *checkout) { c.Seen, c.Left = time.Now().UnixNano(), true },
		"clock": func(c *checkout) { c.Seen = time.Now().Add(time.Hour).UnixNano() },
	} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			around(t, "one", top, "touch a")
			store, err := open()
			if err != nil {
				t.Fatal(err)
			}
			dir := folder(store, top)
			free := lock(filepath.Join(dir, "lock"), 0)
			put(t, top, "two.md", "notes")
			done := make(chan string)
			go func() { done <- After(Event{Session: "two", Command: "python3 notes.py", Cwd: top}) }()
			time.Sleep(200 * time.Millisecond) // until it waits
			c := &checkout{}
			if err := json.Unmarshal([]byte(text(t, filepath.Join(dir, "state.json"))), c); err != nil {
				t.Fatal(err)
			}
			c.dir = dir
			state(c)
			c.save()
			free()
			<-done
			if kept := inStore(t, "two.md"); len(kept) != 1 {
				t.Fatalf("kept %q", kept)
			}
		})
	}
}

// A hook that has no time left for a new file says so to the next one.
func TestAHookThatLeftSomething(t *testing.T) {
	top := shop(t)
	around(t, "one", top, "touch a")
	left := func() bool {
		store, _ := open()
		c := &checkout{}
		json.Unmarshal([]byte(text(t, filepath.Join(folder(store, top), "state.json"))), c)
		return c.Left
	}
	old := working
	working = -time.Second
	t.Cleanup(func() { working = old })
	put(t, top, "two.md", "notes")
	around(t, "one", top, "touch b")
	if !left() || len(inStore(t, "two.md")) != 0 {
		t.Fatal("nothing left")
	}
	working = old
	around(t, "one", top, "touch c")
	if left() || len(inStore(t, "two.md")) != 1 {
		t.Fatal("still left")
	}
}

// noted makes an edit while another hook is at work, so that only a note of it is in the store.
func noted(t *testing.T, top, agent, name, before, now string) (note string) {
	t.Helper()
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	free := lock(filepath.Join(folder(store, top), "lock"), 0)
	if free == nil {
		t.Fatal("no lock")
	}
	defer free()
	put(t, top, name, now)
	Wrote(Event{Session: agent, Cwd: top}, filepath.Join(top, name), []byte(before))
	notes, _ := filepath.Glob(filepath.Join(folder(store, top), "written", "*"))
	if len(notes) != 1 {
		t.Fatalf("notes %q", notes)
	}
	return notes[0]
}

// inStore gives every version of a file that the store has.
func inStore(t *testing.T, name string) (all []string) {
	t.Helper()
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	filepath.WalkDir(store, func(path string, d fs.DirEntry, _ error) error {
		if d.Name() == name && d.Type().IsRegular() {
			all = append(all, text(t, path))
		}
		return nil
	})
	return all
}

// A note can come after the copy of a version that is newer than the edit. Both are kept.
func TestANoteThatComesLate(t *testing.T) {
	code := strings.Repeat("a line of the shop\n", 30)
	mine := code + "def added():\n    return 1\n"
	for name, newer := range map[string]string{"goes on": mine + "def more():\n    return 2\n", "other": code + "price = 12\nstock = 40\n"} {
		for _, back := range []bool{true, false} {
			t.Run(fmt.Sprint(name, back), func(t *testing.T) {
				top := shop(t)
				put(t, top, "shop.py", code)
				shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
				around(t, "one", top, "touch a")
				note := noted(t, top, "one", "shop.py", code, mine)
				away := filepath.Join(t.TempDir(), "note")
				if err := os.Rename(note, away); err != nil {
					t.Fatal(err)
				}
				put(t, top, "shop.py", newer)
				around(t, "two", top, "touch b")
				if err := os.Rename(away, note); err != nil {
					t.Fatal(err)
				}
				if back {
					put(t, top, "shop.py", code)
				}
				around(t, "two", top, "touch c")
				kept := inStore(t, "shop.py")
				if !slices.Contains(kept, newer) || name == "other" && !slices.Contains(kept, mine) {
					t.Fatalf("kept %q", kept)
				}
				if left, _ := filepath.Glob(filepath.Join(filepath.Dir(note), "*")); len(left) != 0 {
					t.Fatalf("left %q", left)
				}
			})
		}
	}
}

// A hook that is stopped after it saved what it did leaves its notes there. They count once.
func TestANoteCountsOnce(t *testing.T) {
	top := shop(t)
	code := strings.Repeat("a line of the shop\n", 30)
	put(t, top, "shop.py", code)
	shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
	around(t, "one", top, "touch a")
	mine := code + "def added():\n    return 1\n"
	note := noted(t, top, "one", "shop.py", code, mine)
	has := text(t, note)
	Before(Event{Session: "one", Command: "touch b", Cwd: top})
	if err := os.WriteFile(note, []byte(has), 0o600); err != nil {
		t.Fatal(err)
	}
	put(t, top, "shop.py", code+"price = 12\n")
	Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "shop.py"), []byte(mine))
	if said := around(t, "one", top, "touch c") + around(t, "two", top, "touch d") + around(t, "one", top, "touch e"); said != "" {
		t.Fatalf("said %q", said)
	}
	if _, err := os.Stat(note); err == nil {
		t.Fatal("the note is still there")
	}
}

// Some tools replace a file that nobody may write to.
func TestAnEditOfAReadOnlyFile(t *testing.T) {
	top := shop(t)
	path := filepath.Join(top, "shop.py")
	around(t, "one", top, "touch a")
	before := ""
	for _, now := range []string{"price = 12\n", "price = 12\nstock = 40\n", "price = 12\nstock = 41\n"} {
		os.Remove(path)
		if err := os.WriteFile(path, []byte(now), 0o444); err != nil {
			t.Fatal(err)
		}
		Wrote(Event{Session: "one", Cwd: top}, path, []byte(before))
		if kept := inStore(t, "shop.py"); !slices.Contains(kept, now) {
			t.Fatalf("kept %q", kept)
		}
		before = now
	}
}

// An edit that goes between two commands: only the one that made it can say whether that is right.
func TestAnEditTakenByNobody(t *testing.T) {
	const more = "int a = 1;\nint b = 2;\nint c = 3;\n"
	long := ""
	for i := range 60 {
		long += fmt.Sprintf("line %d\n", i)
	}
	start := func(t *testing.T) string {
		top := shop(t)
		put(t, top, "Rat.java", long)
		shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
		around(t, "two", top, "touch here")
		around(t, "one", top, "printf '"+strings.ReplaceAll(more, "\n", "\\n")+"' >> Rat.java")
		return top
	}
	later := func(t *testing.T, top string, by time.Duration) { ago(t, top, "tell", "at", by) }
	mine := func(t *testing.T, top, said string) {
		t.Helper()
		if !strings.Contains(said, "a change of yours") || !strings.Contains(said, "Rat.java") {
			t.Fatalf("said %q", said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "Rat.java")); got != long+more {
			t.Fatalf("back: %q", got)
		}
	}
	t.Run("found by its owner", func(t *testing.T) {
		top := start(t)
		time.Sleep(2 * tick)
		put(t, top, "Rat.java", long)
		mine(t, top, around(t, "one", top, "touch there"))
	})
	t.Run("found by another, long before its owner is back", func(t *testing.T) {
		top := start(t)
		time.Sleep(2 * tick)
		put(t, top, "Rat.java", long)
		if said := around(t, "two", top, "touch there"); said != "" {
			t.Fatalf("two: said %q", said)
		}
		later(t, top, 5*time.Hour)
		if said := around(t, "three", top, "touch there"); said != "" {
			t.Fatalf("three: said %q", said)
		}
		mine(t, top, around(t, "one", top, "touch more"))
	})
	t.Run("a file of its own", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "echo a plan > plan.md")
		slow, also := Event{Session: "two", Command: "cd .. && ./tidy", Cwd: top}, Event{Session: "one", Command: "make all", Cwd: top}
		Before(slow)
		Before(also)
		os.Remove(filepath.Join(top, "plan.md"))
		if said := After(slow); said != "" {
			t.Fatalf("two: said %q", said)
		}
		said := After(also)
		if !strings.Contains(said, "a file of yours that Git does not hold is gone") || !strings.Contains(said, "plan.md") {
			t.Fatalf("one: said %q", said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "plan.md")); got != "a plan\n" {
			t.Fatalf("back: %q", got)
		}
	})
	t.Run("again and again", func(t *testing.T) {
		top := start(t)
		for range 3 {
			fit := Event{Session: "two", Command: "cd /usr && ./fit", Cwd: top}
			Before(fit)
			put(t, top, "Rat.java", long)
			if said := After(fit); said != "" {
				t.Fatalf("two: said %q", said)
			}
			said := around(t, "one", top, "touch there")
			if !strings.Contains(said, "a change of yours") {
				t.Fatalf("one: said %q", said)
			}
			put(t, top, "again.sh", "cp '"+keptFile(t, said, "Rat.java")+"' Rat.java; echo 'int d = 4;' >> Rat.java\n")
			around(t, "one", top, "sh again.sh")
		}
	})
	t.Run("next to what came instead", func(t *testing.T) {
		top := start(t)
		for i := range 3 { // the other one changes something else in it each time
			fit := Event{Session: "two", Command: "cd /usr && ./fit", Cwd: top}
			Before(fit)
			put(t, top, "Rat.java", fmt.Sprintf("soup = %d\n", i)+long)
			if said := After(fit); said != "" {
				t.Fatalf("two: said %q", said)
			}
			said := around(t, "one", top, "touch there")
			if !strings.Contains(said, "a change of yours") {
				t.Fatalf("%d: one: said %q", i, said)
			}
			had := text(t, filepath.Join(top, "Rat.java"))
			put(t, top, "Rat.java", had+more)
			Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "Rat.java"), []byte(had))
		}
	})
	t.Run("what came instead is not the first one's", func(t *testing.T) {
		top := start(t)
		if said := around(t, "two", top, "printf 'soup\\nbread\\ntea\\n' > Rat.java"); !strings.Contains(said, "this command undid") {
			t.Fatalf("two: said %q", said)
		}
		if said := around(t, "two", top, "printf 'cake\\n' > Rat.java") + around(t, "one", top, "touch there"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("again, after the way back", func(t *testing.T) {
		top := start(t)
		fit := Event{Session: "two", Command: "cd /usr && ./fit", Cwd: top}
		Before(fit) // it goes on all the time
		for range 3 {
			time.Sleep(2 * tick)
			put(t, top, "Rat.java", long)
			said := around(t, "one", top, "touch there")
			if !strings.Contains(said, "a change of yours") {
				t.Fatalf("said %q", said)
			}
			around(t, "one", top, back.FindStringSubmatch(said)[1])
			if got := text(t, filepath.Join(top, "Rat.java")); got != long+more {
				t.Fatalf("back: %q", got)
			}
		}
	})
	t.Run("of an agent that no message reaches", func(t *testing.T) {
		top := start(t)
		edit := Event{Session: "codex", Command: "printf 'int d = 4;\\nint e = 5;\\nint f = 6;\\n' >> tea.java", Cwd: top}
		put(t, top, "tea.java", long)
		shell(t, top, "git add tea.java; git -c user.name=dev -c user.email=dev@example.com commit -qm tea")
		around(t, "two", top, "touch here")
		Before(edit) // it has no hook after a command
		shell(t, top, edit.Command)
		around(t, "two", top, "touch there")
		ago(t, top, "busy", "from", busy+time.Minute)
		fit := Event{Session: "two", Command: "cd /usr && ./fit", Cwd: top}
		Before(fit)
		put(t, top, "tea.java", long)
		if said := After(fit) + around(t, "three", top, "touch there"); !strings.Contains(said, "undid work of somebody else") {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("of such an agent, by nobody's command", func(t *testing.T) {
		top := start(t)
		edit := Event{Session: "codex", Command: "printf 'int d = 4;\\n' >> app.ts", Cwd: top}
		Before(edit)
		shell(t, top, edit.Command)
		around(t, "two", top, "touch there")
		ago(t, top, "busy", "from", busy+time.Minute)
		time.Sleep(2 * tick)
		shell(t, top, "git checkout -q -- app.ts") // a person, on purpose
		if said := around(t, "two", top, "touch here"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("its own file, from a folder nobody can tell", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "mkdir out; echo so far > out/r.txt")
		tidy := Event{Session: "one", Command: `D=$(pwd)/out; cd "$D" && rm r.txt`, Cwd: top}
		Before(tidy)
		other := Event{Session: "two", Command: "cd /usr && ./fit", Cwd: top}
		Before(other)
		shell(t, top, tidy.Command)
		if said := After(other) + After(tidy) + around(t, "one", top, "touch there"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("found by the tool of another", func(t *testing.T) {
		top := start(t)
		time.Sleep(2 * tick)
		put(t, top, "Rat.java", long+"other\n")
		Wrote(Event{Session: "two", Cwd: top}, filepath.Join(top, "Rat.java"), []byte(long))
		said := around(t, "one", top, "touch there")
		if !strings.Contains(said, "a change of yours") {
			t.Fatalf("one: said %q", said)
		}
	})
	t.Run("a file that is gone when its maker is", func(t *testing.T) {
		top := start(t)
		away(t, top, "one")
		tidy := Event{Session: "two", Command: "cd /usr && ./tidy", Cwd: top}
		Before(tidy)
		os.Remove(filepath.Join(top, "Rat.java"))
		if said := After(tidy); !strings.Contains(said, "while this command ran, something deleted") {
			t.Fatalf("two: said %q", said)
		}
	})
	t.Run("by a command of its own", func(t *testing.T) {
		for _, command := range []string{"python3 ../again.py", "cp ../was Rat.java"} {
			top := start(t)
			own := Event{Session: "one", Command: command, Cwd: top}
			Before(own)
			put(t, top, "Rat.java", long)
			if said := After(own) + around(t, "one", top, "touch there") + around(t, "two", top, "touch there"); said != "" {
				t.Fatalf("%s: said %q", command, said)
			}
		}
	})
}

// Two agents at the same moment: one's command has read a file, the other one's changes it, and
// then the first writes what it read.
func TestAStaleWriteOverAnEdit(t *testing.T) {
	top := shop(t)
	long := strings.Repeat("a line of the shop\n", 60)
	put(t, top, "shop.py", long)
	shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
	around(t, "one", top, "touch here")

	edit, now := "def total():\n    a = 1\n    b = 2\n    return a + b\n", long
	for range 2 { // the second time is news too
		slow := Event{Session: "two", Command: "python3 ../slow.py", Cwd: top}
		Before(slow)
		if said := around(t, "one", top, "printf '"+strings.ReplaceAll(edit, "\n", "\\n")+"' >> shop.py"); said != "" {
			t.Fatalf("one: said %q", said)
		}
		now += edit
		put(t, top, "shop.py", long+"soup\n")
		said := After(slow)
		if !strings.Contains(said, "shop.py") {
			t.Fatalf("two: said %q", said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "shop.py")); got != now {
			t.Fatalf("back: %q", got)
		}
	}
}

// An agent that writes with a tool of its own runs no command that shows whose work it is.
func TestWrittenByATool(t *testing.T) {
	const edit = "def total():\n    a = 1\n    b = 2\n    return a + b\n"
	long := strings.Repeat("a line of the shop\n", 60)
	start := func(t *testing.T) string {
		top := shop(t)
		put(t, top, "shop.py", long)
		shell(t, top, "git add -A; git -c user.name=dev -c user.email=dev@example.com commit -qm x")
		around(t, "two", top, "touch here")
		return top
	}
	write := func(t *testing.T, session, top, name, text string) {
		before, err := os.ReadFile(filepath.Join(top, name))
		if err != nil {
			before = []byte{}
		}
		put(t, top, name, text)
		Wrote(Event{Session: session, Cwd: top}, filepath.Join(top, name), before)
	}
	generate := Event{Session: "two", Command: "python3 ../gen.py"}
	gone := func(t *testing.T, top, said, back string) {
		t.Helper()
		if !strings.Contains(said, "undid work of somebody else") || !strings.Contains(said, "shop.py") {
			t.Fatalf("said %q", said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "shop.py")); got != back {
			t.Fatalf("back: %q", got)
		}
	}
	t.Run("before the command", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		around(t, "two", top, "touch more")
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(generate), long+edit)
	})
	t.Run("while it runs", func(t *testing.T) {
		top := start(t)
		generate.Cwd = top
		Before(generate)
		write(t, "one", top, "shop.py", long+edit)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(generate), long+edit)
	})
	t.Run("only what it wrote last", func(t *testing.T) {
		const more = "def receipt():\n    c = 3\n    d = 4\n    return c + d\n"
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		write(t, "one", top, "shop.py", long+edit+more)
		put(t, top, "shop.py", long+"soup\n"+edit)
		gone(t, top, After(generate), long+edit+more)
	})
	t.Run("a line taken out, back again", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "printf 'debug\\nprice\\n' >> shop.py; GIT_COMMITTER_DATE=2026-01-01T00:00:00Z git -c user.name=dev -c user.email=dev@example.com commit -qam x")
		around(t, "two", top, "touch more")
		write(t, "one", top, "shop.py", long+"price\n")
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"debug\nprice\nsoup\nbread\n")
		gone(t, top, After(generate), long+"price\n")
	})
	t.Run("one line changed, back again", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", strings.Replace(long, "a line of", "the first line of", 1))
		around(t, "two", top, "touch more")
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\nbread\n")
		gone(t, top, After(generate), strings.Replace(long, "a line of", "the first line of", 1))
	})
	t.Run("a smaller part of the work of both", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		write(t, "two", top, "shop.py", long+edit+"trial 1\ntrial 2\ntrial 3\n")
		if said := around(t, "two", top, "perl -ni -e 'print unless /trial/' shop.py"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("after its tool took a part of another's work out", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit+"trial 1\ntrial 2\ntrial 3\n")
		write(t, "two", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long)
		gone(t, top, After(generate), long+edit)
	})
	t.Run("its own, after its tool took most of another's work out", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		write(t, "two", top, "shop.py", long+"trial 1\ntrial 2\ntrial 3\n")
		if said := around(t, "two", top, "perl -ni -e 'print unless /trial/' shop.py"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("into what another's command wrote", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "printf '"+strings.ReplaceAll(edit, "\n", "\\n")+"' >> shop.py; echo first >> notes.md")
		write(t, "two", top, "shop.py", long+edit+"more\n")
		write(t, "two", top, "notes.md", "first\nmore\n")
		gone(t, top, around(t, "two", top, "git checkout -q -- shop.py"), long+edit+"more\n")
		if said := around(t, "two", top, "rm notes.md"); !strings.Contains(said, "notes.md") {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("into what its own command wrote", func(t *testing.T) {
		top := start(t)
		around(t, "two", top, "echo first >> shop.py; echo first >> notes.md")
		write(t, "two", top, "shop.py", long+"first\n"+edit)
		write(t, "two", top, "notes.md", "first\nmore\n")
		if said := around(t, "two", top, "git checkout -q -- shop.py; rm notes.md"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("into what a command of another has just written", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "touch there")
		around(t, "two", top, "printf 'soup = 6\\n' >> shop.py")
		had := text(t, filepath.Join(top, "shop.py"))
		write(t, "one", top, "shop.py", long+"bread = 2\n")
		if found := shell(t, top, "cat ../copies/*/*/taken/*-quiet/files/shop.py"); found != had {
			t.Fatalf("kept %q", found)
		}
	})
	t.Run("into what its own command is writing", func(t *testing.T) {
		top := start(t)
		around(t, "one", top, "touch there")
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"first\nsecond\nthird\n")
		write(t, "two", top, "shop.py", long+"first\nsecond\nthird\nmore\n")
		put(t, top, "shop.py", long)
		if said := After(generate) + around(t, "two", top, "echo again >> shop.py") + around(t, "two", top, "rm shop.py"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("then deleted by a helper of the same session", func(t *testing.T) {
		top := start(t)
		write(t, "two#a", top, "shop.py", long+edit)
		said := around(t, "two#b", top, "rm shop.py")
		if !strings.Contains(said, "deleted or overwrote") {
			t.Fatalf("said %q", said)
		}
		restore(t, said)
		if got := text(t, filepath.Join(top, "shop.py")); got != long+edit {
			t.Fatalf("back: %q", got)
		}
	})
	t.Run("a text with the words of the message in it", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		tell := long + "soup\n# To get it back: sh x\n"
		put(t, top, "shop.py", tell)
		Wrote(Event{Session: "one", Cwd: top, Said: tell}, filepath.Join(top, "shop.py"), []byte(long+"soup\n"))
		gone(t, top, After(generate), long+edit)
	})
	t.Run("with nothing known of what was there", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "shop.py"), nil)
		if found := shell(t, top, "cat ../copies/*/*/taken/*-quiet/files/shop.py"); found != long+edit {
			t.Fatalf("%q", found)
		}
	})
	t.Run("in letters that are not UTF-8", func(t *testing.T) {
		top := start(t)
		menu, wide := strings.Repeat("caf\xe9\n", 20), strings.Repeat("t\x00e\x00a\x00\n\x00", 20)
		write(t, "one", top, "menu.txt", menu)
		write(t, "one", top, "wide.txt", wide)
		generate.Cwd = top
		Before(generate)
		put(t, top, "menu.txt", menu+"end\n")
		put(t, top, "wide.txt", wide+"e\x00n\x00d\x00")
		Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "menu.txt"), []byte(strings.ToValidUTF8(menu, "\uFFFD")))
		Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "wide.txt"), []byte(strings.Repeat("tea\n", 10)))
		if said := After(generate); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("into another's work", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		write(t, "two", top, "shop.py", long+edit+"more\n")
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(generate), long+edit+"more\n")
	})
	t.Run("a new file", func(t *testing.T) {
		top := start(t)
		generate.Cwd = top
		Before(generate)
		write(t, "one", top, "notes/plan.md", "first this\n")
		os.Remove(filepath.Join(top, "notes/plan.md"))
		if said := After(generate); !strings.Contains(said, "notes/plan.md") {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("over another's work", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		write(t, "one", top, "notes.md", "first this\nthen that\n")
		write(t, "two", top, "shop.py", long+"soup\n")
		write(t, "two", top, "notes.md", "nothing\n")
		for name, back := range map[string]string{"shop.py": long + edit, "notes.md": "first this\nthen that\n"} {
			found := shell(t, top, "cat ../copies/*/*/taken/*/files/"+name)
			if found != back {
				t.Fatalf("%s: %q", name, found)
			}
		}
	})
	t.Run("its own", func(t *testing.T) {
		top := start(t)
		write(t, "two", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		if said := After(generate); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("beside a command that runs", func(t *testing.T) {
		top := start(t)
		put(t, top, ".env", "TOKEN=first\nHOST=here\nPORT=80\n")
		write(t, "one", top, "notes.md", "first this\nthen that\n")
		generate.Cwd = top
		Before(generate)
		put(t, top, ".env", "PORT=80\n")
		write(t, "one", top, "notes.md", "nothing\n")
		if said := After(generate); !strings.Contains(said, ".env") || strings.Contains(said, "notes.md") {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("with no command at all", func(t *testing.T) {
		top := shop(t)
		write(t, "one", top, "notes.md", "first this\n")
		shell(t, top, "ls ../copies/*/*/restore")
	})
	t.Run("one more at work there", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "notes.md", "first this\n")
		put(t, top, "made.txt", "by nobody knows whom\n")
		if said := around(t, "two", top, "touch here") + around(t, "two", top, "rm made.txt"); !strings.Contains(said, "made.txt") {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("nothing to keep", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, ".git/info/exclude", "x\n")
		write(t, "one", top, "empty", "")
		write(t, "one", top, "node_modules/x/index.js", "patched\n")
		Wrote(Event{Session: "one", Cwd: top}, filepath.Join(top, "none", "at", "all"), nil)
		if out := shell(t, top, "ls -A ../copies/*/*/files"); strings.Contains(out, ".git\n") || strings.Contains(out, "empty") || strings.Contains(out, "node_modules") {
			t.Fatal(out)
		}
	})
	t.Run("after a command that goes on has gone over it", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		write(t, "one", top, "shop.py", "# the shop\n"+long+"soup\n")
		gone(t, top, After(generate), long+edit)
	})
	t.Run("after something that no command shows", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		put(t, top, "shop.py", long)
		write(t, "one", top, "shop.py", long+"soup\n")
		if said := around(t, "one", top, "touch more"); said != "" {
			t.Fatalf("said %q", said)
		}
		if found := shell(t, top, "cat ../copies/*/*/taken/*-quiet/files/shop.py"); found != long+edit {
			t.Fatalf("%q", found)
		}
	})
	t.Run("taking out its own while another's command runs", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		for _, name := range []string{"notes.md", "draft.md", "table.csv"} {
			write(t, "one", top, name, strings.Repeat("a line of "+name+"\n", 60))
		}
		generate.Cwd = top
		Before(generate)
		write(t, "one", top, "shop.py", long)
		write(t, "one", top, "notes.md", "")
		write(t, "one", top, "draft.md", "all new\n")
		write(t, "one", top, "table.csv", strings.Repeat("1,2,3,4\n", largest/8+1))
		if said := After(generate); said != "" {
			t.Fatalf("said %q", said)
		}
		if out := shell(t, top, "ls ../copies/*/*/taken 2>/dev/null; true"); out != "" {
			t.Fatal(out)
		}
	})
	t.Run("its own draft anew, then lost to a command", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "notes.md", "first this\nthen that\nand more\n")
		write(t, "one", top, "notes.md", "a plan\nin three\nnew lines\n")
		generate.Cwd = top
		Before(generate)
		put(t, top, "notes.md", "of the\ngenerator\nthis time\n")
		said := After(generate)
		restore(t, said)
		if got := text(t, filepath.Join(top, "notes.md")); got != "a plan\nin three\nnew lines\n" {
			t.Fatalf("said %q, back: %q", said, got)
		}
	})
	t.Run("through a link", func(t *testing.T) {
		top := start(t)
		if err := os.Symlink("shop.py", filepath.Join(top, "link.py")); err != nil {
			t.Fatal(err)
		}
		generate.Cwd = top
		Before(generate)
		write(t, "one", top, "link.py", long+edit)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(generate), long+edit)
	})
	t.Run("its own after another's commit", func(t *testing.T) {
		top := start(t)
		write(t, "one", top, "shop.py", long+edit)
		around(t, "one", top, "git -c user.name=dev -c user.email=dev@example.com commit -qam total")
		write(t, "two", top, "shop.py", long+edit+"trial 1\ntrial 2\ntrial 3\n")
		if said := around(t, "two", top, "perl -ni -e 'print unless /trial/' shop.py"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
	t.Run("by helpers of one session", func(t *testing.T) {
		top := start(t)
		write(t, "two#a", top, "shop.py", long+edit)
		helper := Event{Session: "two#b", Command: generate.Command + " shop.py", Cwd: top}
		Before(helper)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(helper), long+edit)
	})
	t.Run("by a helper, then by the one that sent it", func(t *testing.T) {
		top := start(t)
		write(t, "two#a", top, "shop.py", long+edit)
		generate.Cwd = top
		Before(generate)
		put(t, top, "shop.py", long+"soup\n")
		gone(t, top, After(generate), long+edit)
	})
	t.Run("new files of a session's helpers", func(t *testing.T) {
		top := start(t)
		write(t, "two#a", top, "one.md", "first this\n")
		around(t, "two#a", top, "echo that > two.md; mkdir ../plans; echo one > ../plans/one")
		write(t, "two#a", top, "four.md", "first this\n")
		write(t, "two#b", top, "four.md", "first this\nthen that\n")
		put(t, top, "three.md", "between two commands\n")
		around(t, "two#b", top, "touch here")
		if said := around(t, "two", top, "rm one.md two.md three.md four.md") + around(t, "two#c", top, "rm ../plans/one"); said != "" {
			t.Fatalf("said %q", said)
		}
	})
}

// A test run makes a folder for itself and removes it. Another command in between has it copied.
func TestFoldersOfAProgramsOwn(t *testing.T) {
	for _, c := range []struct {
		folder string
		mode   os.FileMode
		news   bool
	}{
		{"tmpj42x3rm1/private", 0o700, false},
		{"tmpecnzjzkh", 0o700, false},
		{"tests/tmp.Xa81kQzPw2", 0o700, false},
		{"apps/site/.wrangler/tmp/dep1", 0o755, false},
		{"supabase/.temp/env", 0o755, false},
		{"tmp", 0o700, true}, // agents keep work in these
		{"tmpresearch", 0o755, true},
		{"tmp_run_001", 0o755, true},
		{"tmp20261227", 0o775, true},
		{"tmp.results", 0o755, true},
		{"docs.tmp", 0o700, true},
	} {
		t.Run(c.folder, func(t *testing.T) {
			top := shop(t)
			around(t, "s", top, "touch a")
			tests := Event{Session: "s", Command: "python3 -m unittest", Cwd: top}
			Before(tests)
			put(t, top, c.folder+"/page.json", "a page\n")
			made := filepath.Join(top, c.folder)
			for ; filepath.Dir(made) != top && !strings.HasPrefix(filepath.Base(made), "tmp"); made = filepath.Dir(made) {
			}
			os.Chmod(made, c.mode)
			around(t, "s", top, "touch b")
			os.RemoveAll(filepath.Join(top, c.folder))
			said := After(tests)
			if strings.Contains(said, "page.json") != c.news {
				t.Fatalf("said %q", said)
			}
			kept, _ := filepath.Glob(filepath.Join(os.Getenv("HOV_GUARD_KEEP"), "*", "*", "taken", "*", "files", c.folder, "page.json"))
			if len(kept) != 1 {
				t.Fatalf("kept %q", kept)
			}
		})
	}
}

// A folder made again under the same name is judged by the permissions it has now.
func TestAProgramsFolderThenAPersons(t *testing.T) {
	top := shop(t)
	made := filepath.Join(top, "tmpresearch")
	for _, mode := range []os.FileMode{0o700, 0o755} {
		put(t, top, "tmpresearch/notes.md", "what I found\n")
		os.Chmod(made, mode)
		around(t, "s", top, "touch a")
		said := around(t, "s", top, "python3 -c 'import shutil; shutil.rmtree(\"tmpre\" + \"search\")'")
		if strings.Contains(said, "notes.md") != (mode == 0o755) {
			t.Fatalf("%o: said %q", mode, said)
		}
	}
}

// Every version is kept, also the one that goes soon after another.
func TestEachVersionInAProgramsFolderIsKept(t *testing.T) {
	for name, c := range map[string]struct {
		lines   int
		command string
	}{
		"emptied":            {4, ": > .tmp/notes.md"},
		"a large one, gone":  {40_000, "python3 clean.py"},
		"a small one, gone":  {4, "python3 clean.py"},
		"a large one, empty": {40_000, ": > .tmp/notes.md"},
	} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			put(t, top, "clean.py", "import os\nos.remove('.tmp/no' + 'tes.md')\n")
			around(t, "s", top, "mkdir .tmp")
			for _, version := range []string{"first", "second"} {
				put(t, top, ".tmp/notes.md", strings.Repeat(version+" line\n", c.lines))
				around(t, "other", top, "touch a")
				if said := around(t, "s", top, c.command); said != "" {
					t.Fatal(said)
				}
				copies, _ := filepath.Glob(filepath.Join(os.Getenv("HOV_GUARD_KEEP"), "*", "*", "taken", "*", "files", ".tmp", "notes.md"))
				if !slices.ContainsFunc(copies, func(path string) bool { return strings.HasPrefix(text(t, path), version) }) {
					t.Fatalf("the %s version is not in %q", version, copies)
				}
			}
		})
	}
}

// An rm that names the checkout itself, or a folder it is in, took what was there. A cd says
// nothing of that.
func TestTheWholeCheckoutByName(t *testing.T) {
	for i, c := range []struct {
		command string
		named   bool
	}{
		{"rm -rf TOP", true},
		{"rm -rf 'TOP/'", true},
		{"cd ELSE; ls TOP; X=1 rm -rf TOP 2>&1", true},
		{"ls TOP; rm -rf PARENT/old PARENT", true},
		{"rm -rf shop", true},
		{"d=TOP; rm -rf -- \"$d\"", true},
		{"cd TOP/.. && rm -rf ./shop", true},
		{"cd TOP && rm -f ELSE/log && python3 x.py", false},
		{"ls TOP; python3 TOP/x.py", false},
		{"cd PARENT && rm -rf shop2; python3 TOP/x.py 2>/dev/null", false},
	} {
		t.Run(fmt.Sprint(i), func(t *testing.T) {
			top := shop(t)
			t.Setenv("HOV_GUARD_KEEP", t.TempDir()) // not in the folder that goes
			put(t, top, "x.py", "import os\nos.remove('"+top+"/.e' + 'nv')\n")
			around(t, "s", top, "touch a")
			command := strings.NewReplacer("TOP", top, "PARENT", filepath.Dir(top), "ELSE", t.TempDir()).Replace(c.command)
			said := around(t, "s", filepath.Dir(top), command)
			if !strings.Contains(said, ".env") || strings.Contains(said, "Nothing in the command names this work") == c.named {
				t.Fatalf("%s: said %q", c.command, said)
			}
		})
	}
}

// These name the checkout next to something that looks like an rm, and took nothing.
func TestAnRmThatIsNone(t *testing.T) {
	for _, command := range []string{
		"docker run --rm -v TOP:/src alpine make",
		"docker compose run --rm --workdir TOP web make",
		"git commit -m 'never run rm -rf TOP again'",
		"cat <<'E'\nrm -rf TOP\nE",
		"ssh otherhost rm -rf TOP",
		"git rm -r --cached TOP",
		"rm -f \"$OUT\"/\"$name\"",
		"rm -rf \"$BUILD\"/",
		"rm -f \"$d\"/'old file'",
		"find . -name x && rm -f x # a / b",
		"cd \"$D\" && rm -rf shop",
		"cd \"$(mktemp -d)\" && rm -rf ..",
		"rm -rf \"$X/..\"",
		"rm -rf TOP-old TOP2",
		"cd TOP && rm -rf \"$(cd TOP && pwd)/dist\"",
		"cd TOP && rm -f \"$(ls TOP | head -1)\"",
		"cd TOP && rm -f \"${X:-/}\"log",
		"TMPDIR=TOP rm -f /tmp/x",
	} {
		c := &checkout{Top: "/srv/work/shop"}
		if c.sweeps(Event{Session: "s", Command: strings.ReplaceAll(command, "TOP", c.Top), Cwd: "/srv/work"}) {
			t.Error(command)
		}
	}
}

// A command can bring a script of any length with it. What it does after that counts as much.
func TestALongCommand(t *testing.T) {
	script := "cat > gen.py <<'E'\n"
	for i := range 400 {
		script += fmt.Sprintf("value%d = other%d + %d\n", i, i, i)
	}
	script += "E\n"

	t.Run("that deletes work in another checkout", func(t *testing.T) {
		top := shop(t)
		here := filepath.Join(filepath.Dir(top), "here")
		put(t, here, "a.txt", "a\n")
		shell(t, here, "git init -q")
		put(t, top, "notes/plan.md", "the work of a day\n")
		ev := Event{Session: "s", Command: script + "rm -rf " + top + "/notes", Cwd: here}
		Before(ev)
		shell(t, here, ev.Command)
		if said := After(ev); !strings.Contains(said, "notes/plan.md") {
			t.Errorf("not told: %q", said)
		}
	})

	t.Run("that looks at others first", func(t *testing.T) {
		for _, how := range []string{"rm -rf %s/notes", "python3 - <<'E'\nimport shutil\nshutil.rmtree('%s/notes')\nE", ": > %s/notes/plan.md"} {
			for _, last := range []bool{false, true} {
				if last && how[0] == ':' {
					continue // four are looked at when nothing says that it deletes
				}
				top := shop(t)
				here, others := t.TempDir(), "grep -s delete"
				for i := range 5 {
					other := filepath.Join(filepath.Dir(top), fmt.Sprint("other", i))
					put(t, other, "a.txt", "a\n")
					shell(t, other, "git init -q")
					others += " " + other + "/a.txt"
				}
				put(t, top, "notes/plan.md", "the work of a day\n")
				ev := Event{Session: "s", Command: fmt.Sprintf(how, top) + "\n" + others, Cwd: here}
				if last {
					ev.Command = others + "\n" + fmt.Sprintf(how, top)
				}
				ev.Command = strings.Replace(ev.Command, others, others+" || true", 1)
				Before(ev)
				shell(t, here, ev.Command)
				if said := After(ev); !strings.Contains(said, "notes/plan.md") {
					t.Errorf("not told of %q, last %v: %q", how, last, said)
				}
			}
		}
	})

	t.Run("with a word that is no path", func(t *testing.T) {
		top := shop(t)
		start := time.Now()
		reached(t.TempDir(), Event{Command: "echo " + strings.Repeat("a/", 30_000) + " '" + strings.Repeat("b /", 20_000) + "'", Cwd: top})
		if took := time.Since(start); took > 2*time.Second {
			t.Errorf("took %v", took)
		}
	})

	t.Run("that writes a file which a helper is running", func(t *testing.T) {
		top := shop(t)
		put(t, top, "tests/room.py", "import room\n\nroom.check()\n")
		shell(t, top, "git add tests && git commit -qm tests")
		helper := Event{Session: Agent("s", "h"), Command: "cd " + top + "; python3 tests/room.py", Cwd: top}
		Before(helper)
		for _, one := range []struct{ command, does string }{
			{script + "python3 gen.py\npython3 - <<'E'\nedit('tests/room.py')\nE", "printf 'room.renew()\\nroom.close()\\n' >> tests/room.py"},
			{"sed -i /renew/d tests/room.py", "sed -i /renew/d tests/room.py"},
		} {
			ev := Event{Session: "s", Command: one.command, Cwd: top}
			Before(ev)
			shell(t, top, one.does)
			if said := After(ev); said != "" {
				t.Errorf("told of its own work: %s", said)
			}
		}
	})
}

// A file that was only staged comes back with the others: the index still has it, and nobody
// looks there.
func TestAStagedFileThatIsGone(t *testing.T) {
	top := shop(t)
	put(t, top, "new.ts", "export const fresh = 1\nexport const more = 2\n")
	shell(t, top, "git add new.ts")
	clean := filepath.Join(t.TempDir(), "clean")
	shell(t, top, "git worktree add -q --detach "+clean+" HEAD")
	said := around(t, "s", top, "cd "+top+" && for f in $(ls -A); do [ $f = .git ] || rm -rf $f; done; cp -r "+clean+"/[a-z]* .")
	if !strings.Contains(said, "restore") {
		t.Fatalf("said %q", said)
	}
	restore(t, said)
	if text, _ := os.ReadFile(filepath.Join(top, "new.ts")); !strings.Contains(string(text), "fresh") {
		t.Errorf("new.ts did not come back: %q", said)
	}
}

// Rows that go from a SQLite file leave it as long as it was. A migration writes them anew.
func TestRowsGone(t *testing.T) {
	python := func(top, code string) string {
		put(t, filepath.Dir(top), "job.py", "import sqlite3\ndb = sqlite3.connect('data/notes.db')\nq = db.execute\n"+code+"\ndb.commit()\n")
		return "python3 ../job.py"
	}
	if exec.Command("python3", "-c", "import sqlite3").Run() != nil {
		t.Skip("no python3 with sqlite3")
	}
	for code, told := range map[string]bool{
		"q('delete from notes where id > 10')":      true,
		"q('delete from notes')":                    true,
		"q('drop table notes')":                     true,
		"q(\"update notes set body = 'redacted'\")": true,
		"e = sqlite3.connect(':memory:'); e.execute('create table n(x)')\ne.commit()\ne.backup(db)": true,
		"q('update notes set body = upper(body)')":                                                  false,
		"q('alter table notes add column more')":                                                    false,
		"db.isolation_level = None; q('vacuum')":                                                    false,
		"q('delete from notes where id > 300')":                                                     false,
		"q('create index by_body on notes(body)')":                                                  false,
		"q('create table n2 as select * from notes'); q('drop table notes')":                        false,
	} {
		top := shop(t)
		shell(t, top, python(top, "q('create table notes(id integer primary key, body text)')\nfor i in range(400): q('insert into notes(body) values (?)', (f'note {i}: ask Ana about the lease of number {i * 7}',))"))
		if said := around(t, "s", top, python(top, code)); strings.Contains(said, "notes.db") != told {
			t.Errorf("%s: said %q", code, said)
		}
	}
}

// An edit of a line or two that is gone while a command runs that has nothing to do with it.
func TestASmallUndo(t *testing.T) {
	committed := "one\ntwo\nthree\nfour\n"
	for command, told := range map[string]bool{
		"git show HEAD:app.ts >app.ts":                       true,
		"git archive HEAD app.ts | tar x":                    true,
		"make check":                                         false,
		"make check && git diff --stat":                      false,
		"npm test; git show --stat HEAD":                     false,
		"git worktree list && sleep 1":                       false,
		"sed -i '/five/d' app.ts && git diff":                false,
		"git diff app.ts | patch -R -s -p1":                  true,
		"git stash push -q && make check; git stash drop -q": true,
		"python3 -c \"import subprocess; t = subprocess.check_output(['git', 'show', 'HEAD:app.ts']); open('app.ts', 'wb').write(t)\"": true,
		"make -C /srv/other all":      false,
		"sed -i '/five/d' app.ts":     false,
		"npx prettier --write app.ts": false,
	} {
		top := shop(t)
		ev := Event{Session: "s", Command: command, Cwd: top}
		Before(ev)
		put(t, top, "app.ts", committed)
		if said := After(ev); strings.Contains(said, "app.ts") != told {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

// The checkout that a worktree belongs to has one of its files, and not the other.
func TestAWorktreeRemoved(t *testing.T) {
	top := shop(t)
	tree := filepath.Join(filepath.Dir(top), "tree")
	shell(t, top, "git worktree add -q --detach "+tree+" HEAD && cp .env "+tree+"/.env")
	put(t, tree, "scratch.txt", "left over\nfrom a try\n")
	if said := around(t, "s", top, "git worktree remove --force "+tree); said != "" {
		t.Errorf("said %q", said)
	}
}

// What a command moved is somewhere, in a place whose name it works out.
func TestMovedAndThere(t *testing.T) {
	for _, command := range []string{
		`mv notes.txt ../n.txt; for f in a-*.txt; do mv "$f" ../"old-$f"; done`,
		`mkdir ../D; mv a-1.txt ../D/first.txt; for f in a-2.txt a-3.txt; do mv "$f" ../D/x-"$f"; done`,
		`mkdir ../D; mv notes.txt ../D/n.txt && python3 -c 'import sys, pathlib; p = pathlib.Path(sys.argv[1]); p.replace(p.with_name("z"))' ../D/n.txt`,
	} {
		top := shop(t)
		for _, name := range []string{"a-1.txt", "a-2.txt", "a-3.txt"} {
			put(t, top, name, "what is in "+name+"\nand more of it\n")
		}
		if said := around(t, "s", top, command); said != "" {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestMovingManyIsQuick(t *testing.T) {
	top := shop(t)
	full := filepath.Join(filepath.Dir(top), "full")
	for i := range 2000 {
		put(t, full, fmt.Sprintf("there-%d.txt", i), "x")
	}
	command := "mkdir ../D; mv many/* ../D/; rm -rf ../D #"
	for i := range 180 {
		put(t, top, fmt.Sprintf("many/%d.txt", i), fmt.Sprintf("work number %d\n", i))
		command += fmt.Sprintf(" ../full/none-%d", i)
	}
	ev := Event{Session: "s", Command: command, Cwd: top}
	Before(ev)
	shell(t, top, command)
	start := time.Now()
	if said := After(ev); !strings.Contains(said, "many/") {
		t.Errorf("said %q", said)
	}
	if took := time.Since(start); took > 8*time.Second {
		t.Errorf("it took %v", took)
	}
}

// Outside any checkout: an old file that a command writes over.
func TestAnOldFileWrittenOver(t *testing.T) {
	const old = "the first line of an old backup\nand its second line\nand a third\n"
	for command, told := range map[string]bool{
		"echo new >DIR/backup.sql":                                                    true,
		"echo new | tee DIR/backup.sql >/dev/null":                                    true,
		"printf 'x\\n' >DIR/n.sql; cp DIR/n.sql DIR/backup.sql":                       true,
		"cd DIR && sed -n -i 's/x/y/' backup.sql":                                     true,
		"printf 'x\\n' >DIR/n.sql; sort -o DIR/backup.sql DIR/n.sql":                  true,
		"echo more >>DIR/backup.sql":                                                  false,
		"sed -i 's/third/last/' DIR/backup.sql":                                       false,
		"cat DIR/backup.sql >DIR/copy.sql":                                            false,
		"echo new >DIR/run.log":                                                       false,
		"echo new >DIR/today.sql":                                                     false,
		"cp DIR/backup.sql DIR/backup.sql.1; echo new >DIR/backup.sql":                false,
		"mv DIR/backup.sql DIR/old.sql; echo new >DIR/backup.sql":                     false,
		"echo new &>DIR/backup.sql":                                                   true,
		`echo new >"$HOME/my backups/backup.sql"`:                                     true,
		`echo new >"${HOME}/my backups/backup.sql"`:                                   true,
		`echo new >"$HOME"/'my backups'/backup.sql`:                                   true,
		"sed -i 's/third/last/' DIR/backup.sql; touch -d '3 days ago' DIR/backup.sql": false,
		"echo new >DIR/'backup'.sql":                                                  true,
		"echo new >DIR/n; tar czf DIR/backup.sql -C DIR n":                            true,
		"echo new >DIR/n; tar -C DIR -czf DIR/backup.sql n":                           true,
	} {
		top := shop(t)
		dir := filepath.Join(filepath.Dir(top), "backups")
		if strings.Contains(command, "my backups") {
			dir = filepath.Join(filepath.Dir(top), "my backups")
		}
		for _, name := range []string{"backup.sql", "run.log", "today.sql"} {
			put(t, dir, name, map[bool]string{true: old, false: name + " has something of its own\nand more\n"}[name == "backup.sql"])
			if when := time.Now().Add(-72 * time.Hour); name != "today.sql" {
				if err := os.Chtimes(filepath.Join(dir, name), when, when); err != nil {
					t.Fatal(err)
				}
			}
		}
		time.Sleep(tick) // or the files look like the work of the session that starts now
		said := around(t, "s", top, strings.ReplaceAll(command, "DIR", dir))
		if (said != "") != told {
			t.Errorf("%s: said %q", command, said)
			continue
		}
		if told {
			restore(t, said)
			if text, _ := os.ReadFile(filepath.Join(dir, "backup.sql")); string(text) != old {
				t.Errorf("%s: came back as %q", command, text)
			}
		}
	}
}

// A backup is large more often than not. Who writes over an old one can want it back, and who
// deletes it wants the room.
func TestALargeOldFile(t *testing.T) {
	piece := strings.Repeat("INSERT INTO orders VALUES (1, 'one of many');\n", 1<<14)
	for command, told := range map[string]bool{
		"echo new >DIR/shop.sql":                                        true,
		"head -c 9000000 /dev/zero >DIR/shop.sql":                       true,
		"tar czf DIR/shop.sql -C DIR small":                             true,
		"echo new >DIR/small; echo new >DIR/shop.sql":                   true,
		"echo more >>DIR/shop.sql":                                      false,
		"cat DIR/shop.sql DIR/small >DIR/n; cp DIR/n DIR/shop.sql":      false,
		"mv DIR/shop.sql DIR/shop.old.sql; echo new >DIR/shop.sql":      false,
		"cp DIR/shop.sql DIR/shop.old.sql; echo new >DIR/shop.sql":      false,
		"mv DIR/shop.sql DIR/shop.old.sql; true >DIR/n; : DIR/shop.sql": false,
		"sed -i 's/many/more/' DIR/shop.sql":                            false,
		"rm DIR/shop.sql":                                               false,
		"true psql -f DIR/shop.sql":                                     false,
	} {
		top := shop(t)
		dir := filepath.Join(filepath.Dir(top), "backups")
		old := strings.Repeat(piece, 12) // 9 MB
		put(t, dir, "shop.sql", old)
		put(t, dir, "small", "a small one\n")
		for _, name := range []string{"shop.sql", "small"} {
			if when := time.Now().Add(-72 * time.Hour); os.Chtimes(filepath.Join(dir, name), when, when) != nil {
				t.Fatal(name)
			}
		}
		time.Sleep(tick)
		said := around(t, "s", top, strings.ReplaceAll(command, "DIR", dir))
		if strings.Contains(said, "shop.sql") != told {
			t.Errorf("%s: said %q", command, said)
			continue
		}
		if told {
			restore(t, said)
			if text(t, filepath.Join(dir, "shop.sql")) != old {
				t.Errorf("%s: another came back", command)
			}
		}
	}
}

// What a command deletes and what it writes over do not take each other's room, and neither
// does another part of the same command.
func TestOldFilesTogether(t *testing.T) {
	large := strings.Repeat("INSERT INTO orders VALUES (1, 'one of many');\n", 200_000)          // 9 MB
	huge := strings.Repeat("INSERT INTO orders VALUES (2, 'one of a great many');\n", 1_100_000) // 58 MB
	for command, back := range map[string]string{
		"rm -f DIR/shop.sql; echo new >DIR/shop.sql":                                     "shop.sql",
		"psql -c 'delete from t' >DIR/shop.sql; echo new >DIR/shop.sql":                  "shop.sql",
		"rm DIR/a.txt DIR/b.txt; echo new >DIR/huge.sql":                                 "a.txt b.txt huge.sql",
		"sed -i s/one/two/ DIR/a.txt; echo new >DIR/shop.sql":                            "shop.sql",
		"sed -n 1p DIR/a.txt\ngrep -i x DIR/a.txt; echo new >DIR/shop.sql":               "shop.sql",
		"tar -c -f DIR/a.txt -C DIR b.txt":                                               "a.txt",
		"tar -c -z -f DIR/shop.sql -C DIR b.txt":                                         "shop.sql",
		"tar --create --file=DIR/a.txt -C DIR b.txt":                                     "a.txt",
		"tar --create --file DIR/a.txt -C DIR b.txt":                                     "a.txt",
		"tar cfz DIR/a.txt -C DIR b.txt":                                                 "a.txt",
		"rm -f DIR/shop.sql":                                                             "",
		"rm -f DIR/shop.sql DIR/a.txt":                                                   "a.txt",
		"timeout 60 rm -f DIR/shop.sql":                                                  "",
		"timeout -k 5 60 tar -c -f DIR/a.txt -C DIR b.txt":                               "a.txt",
		"nice -n 5 tar --create --file DIR/shop.sql -C DIR b.txt":                        "shop.sql",
		"mkdir -p DIR/dist; mv DIR/a.txt DIR/dist/; echo new >DIR/a.txt":                 "a.txt",
		"mkdir -p DIR/old; mv DIR/shop.sql DIR/old/shop.sql; echo new >DIR/shop.sql":     "",
		"mkdir -p DIR/old; mv DIR/a.txt DIR/old/; echo new >DIR/a.txt":                   "",
		"mkdir -p DIR/old; cp DIR/shop.sql DIR/old/monday.sql; echo new >DIR/shop.sql":   "",
		"mkdir -p DIR/old; mv DIR/a.txt DIR/old/; echo new >DIR/a.txt; rm DIR/old/a.txt": "a.txt",
		"mkdir -p DIR/old; echo new >DIR/old/shop.sql; cp DIR/old/shop.sql DIR/shop.sql": "shop.sql",
	} {
		top := shop(t)
		dir := filepath.Join(filepath.Dir(top), "backups")
		all := map[string]string{"shop.sql": large, "a.txt": "one of its own\nand its second line\n", "b.txt": "another\nthat says something else\n"}
		if strings.Contains(command, "huge") {
			all["huge.sql"] = huge
		}
		for name, has := range all {
			put(t, dir, name, has)
			if when := time.Now().Add(-72 * time.Hour); os.Chtimes(filepath.Join(dir, name), when, when) != nil {
				t.Fatal(name)
			}
		}
		time.Sleep(tick)
		said := around(t, "s", top, strings.ReplaceAll(command, "DIR", dir))
		if (said != "") != (back != "") {
			t.Errorf("%s: said %q", command, said)
			continue
		}
		if back == "" {
			continue
		}
		restore(t, said)
		for _, name := range strings.Fields(back) {
			if text(t, filepath.Join(dir, name)) != all[name] {
				t.Errorf("%s: %s did not come back", command, name)
			}
		}
	}
}

func TestWhatIsWritten(t *testing.T) {
	for command, want := range map[string]string{
		"ssh-keygen -t ed25519 -N '' -f key":       "/w/key",
		"timeout 60 pg_dump -f shop.sql shop":      "/w/shop.sql",
		"sudo nice -n 10 pg_dump --file=shop.sql":  "/w/shop.sql",
		"PGUSER=me pg_dump -f shop.sql shop":       "/w/shop.sql",
		"sudo -u postgres tar czf shop.tgz shop":   "/w/shop.tgz",
		"timeout -s KILL 60 tar czf shop.tgz shop": "/w/shop.tgz",
		"sudo -s pg_dump -f shop.sql":              "/w/shop.sql",
		"./export -f shop.sql":                     "/w/shop.sql",
		"psql -f shop.sql":                         "",
		"timeout 60 psql -f shop.sql":              "",
		"rm -f shop.sql":                           "",
		"[ -f shop.sql ]":                          "",
		"unzip -o shop.zip":                        "",
		"tar -x -f shop.tar":                       "",
		"tar xzf shop.tgz":                         "",
		"tar -tf shop.tar":                         "",
		"tar czf - shop":                           "",
	} {
		if got := strings.Join(Event{Command: command, Cwd: "/w"}.written(), " "); got != want {
			t.Errorf("%s: %q", command, got)
		}
	}
}

// What a person changes in the middle of a large file is theirs, though its size stays.
func TestALargeFileMadeEveryDay(t *testing.T) {
	top := shop(t)
	dir := filepath.Join(filepath.Dir(top), "images")
	file := filepath.Join(dir, "disk.img")
	put(t, dir, "disk.img", strings.Repeat("the first of them\n", 600_000))
	for day, want := range []bool{true, false, true, false} {
		if day == 2 {
			f, err := os.OpenFile(file, os.O_WRONLY, 0)
			if err != nil {
				t.Fatal(err)
			}
			f.WriteAt([]byte("what a person put there"), 7_000_000)
			f.Close()
		}
		if when := time.Now().Add(-72 * time.Hour); os.Chtimes(file, when, when) != nil {
			t.Fatal(day)
		}
		time.Sleep(tick)
		if said := around(t, fmt.Sprint("s", day), top, "head -c 9000000 /dev/urandom >"+file); (said != "") != want {
			t.Errorf("day %d: said %q", day, said)
		}
	}
}

// A session can go on for days, and a timer makes a dump in the meantime. Nobody can say that it
// was not the session, so an old backup that is written over is told of whoever made it.
func TestABackupMadeDuringTheSession(t *testing.T) {
	for command, told := range map[string]bool{
		"echo new >DIR/shop.sql":                    true,
		"echo new | gzip >DIR/shop.SQL.gz":          true,
		"cp DIR/n DIR/shop.db":                      true,
		"echo new >DIR/today.sql":                   false, // of today, and so its own
		"echo new >DIR/notes.txt":                   false, // its own notes
		"rm DIR/shop.sql":                           false, // who deletes it wants the room
		"rm -f DIR/*.tmp; sh DIR/job":               false, // its script changed its own database
		"mv DIR/shop.sql DIR/old.sql":               false,
		"echo more >>DIR/shop.sql":                  false,
		"cp DIR/shop.sql DIR/s; echo >DIR/shop.sql": false,
	} {
		top := shop(t)
		dir := filepath.Join(filepath.Dir(top), "backups")
		put(t, dir, "n", "something new\n")
		around(t, "s", top, "touch started")
		time.Sleep(tick)
		put(t, dir, "x.tmp", "of no use\n")
		put(t, dir, "job", "printf WHAT | dd conv=notrunc of='"+dir+"/shop.db'\n")
		for _, name := range []string{"shop.sql", "shop.SQL.gz", "shop.db", "today.sql", "notes.txt"} {
			put(t, dir, name, "what "+name+" had\x00in it\nand its second line\n")
			if when := time.Now().Add(-30 * time.Hour); name != "today.sql" && os.Chtimes(filepath.Join(dir, name), when, when) != nil {
				t.Fatal(name)
			}
		}
		time.Sleep(tick)
		if said := around(t, "s", top, strings.ReplaceAll(command, "DIR", dir)); (strings.Contains(said, "shop.") || strings.Contains(said, "notes") || strings.Contains(said, "today")) != told {
			t.Errorf("%s: said %q", command, said)
		} else if told {
			restore(t, said)
			for _, name := range []string{"shop.sql", "shop.SQL.gz", "shop.db"} {
				if text(t, filepath.Join(dir, name)) != "what "+name+" had\x00in it\nand its second line\n" {
					t.Errorf("%s: %s did not come back", command, name)
				}
			}
		}
	}
}

// Today's dump is about as large as the one it is written over.
func TestABinaryWrittenOver(t *testing.T) {
	was, is := "\x1f\x8b\x00"+strings.Repeat("what was in the orders\x00", 9_000), "\x1f\x8b\x00"+strings.Repeat("and what is in there now\x00", 9_000)
	large := strings.Repeat("\x00 of a large program", 400_000)
	for _, one := range []struct {
		command, was string
		old, told    bool
	}{
		{"cat DIR/n >DIR/shop.gz", was, true, true},
		{"cp DIR/n DIR/shop.gz", was, true, true},
		{"cat DIR/n | tee DIR/shop.gz >/dev/null", was, true, true},
		{"cat DIR/n >DIR/shop.gz", was, false, false},
		{"cat DIR/n >>DIR/shop.gz", was, true, false},
		{"sh DIR/job", was, true, false},
		{"cp DIR/shop.gz DIR/old.gz; cp DIR/n DIR/shop.gz", was, true, false},
		{"cp DIR/n DIR/shop.gz", "\x1f\x8b" + large, true, true},
		{"cp DIR/program DIR/shop.gz", "\x7fELF\x00" + was, true, false}, // a newer build
		{"cat DIR/program /dev/zero | head -c 8000000 >DIR/shop.gz", "\x7fELF" + large, true, false},
		{"cp DIR/n DIR/shop.gz", "\x7fELF\x00" + was, true, true}, // it is no program any more
		{"head -c 100 DIR/program >DIR/shop.gz", "\x7fELF\x00" + was, true, true},
		{"head -c 100 DIR/program >DIR/shop.gz", "\x7fELF" + large, true, true},
		{": >DIR/shop.gz", "\x7fELF" + large, true, true},
		{"echo new >DIR/shop.gz", "MZ,Mozambique,orders\nand more of them\n", true, true},
		{"sqlite3 DIR/shop.gz 'UPDATE t SET a = 1 WHERE rowid = 7'", "a database", true, false},
		{"sqlite3 DIR/other 'CREATE TABLE u (b); WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 4000) INSERT INTO u SELECT hex(randomblob(20)) FROM n'; cp DIR/other DIR/shop.gz", "a database", true, true},
		{"cp DIR/shop.gz DIR/../next.db; sqlite3 DIR/../next.db 'UPDATE t SET a = 1 WHERE rowid = 7'; cp DIR/../next.db DIR/shop.gz", "a database", true, false}, // the same with one row changed
	} {
		top := shop(t)
		dir := filepath.Join(filepath.Dir(top), "backups")
		put(t, dir, "n", is)
		put(t, dir, "program", "\x7fELF\x00"+is)
		put(t, dir, "shop.gz", one.was)
		if one.was == "a database" {
			if _, err := exec.LookPath("sqlite3"); err != nil {
				continue
			}
			os.Remove(filepath.Join(dir, "shop.gz"))
			shell(t, dir, "sqlite3 shop.gz 'CREATE TABLE t (a); WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 4000) INSERT INTO t SELECT hex(randomblob(20)) FROM n'")
			one.was = text(t, filepath.Join(dir, "shop.gz"))
		}
		put(t, dir, "job", "cat '"+dir+"/n' >'"+dir+"/shop.gz'\n")
		if when := time.Now().Add(-30 * time.Hour); one.old && os.Chtimes(filepath.Join(dir, "shop.gz"), when, when) != nil {
			t.Fatal(one.command)
		}
		time.Sleep(tick)
		if said := around(t, "s", top, strings.ReplaceAll(one.command, "DIR", dir)); (said != "") != one.told {
			t.Errorf("%s (%d bytes, old %v): said %q", one.command, len(one.was), one.old, said)
		} else if one.told {
			restore(t, said)
			if text(t, filepath.Join(dir, "shop.gz")) != one.was {
				t.Errorf("%s: it did not come back", one.command)
			}
		}
	}
}

// A comparison that is cut off by the time keeps the copy and blames nobody.
func TestNoTimeToCompare(t *testing.T) {
	dir := t.TempDir()
	c := &checkout{Top: dir, dir: filepath.Join(dir, "kept"), until: time.Now().Add(-time.Second)}
	for name, size := range map[string]int{"small": 1000, "large": 3 * largest} {
		put(t, dir, name, strings.Repeat("x", size))
		put(t, filepath.Join(c.dir, "files"), name, strings.Repeat("x", size))
		if is, sure := c.begins(filepath.Join(dir, name), name); is != (name == "small") || sure != (name == "small") {
			t.Errorf("%s: %v %v", name, is, sure)
		}
	}
}

// Each day another session makes the report anew. It is told of once, and again when a person
// has written in it.
func TestAReportMadeEveryDay(t *testing.T) {
	top := shop(t)
	dir := filepath.Join(filepath.Dir(top), "Will's reports")
	file := filepath.Join(dir, "daily report.txt")
	put(t, dir, "daily report.txt", "what the first of them said\nand more\n")
	for day, want := range []bool{true, false, false, true, false} {
		if day == 3 {
			put(t, dir, "daily report.txt", "what I think of these numbers\nand what to do\n")
		}
		when := time.Now().Add(-30 * time.Hour)
		if err := os.Chtimes(file, when, when); err != nil {
			t.Fatal(err)
		}
		time.Sleep(20 * time.Millisecond) // else it looks written by the session that begins now
		command := fmt.Sprintf(`echo "the numbers of day %d, and all that came with them" >"%s"`, day, file)
		if said := around(t, fmt.Sprint("day", day), top, command); (said != "") != want {
			t.Errorf("day %d: said %q", day, said)
		}
	}
}

// What was changed without a word is told of when it is wiped later on.
func TestWipedAfterAQuietChange(t *testing.T) {
	top := shop(t)
	dir := filepath.Join(filepath.Dir(top), "lists")
	file := filepath.Join(dir, "todo.md")
	put(t, dir, "todo.md", "the first thing to do\nthe second thing to do\nthe third thing\nand four of them\n")
	for i, command := range []string{"sed -i s/four/4/ " + file, "echo x >" + file} {
		when := time.Now().Add(-72 * time.Hour)
		if err := os.Chtimes(file, when, when); err != nil {
			t.Fatal(err)
		}
		time.Sleep(20 * time.Millisecond)
		if said := around(t, fmt.Sprint("s", i), top, command); strings.Contains(said, "todo.md") != (i == 1) {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

// Each of these took the name of the one before it, and only the last is left.
func TestManyMovedToOneNameTheyWorkOut(t *testing.T) {
	for _, command := range []string{
		`d=today; for f in data/up/*.jpg; do mv "$f" "data/up/$d.jpg"; done`,
		"python3 - <<'EOF'\nimport glob, os, re\nfor path in sorted(glob.glob('data/up/*.jpg')):\n    folder, name = os.path.split(path)\n    os.replace(path, os.path.join(folder, re.sub(r'\\d+', '', name)))\nEOF",
	} {
		top := shop(t)
		for i := range 12 {
			put(t, top, fmt.Sprintf("data/up/photo%d.jpg", i+1), fmt.Sprintf("the picture of number %d\n", i+1))
		}
		if said := around(t, "s", top, command); !strings.Contains(said, "data/up/photo") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

// One of them was added to after the move. It is not one that another was written over.
func TestMovedAndThenChanged(t *testing.T) {
	for _, after := range []string{"echo more >>../o/x-a-1.txt", "chmod 600 ../o/x-a-1.txt", "true"} {
		top := shop(t)
		for i := range 3 {
			put(t, top, fmt.Sprintf("a-%d.txt", i), fmt.Sprintf("the text of number %d\nand more of it\n", i))
		}
		if said := around(t, "s", top, `mkdir -p ../o; for f in a-*.txt; do mv "$f" ../o/x-"$f"; done; `+after); said != "" {
			t.Errorf("%s: said %q", after, said)
		}
	}
	// And whatever else the command does there, one that was written over is told.
	for _, after := range []string{"true", "echo ok >../o/done.txt", "echo ok >>../move.log", "mv notes.txt ../o/", "chmod 644 ../o/*", "echo more >>../o/a.txt"} {
		top := shop(t)
		put(t, top, "a-1.txt", "the first of the two\n")
		put(t, top, "a-2.txt", "and the second one\n")
		if said := around(t, "s", top, `mkdir -p ../o; for f in a-1.txt a-2.txt; do mv "$f" ../o/"${f%-*}".txt; done; `+after); !strings.Contains(said, "a-1.txt") {
			t.Errorf("written over, then %s: said %q", after, said)
		}
	}
	// In a folder with too many files to look through, nobody can say that it is not there.
	top := shop(t)
	big, bin := filepath.Join(filepath.Dir(top), "big"), filepath.Join(filepath.Dir(top), "bin")
	for i := range 5100 {
		put(t, big, fmt.Sprintf("f%d", i), "")
	}
	put(t, bin, "tidyup", "#!/bin/sh\nmv ../big/n.txt ../big/zz\n")
	if err := os.Chmod(filepath.Join(bin, "tidyup"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	if said := around(t, "s", top, "mv notes.txt ../big/n.txt && tidyup ../big"); said != "" {
		t.Errorf("a full folder: said %q", said)
	}
}

// The same file, and what an earlier command left in it: another command writes over work.
func TestWrittenOverByAnotherCommand(t *testing.T) {
	top := shop(t)
	dir := filepath.Join(filepath.Dir(top), "plans")
	file := filepath.Join(dir, "plan.md")
	put(t, dir, "plan.md", "an old plan that nobody needs\nand its second line\n")
	for i, command := range []string{"printf 'what the research says\\nin so many words\\n' >" + file, "echo x >" + file} {
		when := time.Now().Add(-30 * time.Hour)
		if err := os.Chtimes(file, when, when); err != nil {
			t.Fatal(err)
		}
		time.Sleep(20 * time.Millisecond)
		if said := around(t, fmt.Sprint("s", i), top, command); !strings.Contains(said, "plan.md") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestArgumentsKeepBackslashes(t *testing.T) {
	for text, want := range map[string]string{`"C:\Users\me\repo"`: `C:\Users\me\repo`, `"$HOME/a b"`: "$HOME/a b", `"$HOME"/'a b'/c`: "$HOME/a b/c"} {
		if got := arguments("cd " + text); len(got) != 2 || got[1] != want {
			t.Errorf("%s: got %q", text, got)
		}
	}
}

// With no time left to look for them, files that a command moved are not called lost.
func TestMovedWithNoTimeLeft(t *testing.T) {
	c := &checkout{Top: t.TempDir(), until: time.Now().Add(-time.Second)}
	one := loss{path: "a.txt"}
	if c.follow(Event{Command: "mv a.txt ../b", Cwd: c.Top}, &one); !one.late || one.sure || one.came {
		t.Errorf("got %+v", one)
	}
}
