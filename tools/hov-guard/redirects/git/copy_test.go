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

var kept = regexp.MustCompile(`To get them back: (git -C .*)`)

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
			b.sh("/", way[1])
			for path, want := range c.back {
				b.holds(b.repo+"/"+path, want)
			}
			b.sh(b.repo, "HOV_GUARD_GIT=off git reset -q --hard; HOV_GUARD_GIT=off git clean -qfdx")
		})
	}

	// Every file comes back as it was: what was staged is staged, and nothing else is.
	state := "git status --porcelain; git ls-files --stage; tail -n +1 tracked.txt other.txt new.txt gone.txt bin 2>&1; git show :tracked.txt | od -c"
	start := "for f in other gone; do echo base >$f.txt; done; printf 'a\\0b' >bin; git add .; git commit -qm more; git rm -q --cached other.txt; echo untracked >other.txt; " +
		"printf 'staged\\r\\n' >tracked.txt; git add tracked.txt; printf 'later, no newline' >tracked.txt; echo new >new.txt; git add new.txt; rm gone.txt; printf 'c\\0d' >bin; "
	var stderr string
	for _, lose := range []string{"git reset -q --hard", "git checkout -q -f", "git clean -qfdx; rm -f other.txt", "git restore --staged --worktree ."} {
		b.sh(b.repo, "HOV_GUARD_GIT=off git reset -q --hard main; "+start)
		want, _ := b.sh(b.repo, state)
		_, stderr = b.sh(b.repo, lose)
		b.sh("/", kept.FindStringSubmatch(stderr)[1])
		if got, _ := b.sh(b.repo, state); got != want {
			t.Errorf("%s, then the way back:\n%s\nwas\n%s", lose, got, want)
		}
	}
	sha := regexp.MustCompile(`source=([0-9a-f]{12})`).FindStringSubmatch(stderr)[1]
	// Nothing leads to a copy: no push sends it, and git drops it in time.
	if out, _ := b.sh(b.repo, "git for-each-ref; git stash list; git log --all --format=%s"); strings.Contains(out, "hov-guard") || strings.Contains(out, "stash") {
		t.Errorf("a copy shows up in the history: %s", out)
	}
	if out, _ := b.sh(b.repo, "cat '"+b.root+"/state/hov-guard/rm-refusals.jsonl'"); !strings.Contains(out, sha) {
		t.Errorf("the copy is not in the record: %s", out)
	}
}

// Changes that git itself does not report, or files that are in its way.
func TestGitItselfKeepsWhatGitDoesNotMention(t *testing.T) {
	const theirs = "git checkout -q -b has && %s && git add . && git commit -qm has && git checkout -q main; "
	has := func(script string) string { return strings.Replace(theirs, "%s", script, 1) }
	for _, c := range []struct{ name, start, lose, file, want string }{
		// Same size, in the second the index was written.
		{"a quick edit", "printf aaaa >quick; git add quick; git commit -qm quick; touch -d @1700000000 quick .git/index; git update-index --refresh; printf bbbb >quick; touch -d @1700000000 quick .git/index",
			"sleep 1; git reset -q --hard", "quick", "bbbb"},
		{"a file that became a folder", "rm tracked.txt; mkdir tracked.txt; echo in >tracked.txt/new", "git reset -q --hard", "tracked.txt/new", "in\n"},
		{"a folder that became a file", "mkdir d; echo a >d/a; git add d; git commit -qm d; rm -r d; echo flat >d", "git reset -q --hard", "d", "flat\n"},
		{"a new folder where the target has a file", has("echo theirs >p") + "mkdir p; echo mine >p/a", "git reset -q --hard has", "p/a", "mine\n"},
		{"a new file where the target has a folder", has("mkdir p; echo theirs >p/a") + "echo mine >p", "git reset -q --hard has", "p", "mine\n"},
		{"the branch before", has("echo theirs >u") + "git checkout -q has; git checkout -q main; echo mine >u", "git checkout -q -f -", "u", "mine\n"},
		{"a branch only a remote has", has("echo theirs >u") + "git init -q --bare ../r.git; git remote add origin ../r.git; git push -q origin has; HOV_GUARD_GIT=off git branch -q -D has; echo mine >u",
			"git checkout -q -f has", "u", "mine\n"},
		{"assume-unchanged", "git update-index --assume-unchanged tracked.txt; echo local >tracked.txt; echo x >x; git add x", "git reset -q --hard", "tracked.txt", "local\n"},
		{"outside a sparse checkout", "mkdir in out; echo a >in/a; echo b >out/b; git add .; git commit -qm two; git sparse-checkout set in; mkdir -p out; echo mine >out/b; echo more >in/a",
			"git reset -q --hard", "out/b", "mine\n"},
		{"a move over a new file", "echo mine >new", "git mv -f tracked.txt new", "new", "mine\n"},
		{"a move into a folder", "mkdir into; echo mine >into/tracked.txt", "git mv -f tracked.txt into", "into/tracked.txt", "mine\n"},
		{"a filter that leaves lines out", "git config filter.strip.clean 'sed /^out/d'; git config filter.strip.smudge 'sed s/^out/OUT/'; git config filter.strip.required true; echo '*.nb filter=strip' >.gitattributes; echo code >a.nb; git add .; git commit -qm nb; echo out: 1 >>a.nb",
			"git reset -q --hard", "a.nb", "code\nout: 1\n"},
		{"an index named from a folder below", "cp .git/index other.index; echo edited >tracked.txt; mkdir below", "cd below; GIT_INDEX_FILE=other.index git checkout -q -- ../tracked.txt", "tracked.txt", "edited\n"},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			b := alone(t)
			b.sh(b.repo, c.start)
			b.holds(b.repo+"/"+c.file, c.want)
			_, stderr := b.sh(b.repo, c.lose)
			way := kept.FindStringSubmatch(stderr)
			if way == nil {
				t.Fatalf("stderr %q", stderr)
			}
			b.sh(b.repo, "rm -rf ./"+strings.Split(c.file, "/")[0]+"; "+way[1])
			b.holds(b.repo+"/"+c.file, c.want)
		})
	}
}

// A bare repository with its folder elsewhere, as people keep their dotfiles.
func TestTheWayBackNamesARepositoryElsewhere(t *testing.T) {
	b := alone(t)
	_, stderr := b.sh(b.repo, `git init -q --bare ../dots.git && mkdir ../place && cd ../place && echo one >rc
		dots() { git --git-dir="$PWD/../dots.git" --work-tree="$PWD" "$@"; }
		dots add rc && dots commit -qm one && echo mine >rc && dots reset -q --hard`)
	b.holds(b.repo+"/../place/rc", "one\n")
	b.sh("/", kept.FindStringSubmatch(stderr)[1])
	b.holds(b.repo+"/../place/rc", "mine\n")
}

func TestARemovedWorktreeNamesWhatIsNotKept(t *testing.T) {
	b := alone(t)
	_, stderr := b.sh(b.repo, `echo 'data/' >>.git/info/exclude; echo big.db >>.git/info/exclude; git worktree add -q ../side
		mkdir ../side/data ../side/node_modules; echo row >../side/data/row; head -c 6000000 /dev/zero >../side/big.db; echo x >../side/x; git worktree remove --force ../side`)
	if !strings.Contains(stderr, "not in that commit: big.db, data/") {
		t.Errorf("stderr %q", stderr)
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
	b.sh("/", strings.Replace(way[1], "<new folder>", "'"+b.root+"/back'", 1))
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
		"git init -q ../empty; cd ../empty; echo x >x; git reset -q --hard", // no commit, and git leaves x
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
		git --git-dir=../remote.git config uploadpack.allowFilter true; git clone -q --filter=blob:none -b main "file://$PWD/../remote.git" ../partial
		git clone -q ../remote.git ../other 2>/dev/null; cd ../other; git checkout -q main; echo theirs >theirs.txt; git add .; git commit -qm theirs; git push -q origin main main:gone`)
	b.sh(b.repo, "git commit -q --allow-empty -m mine")
	tip := func(ref string) string {
		out, _ := b.sh(b.repo, "HOV_GUARD_GIT=off git ls-remote origin refs/heads/"+ref)
		return strings.Fields(out + " none")[0]
	}
	theirs := tip("main")
	// By a setting, to the second of two addresses, by an address that a setting rewrites, and
	// from a clone that fetches what it lacks when git asks for it.
	b.sh(b.repo, "git init -q --bare ../second.git; cd ../partial; git commit -q --allow-empty -m mine")
	for _, push := range []string{
		"git -c remote.origin.push=+main:main push -q origin", "git -c remote.origin.push=+refs/heads/main push -q",
		`git -c remote.origin.pushurl="$PWD/../second.git" -c remote.origin.pushurl="$PWD/../remote.git" push -q -f origin main`,
		`git -c url."$PWD/../".pushInsteadOf=there: push -q -f there:remote.git main`,
		"cd ../partial; git push -q -f origin main",
	} {
		_, stderr, code := b.run(b.repo, push)
		if code == 0 || !strings.Contains(stderr, "does not hold") || tip("main") != theirs {
			t.Fatalf("%s: exit %d, %q", push, code, stderr)
		}
	}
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
