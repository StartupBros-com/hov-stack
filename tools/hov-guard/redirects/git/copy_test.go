//go:build unix

package git

import (
	"os"
	"regexp"
	"strings"
	"testing"
)

const elsewhereFlag = "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes"

// alone is a bench on a machine without the harness: no work copies, git and nothing else.
func alone(t *testing.T) bench {
	b := setUp(t, elsewhereFlag)
	b.env = append(b.env, "HOV_GUARD_SAVER=/nowhere/work-copies.py", "XDG_STATE_HOME="+b.root+"/state")
	return b
}

var kept = regexp.MustCompile(`To get them back: git -C '([^']+)' (checkout|worktree add --detach <new folder>) ([0-9a-f]{12})`)

func TestGitItselfKeepsWhatIsDiscarded(t *testing.T) {
	b := alone(t)
	const edit = "echo edited >tracked.txt; mkdir -p new; echo new >new/a.txt; echo KEY=1 >.env; "
	for _, c := range []struct {
		name, script string
		back         map[string]string
	}{
		{"reset", edit + "git reset -q --hard", map[string]string{"tracked.txt": "edited\n"}},
		{"checkout", edit + "git checkout -q -- tracked.txt", map[string]string{"tracked.txt": "edited\n"}},
		{"from a folder below", edit + "cd new && git restore ../tracked.txt", map[string]string{"tracked.txt": "edited\n"}},
		{"clean", edit + "git clean -qfdx", map[string]string{"new/a.txt": "new\n", ".env": "KEY=1\n"}},
		{"a deleted file", edit + "rm new/a.txt tracked.txt; git add -A; echo again >tracked.txt; git reset -q --hard", map[string]string{"tracked.txt": "again\n"}},
		{"an untracked file the other branch has", "git checkout -q -b has && echo theirs >notes.txt && git add . && git commit -qm has && git checkout -q main; echo mine >notes.txt; git checkout -q -f has; git checkout -q main; :",
			map[string]string{"notes.txt": "mine\n"}},
		{"an ignored file the other branch has", "git checkout -q -b env && echo KEY=theirs >.env && git add -f .env && git commit -qm env && git checkout -q main; echo KEY=mine >.env; git reset -q --hard env; HOV_GUARD_GIT=off git reset -q --hard main",
			map[string]string{".env": "KEY=mine\n"}},
		{"worktree named", edit + "cd / && git --git-dir='" + b.repo + "/.git' --work-tree='" + b.repo + "' checkout -q tracked.txt", map[string]string{"tracked.txt": "edited\n"}},
		{"conflict", `git checkout -q -b side && echo side >tracked.txt && git commit -qam side && git checkout -q main &&
			echo main >tracked.txt && git commit -qam main && ! git merge side >/dev/null 2>&1; echo solved >tracked.txt; git merge --abort`, map[string]string{"tracked.txt": "solved\n"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			b := b
			b.t = t
			_, stderr := b.sh(b.repo, c.script)
			way := kept.FindStringSubmatch(stderr)
			if way == nil || strings.Count(stderr, "\n") != 1 {
				t.Fatalf("stderr %q", stderr)
			}
			b.sh("/", "git -C '"+way[1]+"' checkout -q "+way[3]+" -- . 2>/dev/null")
			for path, want := range c.back {
				b.holds(b.repo+"/"+path, want)
			}
			b.sh(b.repo, "HOV_GUARD_GIT=off git reset -q --hard; HOV_GUARD_GIT=off git clean -qfdx")
		})
	}

	// What was staged and then changed again is under the copy.
	_, stderr := b.sh(b.repo, "echo staged >tracked.txt; git add .; echo later >tracked.txt; git reset -q --hard")
	if out, _ := b.sh(b.repo, "git show "+kept.FindStringSubmatch(stderr)[3]+"^2:tracked.txt"); out != "staged\n" {
		t.Errorf("staged: %q", out)
	}
	// Nothing leads to a copy: no push sends it, and git drops it in time.
	if out, _ := b.sh(b.repo, "git for-each-ref; git stash list; git log --all --format=%s"); strings.Contains(out, "hov-guard") || strings.Contains(out, "stash") {
		t.Errorf("a copy shows up in the history: %s", out)
	}
	if out, _ := b.sh(b.repo, "cat '"+b.root+"/state/hov-guard/rm-refusals.jsonl'"); !strings.Contains(out, kept.FindStringSubmatch(stderr)[3]) {
		t.Errorf("the copy is not in the record: %s", out)
	}
}

func TestGitItselfKeepsARemovedWorktree(t *testing.T) {
	b := alone(t)
	_, stderr := b.sh(b.repo, `git worktree add -q ../side && cd ../side && echo KEY=2 >.env && echo note >notes.txt && echo edited >tracked.txt &&
		cd ../app && git worktree remove --force ../side`)
	way := kept.FindStringSubmatch(stderr)
	if way == nil {
		t.Fatalf("stderr %q", stderr)
	}
	b.sh("/", "git -C '"+way[1]+"' worktree add -q --detach '"+b.root+"/back' "+way[3])
	for path, want := range map[string]string{".env": "KEY=2\n", "notes.txt": "note\n", "tracked.txt": "edited\n"} {
		b.holds(b.root+"/back/"+path, want)
	}
}

func TestNothingAtStakeIsNotCopied(t *testing.T) {
	b := alone(t)
	for _, script := range []string{
		"git reset -q --hard; git checkout -q -- tracked.txt; git restore .; git clean -qfd; git clean -qfdx",
		"echo new >new.txt; git reset -q --hard; rm new.txt",             // git leaves a file it does not track
		"echo x >tracked.txt; git clean -qfd; git checkout -q -- . 2>&-", // and here one it does
		"mkdir node_modules; echo x >node_modules/x; git clean -qfdx",
		"git worktree add -q ../clean 2>/dev/null; git worktree remove ../clean",
	} {
		if _, stderr := b.sh(b.repo, script); stderr != "" {
			t.Errorf("%s: %q", script, stderr)
		}
	}
}

func TestWhatCannotBeCopiedStays(t *testing.T) {
	b := alone(t)
	_, stderr, code := b.run(b.repo, "truncate -s 60M video.mov; git clean -qfd")
	if code == 0 || !strings.Contains(stderr, "video.mov") || !strings.Contains(stderr, "HOV_GUARD_GIT=off") || strings.Contains(stderr, "no override") {
		t.Errorf("exit %d, stderr %q", code, stderr)
	}
	if _, err := os.Stat(b.repo + "/video.mov"); err != nil {
		t.Error(err)
	}
	b.sh(b.repo, "HOV_GUARD_GIT=off git clean -qfd")
	b.sh(b.repo, "git init -q ../new && cd ../new && echo x >a && git add a && echo y >a && git checkout -q -- a") // no commit yet
}

func TestClearedStashesAreNamed(t *testing.T) {
	b := alone(t)
	_, stderr := b.sh(b.repo, "echo one >tracked.txt; git stash -q; echo two >tracked.txt; git stash -q; git stash clear")
	found := regexp.MustCompile(`(?m)^([0-9a-f]{40}) WIP on main`).FindAllStringSubmatch(stderr, -1)
	if len(found) != 2 {
		t.Fatalf("stderr %q", stderr)
	}
	b.sh(b.repo, "git stash apply -q "+found[1][1])
	b.holds(b.repo+"/tracked.txt", "one\n")
}

// A push that overwrites or deletes goes ahead only if this clone can put back what was there.
func TestForcedPushes(t *testing.T) {
	b := alone(t)
	b.sh(b.repo, `git init -q --bare ../remote.git; git remote add origin ../remote.git; git push -q origin main main:gone main:old
		git clone -q ../remote.git ../other 2>/dev/null; cd ../other; git checkout -q main; echo theirs >theirs.txt; git add .; git commit -qm theirs; git push -q origin main main:gone`)
	b.sh(b.repo, "git commit -q --allow-empty -m mine")
	tip := func(ref string) string {
		out, _ := b.sh(b.repo, "HOV_GUARD_GIT=off git ls-remote origin refs/heads/"+ref)
		return strings.Fields(out + " none")[0]
	}
	theirs := tip("main")
	for _, push := range []string{"--force origin main", "-f origin main", "origin +main", "--force origin HEAD:main"} {
		_, stderr, code := b.run(b.repo, "git push -q "+push)
		if code == 0 || !strings.Contains(stderr, "does not hold") || !strings.Contains(stderr, "git fetch origin") {
			t.Errorf("git push %s: exit %d, %q", push, code, stderr)
		}
	}
	if tip("main") != theirs {
		t.Fatal("their commits are gone")
	}
	// A branch that goes is fetched first.
	for _, push := range []string{"origin --delete gone", "origin :gone", "-d origin gone"} {
		_, stderr := b.sh(b.repo, "git push -q "+push)
		way := regexp.MustCompile(`gone was at .*; to put it back: (git push .*)`).FindStringSubmatch(stderr)
		if way == nil || tip("gone") != "none" {
			t.Fatalf("git push %s: %q", push, stderr)
		}
		b.sh(b.repo, way[1])
		if tip("gone") != theirs {
			t.Fatalf("git push %s: the way back does not lead there", push)
		}
		b.sh(b.repo, "HOV_GUARD_GIT=off git update-ref -d refs/remotes/origin/gone; HOV_GUARD_GIT=off git prune --expire=now")
	}
	if _, stderr := b.sh(b.repo, "git push -q origin --delete old"); !strings.Contains(stderr, "to put it back: git push --force origin ") || tip("old") != "none" {
		t.Errorf("a branch this clone holds: %q", stderr)
	}
	_, stderr := b.sh(b.repo, "git fetch -q origin main; git push -q --force origin main")
	way := regexp.MustCompile(`main was at .*; to put it back: (git push .*)`).FindStringSubmatch(stderr)
	if way == nil || tip("main") == theirs {
		t.Fatalf("after a fetch: %q", stderr)
	}
	b.sh(b.repo, way[1])
	if tip("main") != theirs {
		t.Error("the way back does not lead there")
	}
	// What loses nothing says nothing.
	if _, stderr := b.sh(b.repo, "git push -q origin main:new; git push -q --force origin main:new; git push -q --dry-run -f origin main"); stderr != "" {
		t.Errorf("stderr %q", stderr)
	}
}
