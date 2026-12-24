package keep

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestOnlyHere(t *testing.T) {
	t.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	t.Setenv("GIT_CONFIG_SYSTEM", os.DevNull)
	const nothing, lost = "finds nothing in it that a remote does not have", "on no remote: "
	for _, c := range []struct {
		name, script, reason string
		all                  bool
		says                 []string
		silent               string
	}{
		{"all pushed", "", Checkout, false, []string{nothing, "Ignored files"}, lost},
		{"two commits not pushed", "echo 1 >a; git add a; git commit -qm 'add invoices'; echo 2 >a; git commit -qam 'add refunds'", Checkout, false,
			[]string{lost + "2 commits (", "add refunds", "add invoices", "Deleting it loses that"}, nothing},
		{"one on a branch left behind", "git switch -qc old; git commit -q --allow-empty -m 'half done'; git switch -q main", Checkout, false, []string{"1 commit (", "half done"}, nothing},
		{"one on no branch", "git switch -q --detach; git commit -q --allow-empty -m floating", Checkout, false, []string{"1 commit (", "floating"}, nothing},
		{"more than are named", "for i in 1 2 3 4 5; do git commit -q --allow-empty -m \"step $i\"; done", Checkout, false, []string{"5 commits (", "step 5", "..."}, "step 1"},
		{"changed and new files", "echo 2 >first; echo x >'new file'", Checkout, false, []string{"2 changed or new files (", `"first"`, `"new file"`}, "commit"},
		{"a stash", "echo 2 >first; git stash -q", Checkout, false, []string{"1 stash ("}, "commits"},
		{"a remote that was never there", "git remote remove origin", Checkout, false, []string{"1 commit (", "begin"}, nothing},
		{"an ignored file", "echo .env >>.git/info/exclude; echo K=1 >.env", Checkout, false, []string{nothing, "such as a .env"}, lost},
		{"a name that is not one line", "git commit -q --allow-empty -m \"$(printf 'a\\033[2Jb')\"", Checkout, false, []string{`a\x1b[2Jb`}, "\x1b"},
		{"the history alone", "echo 2 >first; git commit -q --allow-empty -m kept", History, false, []string{"1 commit (", "kept"}, "file"},
		{"a worktree keeps its commits elsewhere", "git commit -q --allow-empty -m kept; echo 2 >first", Worktree, false, []string{"1 changed or new file ("}, "commit"},
		{"a worktree with nothing to name", "git commit -q --allow-empty -m kept", Worktree, false, nil, "Git"},
		{"everything in it but .git", "git commit -q --allow-empty -m kept; echo 2 >first", Checkout, true, []string{"1 changed or new file ("}, "commit"},
		{"everything in it, all committed", "git commit -q --allow-empty -m kept", Checkout, true, nil, "Git"},
		{"no checkout at all", "rm -rf .git", Checkout, false, nil, "Git"},
		{"something else", "echo 2 >first", Home, false, nil, "Git"},
	} {
		t.Run(c.name, func(t *testing.T) {
			top := t.TempDir()
			run := exec.Command("sh", "-ec", `git init -q --bare -b main ../far.git; git init -q -b main .
git config user.name t; git config user.email t@example.invalid
echo 1 >first; git add first; git commit -qm begin; git remote add origin ../far.git; git push -q origin main
`+c.script)
			run.Dir = filepath.Join(top, "repo")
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
			said := onlyHere(Verdict{Reason: c.reason, Path: path, All: c.all})
			for _, want := range c.says {
				if !strings.Contains(said, want) {
					t.Errorf("%q does not say %q", said, want)
				}
			}
			if strings.Contains(said, c.silent) {
				t.Errorf("%q says %q", said, c.silent)
			}
		})
	}
}
