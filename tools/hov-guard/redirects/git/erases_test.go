//go:build unix

package git

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// run is sh for a script that may fail.
func (b bench) run(dir, script string, env ...string) (stdout, stderr string, code int) {
	b.t.Helper()
	cmd := exec.Command("sh", "-c", script)
	cmd.Dir, cmd.Env = dir, append(append([]string{}, b.env...), env...)
	var out, errs bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errs
	if err := cmd.Run(); err != nil && cmd.ProcessState == nil {
		b.t.Fatalf("%s: %v", script, err)
	}
	return out.String(), errs.String(), cmd.ProcessState.ExitCode()
}

const refusal = "git: hov-guard refused this command. Nothing was changed.\n"

const (
	dropped = "echo stashed >tracked.txt; git stash push -q; git stash drop -q\n"
	undone  = "echo work >tracked.txt; git commit -qam work; git reset -q --hard HEAD~1\n"
	remote  = "git init -q --bare ../remote.git; git push -q ../remote.git main main:theirs; git remote add origin ../remote.git\n"
)

var entry = regexp.MustCompile(`(newest: |; )[0-9a-f]+ base[.;]`)

// Each case runs twice from the same start. With the check on, the call is refused and
// what probe prints is unchanged. With it off, the same call changes it: a case that
// would have been harmless anyway proves nothing.
func TestWhatNothingBringsBackIsKept(t *testing.T) {
	const (
		objects = "git fsck --unreachable --no-progress --connectivity-only"
		reflog  = "git reflog --all"
		refs    = "git --git-dir ../remote.git for-each-ref"
		files   = "find . -path ./.git -prune -o -type f -print | sort"
	)
	data := "mkdir -p var/db node_modules/x; echo row >var/db/rows; echo x >node_modules/x/x; echo var/ >>.git/info/exclude\n"
	module := `git init -q ../lib; cd ../lib; echo lib >lib.txt; git add .; git commit -qm lib; cd ../app
		git -c protocol.file.allow=always submodule --quiet add ../lib lib; git commit -qm lib` + "\n"
	for _, c := range []struct{ name, start, call, probe, says string }{
		{"gc", dropped, "git gc -q --prune=now", objects, "2 commits that nothing else holds"},
		{"gc, all", dropped, "git gc -q --prune=all", objects, "2 commits "},
		{"gc, setting for one call", dropped, "git -c gc.pruneExpire=now gc -q", objects, "2 commits "},
		{"gc, setting in the repository", dropped + "git config gc.pruneExpire now\n", "git gc -q", objects, "2 commits "},
		{"gc, reflog setting", undone, "git -c gc.reflogExpire=now -c gc.reflogExpireUnreachable=now gc -q", reflog, "only the reflog leads to"},
		{"prune", dropped, "git prune", objects, "a dropped stash"},
		{"prune, age apart", dropped, "git prune --expire now", objects, "a dropped stash"},
		{"prune, a staged file", "echo staged >tracked.txt; git add .; git checkout -q HEAD -- tracked.txt\n", "git prune", objects, "1 saved object "},
		{"reflog", undone, "git reflog expire --expire=now --all", reflog, "work"},
		{"reflog, age apart", undone, "git reflog expire --all --expire-unreachable now", reflog, "work"},
		{"reflog, age apart, by setting", undone, "git -c gc.reflogExpire=now -c gc.reflogExpireUnreachable=now reflog expire --all --expire-unreachable=30.days", reflog, "work"},
		{"reflog, older stashes", "for n in 1 2; do echo $n >tracked.txt; git stash push -q -m number$n; done\n",
			"git reflog expire --expire=now refs/stash", "git stash list | wc -l", "number1"},
		{"mirror", remote, "git push -q --mirror origin", refs, "delete 1 branches or tags there that this clone does not have (refs/heads/theirs)"},
		{"mirror, no-dry-run", remote, "git push -q --no-dry-run --mirror origin", refs, "refs/heads/theirs"},
		{"mirror, overwritten", remote + "git push -q origin :theirs; echo t >tracked.txt; git commit -qam theirs; git push -q origin main; git reset -q --hard HEAD~1; echo m >tracked.txt; git commit -qam mine\n",
			"git push -q --mirror origin", refs, "overwrite 1 that have moved on without it (refs/heads/main)"},
		{"mirror, by setting", remote + "git config remote.origin.mirror true\n", "git push -q", refs, "refs/heads/theirs"},
		{"mirror, by setting, named", remote + "git config remote.origin.mirror true\n", "git push -q --receive-pack git-receive-pack origin", refs, "refs/heads/theirs"},
		{"mirror, by setting, chosen", remote + "git config remote.origin.mirror true; git remote add other ../none.git; git config remote.pushDefault origin\n", "git push -q", refs, "refs/heads/theirs"},
		{"mirror, by setting, of the branch", remote + "git config remote.origin.mirror true; git remote rename origin up 2>/dev/null; git remote add origin ../none.git; git config branch.main.pushRemote up\n",
			"git push -q --push-option x -o y 2>/dev/null; git push -q", refs, "refs/heads/theirs"},
		{"mirror, by setting, of a branch without commits", remote + "git config remote.origin.mirror true; git remote rename origin up; git remote add origin ../none.git; git checkout -q --orphan fresh; git config branch.fresh.remote up\n",
			"git push -q", refs, "refs/heads/theirs"},
		{"push --prune", remote, "git push -q --prune origin 'refs/heads/*:refs/heads/*'", refs, "refs/heads/theirs"},
		{"clean", data, "git clean -qfdx", files, "to make again: var/."},
		{"clean, apart", data, "git clean -q -d -f -X", files, "var/"},
		{"clean, from a subfolder", data + "mkdir sub\n", "cd sub && git clean -qfdx ..", files, "var/"},
		{"clean, a glob", data, "git clean -qfdx *", files, "var/"},
		{"clean, a glob for git", data, "git clean -qfdx '*'", files, "var/"},
		{"clean, a pattern", data, "git clean -qfdx 'v*'", files, "var/"},
		{"clean, the top", data + "mkdir sub\n", "cd sub && git clean -qfdx :/", files, "var/"},
		{"clean, the top in words", data, "git clean -qfdx ':(top)'", files, "var/"},
		{"clean, this folder", data, "cd var && git clean -qfdx .", files, "var/db"},
		{"clean, one name of two", data, "git clean -qfdx node_modules .", files, "var/"},
		{"clean, --exclude apart", data, "git clean -qfdx --exclude node_modules", files, "var/"},
		{"clean, --exclude shortened", data, "git clean -qfdx --exc '*.log'", files, "var/"},
		{"clean, --exclude -n", data, "git clean -qfdx --exclude -n", files, "var/"},
		{"clean, --exclude --dry-run", data, "git clean -qfdx --exclude --dry-run", files, "var/"},
		{"clean, -n taken back", data, "git clean -qfdx -n --no-dry-run", files, "var/"},
		{"clean, answered", data, "echo c | git clean -qfdxi", files, "var/"},
		{"clean, an alias with a quoted word", data + "git config alias.tidy \"clean -qfdx -e 'a b'\"\n", "git tidy", files, "var/"},
		{"clean, a large file", "echo big.db >>.git/info/exclude; head -c 6000000 /dev/zero >big.db\n", "git clean -qfx", files, "big.db"},
		{"clean, more files than a copy takes", "echo '*.pyc' >>.git/info/exclude; mkdir a; i=0; while [ $i -lt 1000 ]; do i=$((i+1)); : >a/$i.pyc; done; echo KEY=1 >local.env; echo local.env >>.git/info/exclude\n",
			"git clean -qfdx", files, "local.env"},
		{"clean, other agents' worktrees", "echo .claude/ >>.git/info/exclude; git worktree add -q .claude/worktrees/one\n", "git clean -qffdx", files, ".claude/"},
		{"clean, a repository inside", "git init -q new/clone; echo x >new/clone/x\n", "git clean -qffd", files, "new/clone: a repository"},
		{"clean, a repository inside, from a subfolder", "git init -q new/clone; echo x >new/clone/x\n", "cd new && git clean -qdf --force", files, "new/clone: a repository"},
		{"worktree, a repository inside", "git worktree add -q --detach side; git init -q side/clone; echo x >side/clone/x\n", "git worktree remove --force side", files, "clone/: a repository"},
		{"worktree, other agents' worktrees", "echo .claude/ >>.git/info/exclude; git worktree add -q --detach side; git worktree add -q --detach side/.claude/worktrees/one\n",
			"git worktree remove side", files, ".claude/worktrees/one/: a repository"},
		{"worktree, work in a submodule", module + "git worktree add -q --detach side; cd side; git -c protocol.file.allow=always submodule --quiet update --init; echo mine >lib/lib.txt\n",
			"git worktree remove --force side", files, "lib: a repository"},
		{"reset, work in a submodule", module + "echo mine >lib/lib.txt\n", "git reset -q --hard --recurse-submodules", "cat lib/lib.txt", "lib: a repository"},
		{"checkout, work in a submodule, by setting", module + "echo mine >lib/lib.txt; git config submodule.recurse true\n", "git checkout -q -f main", "cat lib/lib.txt", "lib: a repository"},
		{"rm, a submodule", module + "echo mine >lib/new.txt\n", "git rm -q -f lib", "cat lib/new.txt", "lib: a repository"},
		{"submodule update", module + "echo mine >lib/lib.txt\n", "git submodule --quiet update --force", "cat lib/lib.txt", "lib: a repository"},
		{"submodule update, an option with a value", module + "echo mine >lib/lib.txt\n", "git submodule --quiet update --init --force --depth 1 -j 4", "cat lib/lib.txt", "lib: a repository"},
		{"submodule deinit", module + "echo mine >lib/new.txt\n", "git submodule --quiet deinit -f lib", "cat lib/new.txt", "lib: a repository"},
		{"clean, an odd name", "echo 'my \"d*' >>.git/info/exclude; mkdir 'my \"db é'; echo 1 >'my \"db é/1'\n", "git clean -qfdx", files, `my "db é/`},
		{"clean, no-dry-run", data, "git clean -qfdx --no-dry-run", files, "var/"},

		{"alias", dropped + "git config alias.tidy 'gc -q --prune=now'\n", "git tidy", objects, "WIP on main"},
		{"-C", dropped, "cd / && git -C \"$OLDPWD\" prune", objects, "WIP on main"},
		{"from a script it starts", dropped + "echo 'git prune' >../tidy.sh\n", "sh ../tidy.sh", objects, "WIP on main"},
		{"xargs", dropped, "echo prune | xargs git", objects, "WIP on main"},
		{"find", dropped, "find . -maxdepth 0 -exec sh -c 'git prune' sh {} +", objects, "WIP on main"},
		{"env", dropped, "env X=1 git prune", objects, "WIP on main"},
		{"worktree of the same history", dropped + "git worktree add -q ../side\n", "cd ../side && git prune", objects, "WIP on main"},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
			b.sh(b.repo, c.start)
			before, _, _ := b.run(b.repo, c.probe)
			_, stderr, code := b.run(b.repo, c.call)
			if code == 0 || !strings.Contains(stderr, refusal) || !strings.Contains(stderr, c.says) {
				t.Errorf("exit %d, stderr %q, want a refusal that says %q", code, stderr, c.says)
			}
			if entry.MatchString(stderr) {
				t.Errorf("names a commit that main holds: %q", stderr)
			}
			if after, _, _ := b.run(b.repo, c.probe); after != before {
				t.Errorf("refused, and still changed:\n%s\nto:\n%s", before, after)
			}
			if record, _ := os.ReadFile(b.root + "/home/.local/state/hov-guard/rm-refusals.jsonl"); !strings.Contains(string(record), `"via":"git"`) {
				t.Errorf("record %q", record)
			}
			if _, stderr, _ := b.run(b.repo, c.call, "HOV_GUARD_GIT=off"); strings.Contains(stderr, refusal) {
				t.Errorf("switched off, and still refused: %q", stderr)
			}
			if after, _, _ := b.run(b.repo, c.probe); after == before {
				t.Errorf("the call loses nothing: %s", before)
			}
		})
	}
}

// The same commands where nothing is lost for good, or where the loss is named.
func TestWhatLosesNothingRuns(t *testing.T) {
	for _, c := range []struct{ name, start, call string }{
		{"gc", dropped, "git gc -q"},
		{"gc, two weeks", dropped, "git gc -q --prune=2.weeks.ago"},
		{"gc in a tidy repository", "", "git gc -q --prune=now"},
		{"prune in a tidy repository", "", "git prune && git reflog expire --expire=now --all && git gc -q --prune=now"},
		{"prune, listed only", dropped, "git prune -n && git prune --dry-run"},
		{"prune, two weeks", dropped, "git prune --expire=2.weeks.ago"},
		{"reflog", undone, "git reflog && git reflog show main && git reflog expire --all && git reflog expire --dry-run --expire=now --all"},
		{"reflog, kept in spite of the settings", undone, "git -c gc.reflogExpire=now -c gc.reflogExpireUnreachable=now reflog expire --all --expire=never --expire-unreachable=never"},
		{"listed after all", dropped + "mkdir var; echo 1 >var/1; echo var >>.git/info/exclude\n", "git prune --no-dry-run -n && git clean -fdx --no-dry-run -n"},
		{"other prunes", dropped, "git worktree prune && git stash list"},
		{"push", remote, "git push -q origin main && git push -q --prune origin main && git push -q --mirror -n origin"},
		{"mirror to an empty repository", "git init -q --bare ../empty.git\n", "git push -q --mirror ../empty.git && git push -q --mirror ../empty.git"},
		{"mirror setting of another remote", remote + "git config remote.backup.mirror true; git config remote.backup.url ../none.git\n", "git push -q origin main:new"},
		{"forced, beside a mirror", remote + "git config remote.backup.mirror true; git config remote.backup.url ../none.git; git commit -q --allow-empty -m more; git push -q -u origin main 2>/dev/null; git reset -q --hard HEAD~1\n", "git push -q -f"},
		{"mirror setting taken back", remote + "git config remote.origin.mirror true; git commit -q --allow-empty -m more; git push -q ../remote.git main; git reset -q --hard HEAD~1\n", "git -c remote.origin.mirror=false push -q -f origin main"},
		{"clean, rebuilt folders", "mkdir -p node_modules/x app/dist; echo x >node_modules/x/x; echo x >app/dist/x; echo dist >>.git/info/exclude\n", "git clean -qfdx && ! ls node_modules app 2>/dev/null"},
		{"clean, a file the copy holds", "echo KEY=1 >.env\n", "git clean -qfdx && ! ls .env 2>/dev/null"},
		{"clean, named", "mkdir .cache var; echo 1 >var/1; echo 1 >.cache/1; printf '.cache\nvar\n' >>.git/info/exclude\n", "git clean -qxdf .cache var node_modules && ! ls var 2>/dev/null"},
		{"clean, named from a subfolder", "mkdir -p sub/var; echo 1 >sub/var/1; echo var >>.git/info/exclude\n", "cd sub && git clean -qxdf var/ \"$PWD/var\" && ! ls var 2>/dev/null"},
		{"clean, a repository inside, by name", "git init -q new/clone; echo x >new/clone/x\n", "git clean -qffd new/clone && ! ls new/clone 2>/dev/null"},
		{"clean, a repository inside that git leaves", "git init -q new/clone; echo x >new/clone/x; echo x >loose\n", "git clean -qfd && ls new/clone/x >/dev/null"},
		{"clean, a repository elsewhere", "git init -q other/clone; mkdir sub; echo x >sub/x\n", "git clean -qffdx sub && ls other/clone >/dev/null"},
		{"reset, work in a submodule that git leaves", "git init -q ../lib; (cd ../lib; echo lib >lib.txt; git add .; git commit -qm lib); git -c protocol.file.allow=always submodule --quiet add ../lib lib; git commit -qm lib; echo mine >lib/lib.txt\n",
			"git reset -q --hard && grep -q mine lib/lib.txt"},
		{"beside work in a submodule, by setting", "git init -q ../lib; (cd ../lib; echo lib >lib.txt; git add .; git commit -qm lib); git -c protocol.file.allow=always submodule --quiet add ../lib lib; git commit -qm lib; echo mine >lib/lib.txt; echo x >tracked.txt; git config submodule.recurse true\n",
			"git reset -q; git checkout -q -- tracked.txt && git restore tracked.txt && git checkout -q -b other && git switch -q main && git rm -q -f tracked.txt && grep -q mine lib/lib.txt"},
		{"clean, left alone", "mkdir var; echo 1 >var/1; echo var >>.git/info/exclude\n", "git clean -qfdx -e var && git clean -qfd && git clean -nfdx && ls var >/dev/null"},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
			b.sh(b.repo, c.start)
			if _, stderr, code := b.run(b.repo, c.call); code != 0 || strings.Contains(stderr, "refused") {
				t.Errorf("exit %d, stderr %q", code, stderr)
			}
		})
	}
}

// A call git turns down, or only answers, ends in git's own words and exit code.
func TestGitSpeaksForItself(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	b.sh(b.repo, dropped+remote+"git config remote.up.mirror true; git config remote.up.url ../remote.git")
	for _, call := range []string{
		"git prune -h", "git gc -h", "git push -h",
		"git push --mirror ../nowhere.git", "git push up main", "git push --mirror origin main",
		"cd / && git prune", "cd / && git gc --prune=now", "cd / && git clean -fdx", "cd / && git push --mirror", "cd / && git reflog expire --expire=now --all",
	} {
		stdout, stderr, code := b.run(b.repo, call, "HOV_GUARD_GIT=off")
		if out, errs, c := b.run(b.repo, call); out != stdout || errs != stderr || c != code || code == 0 && !strings.HasSuffix(call, "-h") {
			t.Errorf("%s:\n%d %q %q, git itself:\n%d %q %q", call, c, out, errs, code, stdout, stderr)
		}
	}
	if record, err := os.ReadFile(b.root + "/home/.local/state/hov-guard/rm-refusals.jsonl"); err == nil {
		t.Errorf("recorded: %s", record)
	}
}

// An ignored file goes only once a copy of it was made.
func TestACleanWithoutACopyIsRefused(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	b.sh(b.repo, "echo KEY=1 >.env")
	if _, stderr, code := b.run(b.repo, "git clean -qfdx", "WORK_COPIES_DIR="+b.root+"/none"); code == 0 || !strings.Contains(stderr, "no work copy of them could be made") {
		t.Errorf("exit %d, stderr %q", code, stderr)
	}
	b.holds(b.repo+"/.env", "KEY=1\n")
}

// The copy takes a while, and another agent can write in that time.
func TestAFolderThatAppearsDuringTheCopyIsKept(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	saver := filepath.Join(b.root, "saver.py")
	script := "import os, runpy, sys\nos.makedirs('var')\nopen('var/rows', 'w').write('row')\n" +
		"sys.argv[0] = os.environ['REAL']\nrunpy.run_path(sys.argv[0], run_name='__main__')\n"
	if err := os.WriteFile(saver, []byte(script), 0o644); err != nil {
		t.Fatal(err)
	}
	stdout, stderr, code := b.run(b.repo, "echo var >>.git/info/exclude; echo KEY=1 >.env; REAL=$HOV_GUARD_SAVER HOV_GUARD_SAVER=../../saver.py git clean -fdx")
	if code == 0 || stdout != "" || !strings.Contains(stderr, refusal) || !strings.Contains(stderr, "var/") {
		t.Errorf("exit %d, stdout %q, stderr %q", code, stdout, stderr)
	}
	b.holds(b.repo+"/var/rows", "row")
	b.holds(b.repo+"/.env", "KEY=1\n")
}

// A call that cannot be judged is refused, such as when git hangs.
func TestACheckThatFailsRefuses(t *testing.T) {
	b := setUp(t, "")
	slow := filepath.Join(b.root, "slow")
	if err := os.MkdirAll(slow, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(slow+"/git", []byte("#!/bin/sh\nsleep 30\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", slow+":/usr/bin:/bin")
	defer func() { checking = saved }()
	checking = saved / 600
	if lost, _ := read([]string{"prune"}).erases(); lost == nil || lost.reason != "fault" || !strings.Contains(lost.what, "no answer") {
		t.Errorf("a git that hangs: %+v", lost)
	}
}

var saved = checking

// An option with no value takes the word after it, so --dry-run is there twice.
func TestTheQuestionNeverRunsTheCall(t *testing.T) {
	b := setUp(t, "")
	b.sh(b.repo, "echo KEY=1 >.env; mkdir new; echo 1 >new/1")
	for _, call := range [][]string{
		{"-fdx", "-e"}, {"-fdx", "--exclude"}, {"-fdx", "--no-dry-run"}, {"--no-dry-run", "-fdx", "--", "."},
		{"-fdx", "-e", "--", "."}, {"-fdx", "--no-dry-run", "--end-of-options", "new"},
	} {
		run := exec.Command("git", append([]string{"clean"}, dry(call)...)...)
		run.Dir = b.repo
		run.CombinedOutput()
		b.holds(b.repo+"/.env", "KEY=1\n")
		b.holds(b.repo+"/new/1", "1\n")
	}
}

func TestATemporaryRepositoryIsNotChecked(t *testing.T) {
	b := setUp(t, "")
	b.sh(b.repo, dropped+remote+"mkdir var; echo 1 >var/1; echo var >>.git/info/exclude; git clean -qfdx && git push -q --mirror \"file://$PWD/../remote.git\" && git push -q --mirror origin && git prune")
}
