//go:build unix

package spare

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// history is a shop with a remote, and with work that only it has: a commit, a branch and two
// stashes.
func history(t *testing.T, remote bool) (top string) {
	t.Helper()
	top = shop(t)
	aside, pause := pack, between
	pack = func(top, dir string, wait bool) { repack(top, dir) } // at once, not in a process of its own
	between = 0
	t.Cleanup(func() { pack, between = aside, pause })
	if remote {
		shell(t, top, "git init -q --bare ../remote.git && git remote add origin ../remote.git && git push -q origin HEAD")
	}
	shell(t, top, "git switch -qc prices && echo 12 >prices.txt && git add prices.txt && git commit -qm prices -- prices.txt && git switch -q -")
	shell(t, top, "git add app.ts && git commit -qm 'five lines' -- app.ts")
	for _, text := range []string{"older", "newer"} {
		shell(t, top, "echo "+text+" >>app.ts && git stash push -qm "+text)
	}
	put(t, top, "app.ts", "one\ntwo\nthree\nfour\nfive, not committed\nsix\n")
	return top
}

const ofGit = "git log --all --format=%s | sort && git branch --format='%(refname:short)' && git stash list && git status --short && cat app.ts .env && git show stash@{1}:app.ts | tail -n 1"

func TestARepositoryDeletedByAProgram(t *testing.T) {
	for name, command := range map[string]string{
		"python": `python3 -c 'import shutil; shutil.rmtree("../shop")'`,
		"find":   "find . -mindepth 1 -delete",
	} {
		for _, remote := range []bool{true, false} {
			t.Run(name, func(t *testing.T) {
				top := history(t, remote)
				was := shell(t, top, ofGit)
				ev := Event{Session: "s", Command: command, Cwd: top}
				Before(ev)
				run := exec.Command("bash", "-c", command)
				run.Dir = top
				if out, err := run.CombinedOutput(); err != nil {
					t.Fatal(err, string(out))
				}
				said := After(ev)
				if !strings.Contains(said, "2 commits and 2 stashes") && remote || !strings.Contains(said, "no remote has") {
					t.Fatalf("said %q", said)
				}
				restore(t, said)
				if is := shell(t, top, ofGit); is != was {
					t.Errorf("is\n%s\nwas\n%s", is, was)
				}
				if again := around(t, "s", top, "touch x"); again != "" {
					t.Errorf("then said %q", again)
				}
			})
		}
	}
}

func TestARepositoryReplacedByAFreshClone(t *testing.T) {
	top := history(t, true)
	said := around(t, "s", top, `python3 -c 'import shutil, subprocess
shutil.rmtree(".git")
subprocess.run(["git", "clone", "-q", "../remote.git", "../fresh"], check=True)
shutil.move("../fresh/.git", ".git")'`)
	if !strings.Contains(said, "has lost what no remote has: 2 commits and 2 stashes") {
		t.Fatalf("said %q", said)
	}
	branch := strings.TrimSpace(shell(t, top, "git branch --show-current"))
	restore(t, said)
	if is := shell(t, top, "git log -1 --format=%s && git log -1 --format=%s prices && git log --format=%s --branches='"+branch+"-kept-*' -1 && git stash list"); is != "start\nprices\nfive lines\nstash@{0}: On "+branch+": newer\nstash@{1}: On "+branch+": older\n" {
		t.Errorf("has %q", is)
	}
}

func TestQuietAboutCommits(t *testing.T) {
	top := history(t, true)
	for _, command := range []string{
		"touch x",
		"git commit -q --amend -m 'five of them'",
		"git branch -qD prices",
		"git stash drop -q",
		"git checkout -q --detach && git checkout -q -",
		"git push -q origin --all",
		"git gc -q",
		"git stash clear",
		`cd .. && python3 -c 'import shutil; shutil.rmtree("shop/.git")'`, // a remote has all of it
	} {
		if said := around(t, "s", top, command); strings.Contains(said, "no remote has") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestTheRemoteIsGone(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	ev := Event{Session: "s", Command: "python3 clean.py", Cwd: top}
	Before(ev)
	shell(t, top, `python3 -c 'import shutil; shutil.rmtree(".git")' && mv ../remote.git ../away.git`)
	_, way, _ := strings.Cut(After(ev), "To get it back: ")
	if out, err := exec.Command("bash", "-c", way).CombinedOutput(); err == nil || !strings.Contains(string(out), "Run this again") {
		t.Errorf("%v %s", err, out)
	}
	if _, err := os.Lstat(filepath.Join(top, ".git")); err == nil {
		t.Error("half a repository is left")
	}
	shell(t, top, "mv ../away.git ../remote.git")
	shell(t, "/", way)
	if is := shell(t, top, "git log --format=%s"); is != "five lines\nstart\n" {
		t.Errorf("has %q", is)
	}
}

func TestPacksCountAndGo(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	store, _ := open()
	dir := folder(store, top)
	if last := lastPack(dir); last == "" {
		t.Fatal("no pack")
	}
	shell(t, top, "git commit -q --allow-empty -m more")
	around(t, "s", top, "touch y")
	if all, _ := filepath.Glob(filepath.Join(dir, "commits-*")); len(all) != 1 {
		t.Errorf("%d packs", len(all))
	}
	before := ceiling
	ceiling = 0
	t.Cleanup(func() { ceiling = before })
	sweep(store)
	if last := lastPack(dir); last != "" {
		t.Error("the pack stays when the copies go")
	}
	ceiling = before
	around(t, "s", top, "touch z")
	if last := lastPack(dir); last == "" {
		t.Error("no pack after that")
	}
}

func TestALinkedWorktreeHasNoPack(t *testing.T) {
	top := history(t, true)
	shell(t, top, "git worktree add -q ../side")
	side := filepath.Join(filepath.Dir(top), "side")
	if said := around(t, "s", side, "echo 1 >new && git add new && git commit -qm new -- new && rm .git"); strings.Contains(said, "no remote has") {
		t.Errorf("said %q", said)
	}
	store, _ := open()
	if last := lastPack(folder(store, side)); last != "" {
		t.Error("has a pack")
	}
}

func TestOtherKindsOfRepository(t *testing.T) {
	for _, kind := range []string{"--object-format=sha256", "--ref-format=reftable"} {
		t.Run(kind, func(t *testing.T) {
			history(t, false) // for the settings
			top := filepath.Join(os.Getenv("HOME"), "other")
			if exec.Command("git", "init", "-q", kind, top).Run() != nil {
				t.Skip("this Git does not know it")
			}
			shell(t, top, "git config user.name dev && git config user.email dev@example.com && echo 1 >a && git add a && git commit -qm one && echo 2 >a")
			stashes := "0"
			if run := exec.Command("git", "-C", top, "stash", "-q"); run.Run() == nil { // Git 2.43 cannot, with sha256
				stashes = "1"
			}
			was := shell(t, top, "cat a")
			ev := Event{Session: "s", Command: "python3 clean.py", Cwd: top}
			Before(ev)
			shell(t, top, `python3 -c 'import shutil; shutil.rmtree(".git")'`)
			restore(t, After(ev))
			if is := strings.Fields(shell(t, top, "git log --format=%s && git stash list | wc -l")); strings.Join(is, " ") != "one "+stashes {
				t.Errorf("has %q", is)
			}
			if is := shell(t, top, "cat a"); is != was {
				t.Errorf("a is %q, was %q", is, was)
			}
		})
	}
}

// The hook goes with the home folder, or belongs to an agent that shows no message.
func TestNobodyWasToldOfTheCommits(t *testing.T) {
	top := history(t, true)
	was := shell(t, top, ofGit)
	around(t, "s", top, "touch x")
	store, _ := open()
	shell(t, top, `rm x && python3 -c 'import shutil; shutil.rmtree("../shop")'`)
	general := filepath.Join(folder(store, top), "restore")
	said := shell(t, "/", "sh "+quoted(general))
	_, way, ok := strings.Cut(said, "if the Git repository lost commits: ")
	if !ok {
		t.Fatalf("said %q", said)
	}
	shell(t, "/", way)
	shell(t, top, "rm -f x")
	if is := shell(t, top, ofGit); is != was {
		t.Errorf("is\n%s\nwas\n%s", is, was)
	}
}

func TestAllIsCommitted(t *testing.T) {
	top := history(t, true)
	shell(t, top, "rm -rf .env notes.txt data node_modules && git commit -qam six")
	around(t, "s", top, "touch /dev/null")
	store, _ := open()
	shell(t, top, `python3 -c 'import shutil; shutil.rmtree("../shop")'`)
	_, way, _ := strings.Cut(shell(t, "/", "sh "+quoted(filepath.Join(folder(store, top), "restore"))), "if the Git repository lost commits: ")
	shell(t, "/", way)
	if is := shell(t, top, "git log -1 --format=%s && git status --short && tail -n 1 app.ts"); is != "six\nsix\n" {
		t.Errorf("has %q", is)
	}
}
