//go:build unix

package spare

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

// history is a shop with a remote, and with work that only it has: a commit, a branch and two
// stashes.
func history(t *testing.T, remote bool) (top string) {
	t.Helper()
	top = shop(t)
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
	if !strings.Contains(said, "is another one now, without what no remote had of the last: 2 commits and 2 stashes") {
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

func TestSwappedForAFreshClone(t *testing.T) {
	for command, told := range map[string]bool{
		"cd .. && mv shop broken && git clone -q remote.git shop && rm -rf broken":                                                 true,
		"cd .. && mv shop else/broken && git clone -q remote.git shop && rm -rf else/broken":                                       true,
		"mv BASE/shop BASE/else && git clone -q BASE/remote.git BASE/shop && rm -rf BASE/else/shop":                                true,
		"cd .. && mv shop broken && git clone -q remote.git shop && cp shop/app.ts x && rm -rf broken":                             true,
		"cd .. && mv shop broken && git clone -q \"$PWD/remote.git\" shop && rm -rf broken":                                        true,
		"cd .. && mv shop broken && ls broken && git clone -q remote.git shop && rm -rf broken":                                    true,
		"cd .. && mv shop broken && git clone -q remote.git shop && sh pack.sh && rm -rf broken":                                   false,
		"npm() { cp -r $2 kept; }; cd .. && mv shop broken && git clone -q remote.git shop && npm install broken && rm -rf broken": false,
		"cd .. && mv shop broken && git clone -q remote.git shop && git -C shop add -A && rm -rf broken":                           false,
		"cd .. && mv shop broken && git clone -q remote.git shop":                                                                  false,
		"cd .. && mv shop broken && git clone -q remote.git shop && mv broken else/ && rm -rf broken":                              false,
		"cd .. && mv shop broken && git clone -q remote.git shop && tar cf b.tar broken && rm -rf broken":                          false,
		"cd .. && mv shop broken && git clone -q remote.git shop && cd broken && tar cf ../b.tar . && cd .. && rm -rf broken":      false,
		"cd .. && mv shop broken && git clone -q remote.git shop && tar cf b.tar bro* && rm -rf broken":                            false,
	} {
		top := history(t, true)
		put(t, top, ".env.local", "KEY=1\n")
		base := filepath.Dir(top)
		shell(t, top, "mkdir ../else && echo 'tar cf b.tar broken' >../pack.sh")
		said := around(t, "s", top, strings.ReplaceAll(command, "BASE", base))
		if strings.Contains(said, ".env.local") != told {
			t.Errorf("%s: said %q", command, said)
		}
		if !told {
			continue
		}
		restore(t, said)
		for name, want := range map[string]string{".env.local": "KEY=1\n", ".env": "TOKEN=first\n", "notes.txt": "call the bank\nask for the form\n", "app.ts": "one\ntwo\nthree\nfour\nfive, not committed\nsix\n"} {
			if is := text(t, filepath.Join(top, name)); is != want {
				t.Errorf("%s: %s is %q", command, name, is)
			}
		}
		if is := shell(t, top, "git stash list | wc -l && git log -1 --format=%s prices"); strings.Join(strings.Fields(is), " ") != "2 prices" {
			t.Errorf("%s: has %q", command, is)
		}
	}
}

const wipe = `python3 -c 'import shutil; shutil.rmtree(".git")'`
const swap = `python3 -c 'import shutil, subprocess
shutil.rmtree(".git")
subprocess.run(["git", "clone", "-q", "../remote.git", "../fresh"], check=True)
shutil.move("../fresh/.git", ".git")'`

func squeezed(text string) string { return strings.Join(strings.Fields(text), " ") }

func TestCommitsRightAfterAPack(t *testing.T) {
	top := history(t, true)
	between = 300 * time.Millisecond
	for _, name := range []string{"first", "second"} {
		around(t, "s", top, "git commit -q --allow-empty -m "+name)
	}
	around(t, "s", top, "git stash push -qm precious")
	restore(t, around(t, "s", top, wipe))
	if is := squeezed(shell(t, top, "git log -2 --format=%s && git stash list | wc -l")); is != "second first 3" {
		t.Errorf("has %q", is)
	}
}

func TestTheOnlyPackStays(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	store, _ := open()
	dir := folder(store, top)
	last := lastPack(dir)
	shell(t, top, swap)
	repack(top, dir) // of a process that has waited since
	if is := lastPack(dir); is != last {
		t.Fatalf("%q instead of %q", is, last)
	}
	ev := Event{Session: "s", Command: "python3 clean.py", Cwd: top}
	Before(ev)
	was := listing
	listing = time.Nanosecond // Git does not answer in time
	said := After(ev)
	listing = was
	if !strings.Contains(said, "is another one now") {
		t.Errorf("said %q", said)
	}
	restore(t, said)
	if is := squeezed(shell(t, top, "git log -1 --format=%s prices")); is != "prices" {
		t.Errorf("has %q", is)
	}
}

func TestGitCleansUp(t *testing.T) {
	const now = " && git reflog expire --expire=now --all && git gc -q --prune=now"
	for _, command := range []string{
		"git branch -qD prices" + now,
		"git commit -q --amend -m 'five of them'" + now,
		"git stash drop -q" + now,
		"FILTER_BRANCH_SQUELCH_WARNING=1 git filter-branch -f --index-filter 'git rm -q --cached --ignore-unmatch prices.txt' prices >/dev/null 2>&1" + now,
	} {
		top := history(t, true)
		shell(t, top, "git checkout -q app.ts")
		around(t, "s", top, "touch x")
		if said := around(t, "s", top, command) + around(t, "s", top, "touch y"); strings.Contains(said, "no remote") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestARepositoryThatWasMoved(t *testing.T) {
	for _, command := range []string{
		"cd .. && mv shop shop2",
		`cd .. && mv shop "shop-$(date +%s)"`,
		"mv .git ../saved.git",
		"cd .. && mkdir -p a/b && mv shop a/b/",
		"git init -q --separate-git-dir ../apart.git",
		`python3 -c 'import os; os.rename("../shop", "../elsewhere")'`,
		"echo HOV_GUARD_REMOVE=BASE/shop; " + wipe,
	} {
		top := history(t, true)
		around(t, "s", top, "touch x")
		said := around(t, "s", top, command)
		if _, err := os.Lstat(top); err != nil {
			shell(t, filepath.Dir(top), "git clone -q remote.git shop")
			said += around(t, "s", top, "touch y")
		}
		if strings.Contains(said, "no remote") {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

func TestTheWayBackIntoAnotherRepository(t *testing.T) {
	for name, c := range map[string]struct{ before, meanwhile, want string }{
		"a commit on no branch":    {"git checkout -q --detach && git commit -qm loose --allow-empty", "", "git log --branches='kept-*' -1 --format=%s | grep loose"},
		"a branch in the way":      {"git branch feat prices", "git branch feat/new", "git log -1 --format=%s feat-kept-$(git rev-parse --short=7 prices) | grep prices"},
		"a branch below":           {"git branch feat/new prices", "git branch feat", "git branch --contains prices | grep kept"},
		"newer stashes stay first": {"true", "echo mine >>app.ts && git add app.ts && git -c user.name=a -c user.email=a@example.com stash push -qm mine", "git stash list | wc -l | grep 1 && git stash list | grep mine && git for-each-ref refs/hov-guard | wc -l | grep 2"},
		"a branch that went on":    {"git branch far prices", "git branch far && git -c user.name=a -c user.email=a@example.com commit-tree -m more -p far 'far^{tree}' | xargs git update-ref refs/heads/far", "git log -1 --format=%s far | grep more && git branch --list 'far-kept-*' | grep far"},
	} {
		t.Run(name, func(t *testing.T) {
			top := history(t, true)
			shell(t, top, "git checkout -q app.ts && "+c.before)
			around(t, "s", top, "touch x")
			said := around(t, "s", top, swap+" && git reset -q && git checkout -q app.ts\n"+c.meanwhile)
			restore(t, said)
			shell(t, top, c.want)
			restored := shell(t, top, "git for-each-ref && git stash list && git status --short")
			restore(t, said)
			if again := shell(t, top, "git for-each-ref && git stash list && git status --short"); again != restored {
				t.Errorf("then\n%s\nwas\n%s", again, restored)
			}
			shell(t, top, "git fsck --no-dangling")
		})
	}
}

func TestWorkOnAKeptBranch(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	said := around(t, "s", top, swap)
	restore(t, said)
	kept := strings.TrimSpace(shell(t, top, "git branch --list '*-kept-*' --format='%(refname:short)'"))
	shell(t, top, "git switch -qf "+kept+" && git config user.name dev && git config user.email dev@example.com && git commit -q --allow-empty -m new-work")
	restore(t, said)
	if is := squeezed(shell(t, top, "git log -1 --format=%s "+kept)); is != "new-work" {
		t.Errorf("%s is at %q", kept, is)
	}
}

func TestGoneFromTheRemote(t *testing.T) {
	top := history(t, true)
	shell(t, top, "git remote add dead ../nowhere.git && git switch -qc topic && git commit -qm pushed --allow-empty && git push -q origin topic && git commit -qm on-top --allow-empty")
	around(t, "s", top, "touch x")
	shell(t, top, "git -C ../remote.git branch -D topic && git -C ../remote.git reflog expire --expire=now --all && git -C ../remote.git gc -q --prune=now")
	was := shell(t, top, ofGit)
	restore(t, around(t, "s", top, wipe))
	if is := shell(t, top, ofGit); is != was {
		t.Errorf("is\n%s\nwas\n%s", is, was)
	}
	shell(t, top, "git fsck --no-dangling")
}

func TestAWayBackThatWasCutOff(t *testing.T) {
	top := history(t, true)
	shell(t, top, "rm x 2>/dev/null; true")
	was := shell(t, top, ofGit)
	said := around(t, "s", top, wipe)
	shell(t, top, "git init -q --bare .git.coming-back")
	restore(t, said)
	if is := shell(t, top, ofGit); is != was {
		t.Errorf("is\n%s\nwas\n%s", is, was)
	}
	shell(t, top, "touch .git/hov-guard/unfinished && rm .gitignore")
	restore(t, said)
	if is := shell(t, top, ofGit); is != was {
		t.Errorf("then\n%s\nwas\n%s", is, was)
	}
}

func TestTheWayBackLeavesAWorktreeAlone(t *testing.T) {
	top := history(t, true)
	said := around(t, "s", top, wipe)
	shell(t, top, "git init -q ../own && rm -rf ../own/.git/hooks && echo 'gitdir: ../own/.git' >.git")
	way := strings.TrimPrefix(back.FindString(said), "To get it back: ")
	if out, err := exec.Command("bash", "-c", way).CombinedOutput(); err == nil || !strings.Contains(string(out), "Nothing was changed") {
		t.Errorf("%v %s", err, out)
	}
	if is := text(t, filepath.Join(top, ".git")); is != "gitdir: ../own/.git\n" {
		t.Errorf(".git is %q", is)
	}
}

// A partial clone names a program to get the rest with, and the checkout can be somebody else's.
func TestAPackRunsNothingOfTheCheckout(t *testing.T) {
	top := history(t, true)
	shell(t, top, `ran="touch '$(dirname "$PWD")/ran'"
		for one in core.sshCommand core.alternateRefsCommand core.pager core.gitProxy remote.origin.uploadpack uploadpack.packObjectsHook credential.helper; do git config $one "$ran; false"; done
		git config core.hooksPath ../hooks && mkdir ../hooks && for one in reference-transaction post-index-change; do printf '#!/bin/sh\n%s\n' "$ran" >../hooks/$one; done && chmod +x ../hooks/*
		git config core.repositoryFormatVersion 1 && git config extensions.partialClone origin && git config remote.origin.promisor true && git config protocol.file.allow always
		gone=$(git rev-parse prices:prices.txt) && rm -f .git/objects/$(echo $gone | cut -c1-2)/$(echo $gone | cut -c3-) ../ran`)
	around(t, "s", top, "touch x")
	around(t, "s", top, "touch y; "+wipe)
	if _, err := os.Stat(filepath.Join(filepath.Dir(top), "ran")); err == nil {
		t.Fatal("it ran a program of the checkout")
	}
}

// An mv that works something out says nothing of the repository unless that can be what it moved.
func TestAnotherThingWasMoved(t *testing.T) {
	for command, want := range map[string]string{
		`D=$PWD/..; mv ../x.log "$D/x.old"; ` + wipe:                   "is gone, and with it",
		`D=$PWD/..; mv "$D/x.log" "$D/x.old"; ` + wipe:                 "was moved or is gone, and with it",
		`D=$PWD/..; mv ../shop.log "$D/shop-$(date +%s).log"; ` + wipe: "is gone, and with it",
	} {
		top := history(t, true)
		shell(t, top, "touch ../x.log ../shop.log")
		around(t, "s", top, "touch x")
		if said := around(t, "s", top, command); !strings.Contains(said, want) {
			t.Errorf("%s: said %q", command, said)
		}
	}
}

// A clone of a folder on the same disk has every object, and no way to the stash.
func TestReplacedByACloneOfItself(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	said := around(t, "s", top, `python3 -c 'import shutil, subprocess
subprocess.run(["git", "clone", "-q", ".", "../fresh"], check=True)
shutil.rmtree(".git")
shutil.move("../fresh/.git", ".git")'`)
	if !strings.Contains(said, "2 stashes") {
		t.Fatalf("said %q", said)
	}
	restore(t, said)
	if is := squeezed(shell(t, top, "git stash list | wc -l")); is != "2" {
		t.Errorf("has %s stashes", is)
	}
	if again := around(t, "s", top, "touch y"); again != "" {
		t.Errorf("then said %q", again)
	}
}

func TestTheWayBackFetchesWhatIsMissing(t *testing.T) {
	for name, instead := range map[string]string{
		"a new repository":                "git init -q",
		"a shallow clone":                 "git clone -q --depth 1 \"file://$(cd .. && pwd)/remote.git\" ../fresh && mv ../fresh/.git .git",
		"an address that needs a setting": "git init -q",
	} {
		t.Run(name, func(t *testing.T) {
			top := history(t, true)
			shell(t, top, "for i in 1 2 3; do git commit -q --allow-empty -m pushed$i; done; git push -q origin HEAD; git commit -q --allow-empty -m mine")
			if strings.Contains(name, "setting") {
				shell(t, top, "git config url.\"$(cd .. && pwd)/\".insteadOf ours: && git remote set-url origin ours:remote.git && git fetch -q")
			}
			around(t, "s", top, "touch x")
			said := around(t, "s", top, wipe)
			shell(t, top, instead)
			restore(t, said)
			if is := squeezed(shell(t, top, "git log --all --format=%s | grep -c -e pushed -e mine -e prices; git stash list | wc -l; git for-each-ref refs/hov-guard/remote | wc -l")); is != "5 2 0" {
				t.Errorf("has %q", is)
			}
			if is := shell(t, top, "git status --short"); strings.Contains(is, "?? app.ts") {
				t.Errorf("status\n%s", is)
			}
			shell(t, top, "git fsck --no-dangling")
		})
	}
}

// Somebody makes a repository in the same place while the old one is put together.
func TestTheWayBackLeavesANewRepositoryAlone(t *testing.T) {
	top := history(t, true)
	around(t, "s", top, "touch x")
	said := around(t, "s", top, wipe)
	real := strings.TrimSpace(shell(t, top, "command -v git"))
	put(t, top, "../bin/git", "#!/bin/sh\nif [ \"$1\" = fetch ]; then (unset GIT_DIR; cd '"+top+"' && "+real+" init -q && "+real+" -c user.name=a -c user.email=a@example.com commit -q --allow-empty -m meanwhile); fi\nexec "+real+" \"$@\"\n")
	shell(t, top, "chmod +x ../bin/git")
	found := back.FindStringSubmatch(said)
	if found == nil {
		t.Fatalf("said %q", said)
	}
	run := exec.Command("sh", "-c", found[1])
	run.Env = append(os.Environ(), "PATH="+filepath.Join(filepath.Dir(top), "bin")+":"+os.Getenv("PATH"))
	out, err := run.CombinedOutput()
	if err == nil || !strings.Contains(string(out), "None of that is in place") {
		t.Errorf("%v: %s", err, out)
	}
	if is := squeezed(shell(t, top, "git log --format=%s")); is != "meanwhile" {
		t.Errorf("has %q", is)
	}
}

// The names and addresses of remotes come from the checkout, which can be somebody else's.
func TestTheWayBackRunsNothingOfTheCheckout(t *testing.T) {
	for name, settings := range map[string]string{
		"a name":     `[remote "--upload-pack=RUN"]` + "\n\turl = .\n",
		"an address": `[remote "x"]` + "\n\turl = --upload-pack=RUN\n",
	} {
		for _, instead := range []string{"true", "git init -q"} {
			top := history(t, true)
			base := filepath.Dir(top)
			put(t, base, "run", "#!/bin/sh\ntouch '"+base+"/ran'\n")
			shell(t, base, "chmod +x run")
			put(t, base, "more", strings.ReplaceAll(settings, "RUN", base+"/run"))
			shell(t, top, "git commit -q --allow-empty -m pushed && git push -q origin HEAD && git commit -q --allow-empty -m mine && cat ../more >>.git/config")
			around(t, "s", top, "touch x")
			said := around(t, "s", top, wipe)
			shell(t, top, instead)
			found := back.FindStringSubmatch(said)
			if found == nil {
				t.Fatalf("said %q", said)
			}
			out, _ := exec.Command("sh", "-c", found[1]).CombinedOutput()
			if _, err := os.Stat(filepath.Join(base, "ran")); err == nil {
				t.Errorf("%s, %s: ran a program: %s", name, instead, out)
			}
			if is := squeezed(shell(t, top, "git log --all --format=%s | grep -c -e pushed -e mine")); is != "2" {
				t.Errorf("%s, %s: has %q: %s", name, instead, is, out)
			}
		}
	}
}

// A branch that is there only under the name of another remote goes with the next fetch.
func TestABranchThatOnlyAnotherRemoteHas(t *testing.T) {
	top := history(t, false)
	shell(t, top, "git stash clear")
	around(t, "s", top, "touch x")
	said := around(t, "s", top, `python3 -c 'import shutil, subprocess
subprocess.run(["git", "clone", "-q", ".", "../fresh"], check=True)
shutil.rmtree(".git")
shutil.move("../fresh/.git", ".git")'`)
	restore(t, said)
	if is := squeezed(shell(t, top, "git for-each-ref --format='%(subject)' refs/heads/prices")); is != "prices" {
		t.Errorf("said %q, has %q", said, is)
	}
}

// A script in one folder deletes the checkout beside it, and the command says nothing of it.
func TestACheckoutDeletedFromElsewhere(t *testing.T) {
	for name, script := range map[string]string{
		"the folder": `import shutil; shutil.rmtree("../sh" + "op")`,
		"all in it":  "import os, shutil\nfor name in os.listdir('../sh' + 'op'):\n    path = '../sh' + 'op/' + name\n    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)",
	} {
		t.Run(name, func(t *testing.T) {
			top := history(t, true)
			was := shell(t, top, ofGit)
			put(t, filepath.Dir(top), "tools/clean.py", script)
			tools := filepath.Join(filepath.Dir(top), "tools")
			if said := around(t, "s", top, "touch x && rm x"); said != "" {
				t.Fatalf("said %q", said)
			}
			said := around(t, "s", tools, "python3 clean.py")
			if !strings.Contains(said, "2 commits and 2 stashes") || !strings.Contains(said, "while this command ran") || !strings.Contains(said, ".env") {
				t.Fatalf("said %q", said)
			}
			restore(t, said)
			if is := shell(t, top, ofGit); is != was {
				t.Errorf("is\n%s\nwas\n%s", is, was)
			}
			for _, cwd := range []string{tools, top, tools} {
				if again := around(t, "s", cwd, "touch y"); again != "" {
					t.Errorf("then said %q", again)
				}
			}
		})
	}
}

// Whoever closes a checkout between two commands knows of it, and so does one who names it.
func TestACheckoutThatWentOtherwise(t *testing.T) {
	for name, c := range map[string]struct {
		first, before, command string
	}{
		"between two commands":   {"s", "rm -rf shop", "touch y"},
		"by another session":     {"other", "", "python3 clean.py"},
		"by a command and named": {"s", "", "HOV_GUARD_REMOVE=$PWD/shop rm -rf shop"},
		"moved":                  {"s", "", "mv shop store"},
	} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			put(t, filepath.Dir(top), "clean.py", `import shutil; shutil.rmtree("sh" + "op")`)
			around(t, c.first, top, "touch data/x")
			for _, one := range []string{".env", "notes.txt", "data/local.db"} { // the session's own, or a test of whose they are
				put(t, top, one, "made by a program\n")
			}
			around(t, c.first, top, "touch .env notes.txt data/local.db")
			if c.before != "" {
				shell(t, filepath.Dir(top), c.before)
			}
			said := around(t, "s", filepath.Dir(top), c.command)
			if named := strings.Contains(c.command, "rm -rf shop"); strings.Contains(said, "this command deleted") != named || !named && said != "" {
				t.Errorf("said %q", said)
			}
			if said := around(t, "s", filepath.Dir(top), "touch z"); said != "" {
				t.Errorf("then said %q", said)
			}
		})
	}
}

// A disk that was taken off has not lost anything, and one that does not answer holds nobody up:
// what is known of the others counts.
func TestACheckoutOnAnotherDisk(t *testing.T) {
	top := shop(t)
	base := filepath.Dir(top)
	around(t, "s", top, "touch x")
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	if got := workIn(store, "s"); len(got.Tops) != 1 || got.Tops[top].Disk != diskOf(top) || len(got.Runs) > 0 {
		t.Fatalf("the list is %v", got)
	}
	change(store, "s", func(w *work) { w.Tops[top] = workplace{Disk: 1} })
	shell(t, base, "mv shop away")
	if said := around(t, "s", base, "touch y"); said != "" {
		t.Errorf("said %q", said)
	}
	if got := workIn(store, "s"); len(got.Tops) != 1 {
		t.Errorf("then the list is %v", got)
	}
	was, free := there, make(chan bool)
	t.Cleanup(func() { close(free); there = was })
	there = func(top string) error {
		if strings.HasSuffix(top, "/hangs") {
			<-free
		}
		return was(top)
	}
	change(store, "s", func(w *work) {
		w.Tops = map[string]workplace{top: {Disk: diskOf(top)}, "/hangs": {Disk: 1}}
	})
	start := time.Now()
	if gone, _ := missing(store, "s"); len(gone) != 1 || gone[0] != top || time.Since(start) > 10*answers {
		t.Errorf("gone: %q after %s", gone, time.Since(start))
	}
}

// Two agents of one session have a command running when a script of one takes the checkout. In
// whatever order the hooks come, the one with the script hears of it. The other can hear of it too,
// since nobody can say which of the two did it, and is not told that it did.
func TestACheckoutDeletedWhileAnotherRuns(t *testing.T) {
	const script, other = "python3 clean.py", "npm test"
	for name, order := range map[string]string{
		"the other starts later and ends first": "main> helper> <helper <main",
		"the other starts later and ends last":  "main> helper> <main <helper",
		"the other starts first and ends first": "helper> main> <helper <main",
		"the other starts first and ends last":  "helper> main> <main <helper",
	} {
		t.Run(name, func(t *testing.T) {
			top := shop(t)
			base := filepath.Dir(top)
			around(t, "s", top, "touch x")
			put(t, base, "clean.py", `import shutil; shutil.rmtree("sh" + "op")`)
			mine := Event{Session: "s", Command: script, Cwd: base}
			theirs := Event{Session: Agent("s", "helper"), Command: other, Cwd: base}
			said := map[string]string{}
			for _, step := range strings.Fields(order) {
				switch step {
				case "main>":
					Before(mine)
					shell(t, base, script)
				case "helper>":
					Before(theirs)
				case "<helper":
					said["helper"] = After(theirs)
				case "<main":
					said["main"] = After(mine)
				}
			}
			if !strings.Contains(said["main"], ".env") || strings.Contains(said["helper"], "this command deleted") {
				t.Errorf("the one with the script heard %q, the other %q", said["main"], said["helper"])
			}
			for _, one := range []string{"s", Agent("s", "helper"), Agent("s", "third")} {
				if again := around(t, one, base, "touch y"); again != "" {
					t.Errorf("then said %q", again)
				}
			}
			restore(t, said["main"])
			if got := text(t, filepath.Join(top, ".env")); got != "TOKEN=first\n" {
				t.Errorf(".env is %q", got)
			}
		})
	}
}

// A script in the background takes it after its command came back.
func TestACheckoutDeletedInTheBackground(t *testing.T) {
	top := shop(t)
	base := filepath.Dir(top)
	around(t, "s", top, "touch x")
	ev := Event{Session: "s", Command: "python3 clean.py", Cwd: base}
	Before(ev)
	ev.Goes = true
	if said := After(ev); said != "" {
		t.Errorf("said %q", said)
	}
	shell(t, base, "rm -rf shop")
	if said := around(t, "s", base, "touch y"); !strings.Contains(said, ".env") || !strings.Contains(said, "may have done this on purpose") {
		t.Errorf("said %q", said) // or somebody else did it since
	}
	if said := around(t, "s", base, "touch z"); said != "" {
		t.Errorf("then said %q", said)
	}
}

// When others are at work in the copies, the next command says it.
func TestACheckoutDeletedWhileItsCopiesAreBusy(t *testing.T) {
	top := shop(t)
	base := filepath.Dir(top)
	around(t, "s", top, "touch x")
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	ev := Event{Session: "s", Command: "python3 clean.py", Cwd: base}
	Before(ev)
	shell(t, base, "rm -rf shop")
	free := lock(filepath.Join(folder(store, top), "lock"), time.Second)
	said := After(ev)
	free()
	if said != "" {
		t.Errorf("said %q", said)
	}
	if said := around(t, "s", base, "touch y"); !strings.Contains(said, ".env") {
		t.Errorf("then said %q", said)
	}
}

// What two agents pass to each other is heard by the right one, once, with the folders counted once,
// also when it is passed while that one's hook is at work.
func TestWhatAnotherAgentWasTold(t *testing.T) {
	base := filepath.Dir(shop(t))
	store, err := open()
	if err != nil {
		t.Fatal(err)
	}
	mine, theirs := Event{Session: "s", Command: "npm test", Cwd: base}, Event{Session: Agent("s", "helper"), Command: "make", Cwd: base}
	Before(mine)
	Before(theirs)
	pass := func(text, top string) {
		comesBack(store, theirs, nil, nil, []passed{{message{Text: text}, top}})
	}
	pass("first "+strings.Repeat("x", fits)+" To get it back: sh '/none'", "/a")
	pass("second", "/a")
	heard := workIn(store, "s").Also
	pass("late", "/b")
	comesBack(store, Event{Session: "s", Command: "another"}, nil, heard, nil)
	if left := workIn(store, "s").Also; len(left) != 1 || left[0].Text != "late" {
		t.Errorf("left %v", left)
	}
	pass("first "+strings.Repeat("x", fits)+" To get it back: sh '/none'", "/b")
	if said := After(theirs); said != "" {
		t.Errorf("the one that passed it on heard %q", said)
	}
	if said := After(mine); !strings.Contains(said, "in 1 folder: /b.") {
		t.Errorf("said %q", said)
	}
	if said := around(t, "s", base, "touch y"); said != "" {
		t.Errorf("then said %q", said)
	}
}

// The script with all the ways back leaves out those that would put an old file over newer work.
func TestTheWaysBackOfALongMessage(t *testing.T) {
	store := t.TempDir()
	way := func(name string) string {
		put(t, store, name+"/restore", "echo "+quoted(name)+" >>"+quoted(filepath.Join(store, "ran"))+"\n")
		return "To get it back: sh " + quoted(filepath.Join(store, name, "restore"))
	}
	long := strings.Repeat("x", fits/2)
	said := []message{
		{Text: "hov-guard: gone, in /a\n$(touch /tmp/never): " + long + ". " + way("it's one")},
		{Text: "hov-guard: undone, in /b: " + long + ". " + way("edit") + " (that sets aside what came since)", Look: true},
		{Text: "hov-guard: gone, in /c. " + way("two")},
		{Text: "hov-guard: a file of yours is gone, in /c. " + way("own"), Own: true}, // as 0.1.24 wrote it
	}
	got := brief(store, said, []string{"/a", "/b", "/c"})
	found := regexp.MustCompile(`To get the rest back: (sh '.*')$`).FindStringSubmatch(got)
	if found == nil || !strings.Contains(got, "in 3 folders") || !strings.Contains(got, "way back of 2 messages in it") {
		t.Fatalf("said %q", got)
	}
	shell(t, "/", found[1])
	if ran := text(t, filepath.Join(store, "ran")); ran != "it's one\ntwo\n" {
		t.Errorf("ran %q", ran)
	}
	said = said[1:2]
	said[0].Text = long + said[0].Text
	if got := brief(store, said, []string{"/b"}); strings.Contains(got, "back: sh") || !strings.Contains(got, "in 1 folder:") {
		t.Errorf("said %q", got)
	}
}

// One script takes the folder with all the projects in it. The message is short, and one line of it
// brings all of them back.
func TestManyCheckoutsDeletedAtOnce(t *testing.T) {
	base := filepath.Dir(shop(t))
	const many = 14
	at := func(i int) string { return filepath.Join(base, "all of it", fmt.Sprintf("bob's %d", i)) }
	for i := range many {
		put(t, at(i), "a.txt", "one\n")
		shell(t, at(i), "git init -q && git config user.name dev && git config user.email dev@example.com && git add . && git commit -qm start")
		put(t, at(i), "notes.txt", fmt.Sprintf("of %d\n", i))
		around(t, "s", at(i), "touch x")
	}
	put(t, base, "tools/clean.py", `import shutil; shutil.rmtree("../all of" + " it")`)
	said := around(t, "s", filepath.Join(base, "tools"), "python3 clean.py")
	way := regexp.MustCompile(`To get all of it back: (sh '.*')$`).FindStringSubmatch(said)
	if way == nil || len(said) > 2000 || !strings.Contains(said, fmt.Sprintf("in %d folders", many)) {
		t.Fatalf("said %d characters: %.3000s", len(said), said)
	}
	shell(t, "/", way[1])
	for i := range many {
		if got := text(t, filepath.Join(at(i), "notes.txt")) + shell(t, at(i), "git log --format=%s"); got != fmt.Sprintf("of %d\nstart\n", i) {
			t.Errorf("%d has %q", i, got)
		}
	}
	if again := around(t, "s", filepath.Join(base, "tools"), "touch y"); again != "" {
		t.Errorf("then said %q", again)
	}
}
