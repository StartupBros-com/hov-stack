//go:build unix

package git

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	host "github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

func TestDiscards(t *testing.T) {
	t.Chdir(t.TempDir())
	for _, name := range []string{"file.txt", "sub/deep.txt"} {
		if err := os.MkdirAll(filepath.Dir(name), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(name, nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for line, want := range map[string]string{
		"reset --hard":                                "yes",
		"reset -q --hard origin/main":                 "yes",
		"reset --har HEAD~1":                          "yes",
		"-C sub reset --hard":                         "yes",
		"-c user.name=reset --no-pager reset --merge": "yes",
		"--git-dir x/.git --work-tree x reset --hard": "yes",
		"reset":                            "no",
		"reset HEAD -- file.txt":           "no",
		"reset --soft HEAD~1":              "no",
		"commit -m reset":                  "no",
		"-C reset status":                  "no",
		"checkout main":                    "no",
		"checkout -":                       "no",
		"checkout":                         "no",
		"checkout main --":                 "no",
		"checkout -b file.txt":             "no",
		"checkout -B new origin/main":      "no",
		"checkout -bfix":                   "no",
		"checkout --orphan new":            "no",
		"checkout --detach":                "no",
		"checkout file.txt":                "yes",
		"checkout .":                       "yes",
		"checkout *.txt":                   "yes",
		"checkout :/":                      "yes",
		"checkout deep.txt":                "no",
		"-C sub checkout deep.txt":         "yes",
		"checkout -- gone.txt":             "yes",
		"checkout HEAD file.txt":           "yes",
		"checkout -m main":                 "yes",
		"checkout --f main":                "yes",
		"--work-tree=x checkout main":      "yes",
		"reset --h":                        "yes",
		"checkout -f main":                 "yes",
		"checkout -qf main":                "yes",
		"checkout --force -b new":          "yes",
		"checkout --pathspec-from-file=-":  "yes",
		"switch main":                      "no",
		"switch -c feat":                   "no",
		"switch -cf":                       "no",
		"switch -f main":                   "yes",
		"switch -m main":                   "yes",
		"switch --discard-changes main":    "yes",
		"restore file.txt":                 "yes",
		"restore -s HEAD~1 file.txt":       "yes",
		"restore --staged file.txt":        "no",
		"restore -S file.txt":              "no",
		"restore -SW file.txt":             "yes",
		"restore --staged --worktree .":    "yes",
		"clean -fd":                        "yes",
		"clean -fdx":                       "yes ignored",
		"clean -f -X":                      "yes ignored",
		"clean -fe x":                      "yes",
		"clean -nfdx":                      "no",
		"clean --dry-run -fd":              "no",
		"rm file.txt":                      "no",
		"rm -f file.txt":                   "yes",
		"rm -f --cached file.txt":          "no",
		"mv file.txt other":                "no",
		"mv -f file.txt other":             "yes",
		"apply x.patch":                    "no",
		"apply -R":                         "yes",
		"apply -p1 --reverse x.patch":      "yes",
		"apply --check -R x.patch":         "no",
		"merge main":                       "no",
		"merge --abort":                    "yes",
		"rebase --skip":                    "yes",
		"rebase --continue":                "no",
		"am --abort":                       "yes",
		"read-tree HEAD":                   "no",
		"read-tree -u --reset HEAD":        "yes",
		"checkout-index -a -f":             "yes",
		"worktree remove ../other":         "yes ignored ../other",
		"worktree remove --force ../other": "yes ignored ../other",
		"worktree list":                    "no",
		"stash":                            "no",
		"":                                 "no",
		"--version":                        "no",
	} {
		got := "no"
		if loses, ignored, tree := read(strings.Fields(line)).discards(); loses {
			got = "yes"
			if ignored {
				got += " ignored"
			}
			got = strings.TrimSpace(got + " " + tree)
		}
		if got != want {
			t.Errorf("git %s: %s, want %s", line, got, want)
		}
	}
}

// A copy that hangs is given up, and says so.
func TestACopyThatHangsIsGivenUp(t *testing.T) {
	saver := filepath.Join(t.TempDir(), "saver.py")
	if err := os.WriteFile(saver, []byte("import time\ntime.sleep(60)\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	defer func(d time.Duration, f *os.File) { patience, host.Stderr = d, f }(patience, host.Stderr)
	patience = 300 * time.Millisecond
	said, err := os.Create(filepath.Join(t.TempDir(), "stderr"))
	if err != nil {
		t.Fatal(err)
	}
	host.Stderr = said
	start := time.Now()
	copyFirst(saver, "/home/user/app", false)
	if took := time.Since(start); took > 5*time.Second {
		t.Fatalf("waited %v", took)
	}
	text, _ := os.ReadFile(said.Name())
	if !strings.Contains(string(text), "/home/user/app were not copied") {
		t.Fatalf("said %q", text)
	}
}

// bench is a checkout with a store of work copies, and the built program ahead of the
// real git on PATH.
type bench struct {
	t          *testing.T
	root, repo string
	env        []string
}

var (
	building sync.Mutex
	built    = map[string]string{}
	builtIn  string
)

func TestMain(m *testing.M) {
	builtIn, _ = os.MkdirTemp("", "hov-git-test-")
	code := m.Run()
	os.RemoveAll(builtIn)
	os.Exit(code)
}

// program builds this one with those linker flags, once.
func program(t *testing.T, flags string) string {
	t.Helper()
	building.Lock()
	defer building.Unlock()
	if built[flags] == "" {
		path := filepath.Join(builtIn, strconv.Itoa(len(built)))
		compile := exec.Command("go", "build", "-ldflags", flags, "-o", path, "../cmd/hov-git")
		compile.Env = append(os.Environ(), "CGO_ENABLED=0")
		if out, err := compile.CombinedOutput(); err != nil {
			t.Fatalf("go build: %v\n%s", err, out)
		}
		built[flags] = path
	}
	return built[flags]
}

func setUp(t *testing.T, flags string) bench {
	t.Helper()
	for _, tool := range []string{"git", "python3"} {
		if _, err := exec.LookPath(tool); err != nil {
			t.Skipf("no %s", tool)
		}
	}
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	saver, err := filepath.Abs("../../../../scripts/work-copies.py")
	if err != nil {
		t.Fatal(err)
	}
	b := bench{t: t, root: root, repo: root + "/roots/app"}
	for _, dir := range []string{root + "/bin", root + "/home", b.repo} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Link(program(t, flags), root+"/bin/git"); err != nil {
		t.Fatal(err)
	}
	for _, entry := range os.Environ() {
		name, _, _ := strings.Cut(entry, "=")
		if name != "PATH" && name != "HOME" && !strings.HasPrefix(name, "GIT_") && !strings.HasPrefix(name, "HOV_") && !strings.HasPrefix(name, "WORK_COPIES_") {
			b.env = append(b.env, entry)
		}
	}
	b.env = append(b.env, "PATH="+root+"/bin:"+os.Getenv("PATH"), "HOME="+root+"/home", "XDG_STATE_HOME="+root+"/home/.local/state", "ROOT="+root+"/roots",
		"WORK_COPIES_DIR="+root+"/store", "HOV_GUARD_SAVER="+saver, "GIT_CONFIG_NOSYSTEM=1",
		"GIT_AUTHOR_NAME=t", "GIT_AUTHOR_EMAIL=t@example.invalid", "GIT_COMMITTER_NAME=t", "GIT_COMMITTER_EMAIL=t@example.invalid")
	b.sh(b.repo, `git init -q -b main && echo old >tracked.txt && printf '.env\nnode_modules\n' >.gitignore &&
		git add . && git commit -qm base && git config alias.co checkout && git config alias.back 'co -q --' && git config alias.undo "'reset' -q \"--hard\"" &&
		python3 -I "$HOV_GUARD_SAVER" save >/dev/null`)
	return b
}

func (b bench) sh(dir, script string) (stdout, stderr string) {
	b.t.Helper()
	cmd := exec.Command("sh", "-c", script)
	cmd.Dir, cmd.Env = dir, b.env
	var out, errs bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errs
	if err := cmd.Run(); err != nil {
		b.t.Fatalf("%s: %v\n%s%s", script, err, &out, &errs)
	}
	return out.String(), errs.String()
}

var wayBack = regexp.MustCompile(`To get them back: (\S+) restore (\S+) `)

// restored follows the way back a discard printed and returns the folder it filled.
func (b bench) restored(stderr string) string {
	b.t.Helper()
	found := wayBack.FindStringSubmatch(stderr)
	if found == nil {
		b.t.Fatalf("no way back in %q", stderr)
	}
	out := filepath.Join(b.t.TempDir(), "out")
	b.sh(b.root, "python3 -I "+found[1]+" restore "+found[2]+" "+out)
	return out + "/files"
}

func (b bench) holds(path, want string) {
	b.t.Helper()
	if got, err := os.ReadFile(path); string(got) != want {
		b.t.Errorf("%s holds %q (%v), want %q", path, got, err, want)
	}
}

// Each script writes files and loses them straight away, the way a script file does
// that no check of the typed command can read.
func TestWhatAScriptDiscardsComesBack(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	const edit = "echo edited >tracked.txt; mkdir -p new; echo new >new/a.txt; echo KEY=1 >.env\n"
	want := map[string]string{"tracked.txt": "edited\n", "new/a.txt": "new\n", ".env": "KEY=1\n"}
	for _, c := range []struct {
		name, script string
		back         []string
	}{
		{"reset", edit + "git reset -q --hard && git clean -qfd", []string{"tracked.txt"}},
		{"checkout", edit + "git checkout -q -- tracked.txt", []string{"tracked.txt", "new/a.txt"}},
		{"one word", edit + "git checkout -q .", []string{"tracked.txt"}},
		{"restore", edit + "git restore tracked.txt", []string{"tracked.txt"}},
		{"clean", edit + "git clean -qfdx", []string{"new/a.txt", ".env"}},
		{"alias", edit + "git back tracked.txt", []string{"tracked.txt"}},
		{"alias with quotes", edit + "git undo", []string{"tracked.txt"}},
		{"reverse patch", edit + "git diff | git apply -R", []string{"tracked.txt"}},
		{"worktree named", edit + "cd / && git --git-dir='" + b.repo + "/.git' --work-tree='" + b.repo + "' checkout -q tracked.txt", []string{"tracked.txt"}},
		{"worktree in the environment", edit + "cd / && GIT_DIR='" + b.repo + "/.git' GIT_WORK_TREE='" + b.repo + "' git checkout -q tracked.txt", []string{"tracked.txt"}},
		{"-C", edit + "cd / && git -C '" + b.repo + "' reset -q --hard", []string{"tracked.txt"}},
		{"conflict", `git checkout -q -b side && echo side >tracked.txt && git commit -qam side &&
			git checkout -q main && echo main >tracked.txt && git commit -qam main && ! git merge side >/dev/null 2>&1
			` + edit + "git merge --abort", []string{"tracked.txt"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			b := b
			b.t = t
			file := filepath.Join(t.TempDir(), "lose.sh")
			if err := os.WriteFile(file, []byte(c.script+"\n"), 0o644); err != nil {
				t.Fatal(err)
			}
			_, stderr := b.sh(b.repo, "sh "+file)
			files := b.restored(stderr)
			for _, path := range c.back {
				b.holds(filepath.Join(files, path), want[path])
			}
		})
	}
}

func TestARemovedWorktreeComesBackWithItsIgnoredFile(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	_, stderr := b.sh(b.repo, `git worktree add -q ../side && cd ../side && echo KEY=2 >.env && mkdir node_modules && echo x >node_modules/x &&
		cd ../app && git worktree remove ../side`)
	if _, err := os.Stat(b.root + "/roots/side"); err == nil {
		t.Fatal("the worktree is still there")
	}
	files := b.restored(stderr)
	b.holds(files+"/.env", "KEY=2\n")
	if _, err := os.Stat(files + "/node_modules"); err == nil {
		t.Error("an ignored folder was copied")
	}

	// git takes the end of a worktree's path for its name, from any folder.
	_, stderr = b.sh(b.repo, `git worktree add -q ../more/side && echo KEY=3 >../more/side/.env && git worktree remove side`)
	b.holds(b.restored(stderr)+"/.env", "KEY=3\n")
}

// Output, exit codes and odd arguments are git's own, and nothing extra is said where
// no change is at stake.
func TestEverydayGitIsUnchanged(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	for _, c := range [][2]string{
		{"git reset -q --hard; git checkout -q -- tracked.txt; git checkout -q main; git clean -fd", ""},
		{"git rev-parse --is-inside-work-tree; git rev-parse --verify -q nothing || echo $?", "true\n1\n"},
		{"git -c x.y='a  b' config --get x.y; echo hi | git hash-object --stdin", "a  b\n45b983be36b73c0788dc9cbcb76cbb80fc7bb057\n"},
		{"git no-such-command 2>/dev/null || echo $?", "1\n"},
		{"echo x >tracked.txt; git status --porcelain; git diff --name-only", " M tracked.txt\ntracked.txt\n"},
	} {
		if stdout, stderr := b.sh(b.repo, c[0]); stdout != c[1] || stderr != "" {
			t.Errorf("%s: stdout %q stderr %q, want %q", c[0], stdout, stderr, c[1])
		}
	}
}

func TestGitRunsWhateverHappensToTheCopy(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	for _, setting := range []string{
		"HOV_GUARD_GIT=off",
		"WORK_COPIES_DIR=" + b.root + "/none",
	} {
		_, stderr := b.sh(b.repo, "echo x >tracked.txt; "+setting+" git reset -q --hard")
		b.holds(b.repo+"/tracked.txt", "old\n")
		if stderr != "" {
			t.Errorf("%s: stderr %q", setting, stderr)
		}
	}
	broken := b.root + "/broken.py"
	if err := os.WriteFile(broken, []byte("raise SystemExit('no room')\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	stdout, stderr := b.sh(b.repo, "echo x >tracked.txt; HOV_GUARD_SAVER="+broken+" git reset --hard")
	b.holds(b.repo+"/tracked.txt", "old\n")
	if !strings.HasPrefix(stdout, "HEAD is now at ") || !strings.Contains(stderr, "no room") || !strings.Contains(stderr, "were not copied") {
		t.Errorf("a copy that failed: stdout %q stderr %q", stdout, stderr)
	}
}

// Whoever read standard error may be gone, as with `| head -1`.
func TestGitRunsWhenNobodyReadsTheWayBack(t *testing.T) {
	b := setUp(t, "-X github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git.everywhere=yes")
	b.sh(b.repo, "echo x >tracked.txt; { echo start; sleep 0.3; git checkout -q -- tracked.txt; } 2>&1 | head -1")
	for range 100 { // the shell need not wait for the first half
		if got, _ := os.ReadFile(b.repo + "/tracked.txt"); string(got) == "old\n" {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Error("git did not run")
}

func TestATemporaryCheckoutIsNotCopied(t *testing.T) {
	b := setUp(t, "")
	if _, stderr := b.sh(b.repo, "echo x >tracked.txt; git reset -q --hard"); stderr != "" {
		t.Fatalf("stderr %q", stderr)
	}
	b.holds(b.repo+"/tracked.txt", "old\n")
}
