package keep

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"strings"
	"testing"
)

func TestOnlyHere(t *testing.T) {
	t.Setenv("GIT_CONFIG_GLOBAL", "/dev/null")
	t.Setenv("GIT_CONFIG_SYSTEM", "/dev/null")
	for _, c := range []struct {
		name, script, reason string
		all                  bool
		says                 []string
		silent               string
	}{
		{"all pushed", "", Checkout, false, nil, "Git"},
		{"two commits not pushed", "echo 1 >a; git add a; git commit -qm 'add invoices'; echo 2 >a; git commit -qam 'add refunds'", Checkout, false,
			[]string{"2 commits (the newest from 20", "Deleting it loses them"}, "invoices"},
		{"one on a branch left behind", "git switch -qc old; git commit -q --allow-empty -m 'half done'; git switch -q main", Checkout, false, []string{"1 commit ("}, "stash"},
		{"one on no branch", "git switch -q --detach; git commit -q --allow-empty -m floating", Checkout, false, []string{"1 commit ("}, "stash"},
		{"one on no branch of a worktree inside", "git worktree add -q --detach .in; git -C .in commit -q --allow-empty -m floating", Checkout, false, []string{"1 commit ("}, "stash"},
		{"the newest day of several", "for d in 2024-05-06 2026-01-02 2025-03-04; do GIT_COMMITTER_DATE=\"$d 12:00 +0000\" git commit -q --allow-empty -m x; done", Checkout, false, []string{"3 commits (the newest from 2026-01-02)"}, "2025"},
		{"a stash", "echo 2 >first; git stash -q", Checkout, false, []string{"finds 1 stash (the newest from 20"}, "commit"},
		{"a commit and a stash", "git commit -q --allow-empty -m kept; echo 2 >first; git stash -q", Checkout, false, []string{"1 commit (", " and 1 stash ("}, "commits"},
		{"a remote that was never there", "git remote remove origin", Checkout, false, []string{"1 commit ("}, "stash"},
		{"a file that is not committed", "echo 2 >first", Checkout, false, nil, "Git"},
		{"the history alone", "git commit -q --allow-empty -m kept", History, false, []string{"1 commit ("}, "stash"},
		{"a worktree keeps its commits elsewhere", "git commit -q --allow-empty -m kept", Worktree, false, nil, "Git"},
		{"everything in it but .git", "git commit -q --allow-empty -m kept", Checkout, true, nil, "Git"},
		{"no checkout at all", "rm -rf .git", Checkout, false, nil, "Git"},
		{"something else", "git commit -q --allow-empty -m kept", Home, false, nil, "Git"},
		{"a repository that names programs", "git commit -q --allow-empty -m kept; echo '* filter=x diff=x' >.git/info/attributes; for k in filter.x.clean filter.x.process core.fsmonitor core.pager gpg.program diff.external core.sshCommand; do git config $k 'touch ran; cat'; done; git config log.showSignature true; touch first", Checkout, false, []string{"1 commit ("}, "stash"},
	} {
		t.Run(c.name, func(t *testing.T) {
			top := t.TempDir()
			run := exec.Command("sh", "-ec", `git init -q --bare -b main ../far.git; git init -q -b main .
git config user.name t; git config user.email t@example.invalid
echo 1 >first; git add first; git commit -qm begin; git remote add origin ../far.git; git push -q origin main
`+c.script)
			run.Dir = os.Native(filepath.Join(top, "repo"))
			if err := os.Mkdir(run.Dir, 0o755); err != nil {
				t.Fatal(err)
			}
			if out, err := run.CombinedOutput(); err != nil {
				t.Fatalf("%v\n%s", err, out)
			}
			path := run.Dir
			if c.reason == History {
				path += "/.git"
			}
			t.Setenv("GIT_DIR", "/nowhere") // the caller's own never answers for this one
			said := OnlyHere(Verdict{Reason: c.reason, Path: path, All: c.all})
			for _, want := range c.says {
				if !strings.Contains(said, want) {
					t.Errorf("%q does not say %q", said, want)
				}
			}
			if _, err := os.Stat(filepath.Join(run.Dir, "ran")); err == nil {
				t.Error("Git started a program that the repository names")
			}
			if strings.Contains(said, c.silent) {
				t.Errorf("%q says %q", said, c.silent)
			}
		})
	}
}
