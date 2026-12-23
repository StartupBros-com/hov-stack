//go:build unix

package git

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What a copy made by git itself takes of files it does not track, each and together.
const (
	untracked = 50 << 20
	together  = 200 << 20
)

// keepInGit is for a machine without the harness's work copies. It puts the changes a call
// could throw away in a commit that no branch leads to: git deletes such a commit by itself
// after two weeks, and no push takes it along. An error means changes are at stake and
// there is no copy of them.
func keepInGit(c call, at []string, top string, ignored bool) (copied bool, err error) {
	dir, err := call{global: at}.git("", "rev-parse", "--absolute-git-dir")
	if err != nil {
		return false, err
	}
	scratch, err := os.MkdirTemp("", "hov-guard-")
	if err != nil {
		return false, err
	}
	defer os.RemoveAll(scratch)
	// An index of its own, so that the caller's stays as it is.
	index := filepath.Join(scratch, "index")
	from := os.Getenv("GIT_INDEX_FILE")
	if from == "" {
		from = filepath.Join(dir, "index")
	}
	if err := copyFile(from, index); err != nil && !os.IsNotExist(err) {
		return false, err
	}
	aside := call{
		global: []string{"-C", top, "--git-dir=" + dir, "--work-tree=" + top, "-c", "core.safecrlf=false", "-c", "core.fsmonitor=false"},
		env: []string{"GIT_INDEX_FILE=" + index, "GIT_AUTHOR_NAME=hov-guard", "GIT_AUTHOR_EMAIL=hov-guard@localhost",
			"GIT_COMMITTER_NAME=hov-guard", "GIT_COMMITTER_EMAIL=hov-guard@localhost"},
	}
	head, _ := aside.git("", "rev-parse", "-q", "--verify", "HEAD^{commit}")
	headTree, _ := aside.git("", "rev-parse", "-q", "--verify", "HEAD^{tree}")
	staged, _ := aside.git("", "write-tree") // nothing in the middle of a merge

	var list, tooBig []string
	if c.command == "clean" || c.command == "worktree" { // these take files git does not track
		list, tooBig, err = aside.loose(top, ignored)
	} else {
		list, tooBig, err = aside.covered(top, append([]string{"HEAD"}, c.rest...))
	}
	if err != nil {
		return false, err
	}
	if len(tooBig) > 0 {
		return false, fmt.Errorf("too large for a copy: %s", sample(tooBig))
	}
	if c.command != "clean" {
		if _, err := aside.git("", "add", "-u", "."); err != nil {
			return false, err
		}
	}
	files := len(list)
	if _, err := aside.git(strings.Join(list, "\x00"), "update-index", "--add", "--replace", "-z", "--stdin"); files > 0 && err != nil {
		return false, err
	}
	tree, err := aside.git("", "write-tree")
	if err != nil {
		return false, err
	}
	if files == 0 && (c.command == "clean" || tree == headTree && (staged == "" || staged == headTree)) {
		return false, nil // nothing to lose
	}
	parents := []string{}
	if head != "" {
		parents = append(parents, "-p", head)
	}
	message := "hov-guard: " + top + " before git " + c.command
	if staged != "" && staged != headTree && staged != tree {
		index, err := aside.git("", "commit-tree", append([]string{staged, "-m", message + ", as staged"}, parents...)...)
		if err != nil {
			return false, err
		}
		parents = append(parents, "-p", index)
	}
	commit, err := aside.git("", "commit-tree", append([]string{tree, "-m", message}, parents...)...)
	if err != nil {
		return false, err
	}
	back := fmt.Sprintf("git -C %s checkout %.12s -- .", quoted(top), commit)
	if c.command == "worktree" {
		common, _ := aside.git("", "rev-parse", "--path-format=absolute", "--git-common-dir")
		back = fmt.Sprintf("git -C %s worktree add --detach <new folder> %.12s", quoted(common), commit)
	}
	fmt.Fprintf(os.Stderr, "hov-guard: kept the changed files of %s in a commit first; git holds it for two weeks. To get them back: %s\n", top, back)
	keep.Record(map[string]any{"via": "git", "reason": "kept", "path": top, "commit": commit})
	return true, nil
}

// loose lists the files git does not track, and the ones too large to copy. Of the ignored
// ones, those that a build makes again or that are in an ignored folder are left out, as
// cleaned does.
func (c call) loose(top string, ignored bool) (list, tooBig []string, err error) {
	args := []string{"--porcelain", "-z", "--untracked-files=all"}
	if ignored {
		args = append(args, "--ignored=matching")
	}
	out, err := c.git("", "status", args...)
	if err != nil {
		return nil, nil, err
	}
	var total int64
	for _, entry := range strings.Split(out, "\x00") {
		kind, path, _ := strings.Cut(entry, " ")
		if kind != "??" && kind != "!!" || strings.HasSuffix(path, "/") || kind == "!!" && rebuilt(path) {
			continue
		}
		info, err := os.Lstat(filepath.Join(top, path))
		if err != nil || !info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0 {
			continue
		}
		switch total += info.Size(); {
		case kind == "??" && (info.Size() > untracked || total > together):
			tooBig = append(tooBig, path)
		case kind == "??" || info.Size() <= largest:
			list = append(list, path)
		}
	}
	return list, tooBig, nil
}

// covered lists the files git does not track that stand where one of these commits has a
// file: a reset or a checkout writes over them and says nothing.
func (c call) covered(top string, commits []string) (list, tooBig []string, err error) {
	seen := map[string]bool{}
	for _, word := range commits {
		if word == "--" {
			break
		}
		if _, value, ok := strings.Cut(word, "="); ok { // --source=main
			word = value
		}
		word = strings.TrimPrefix(word, "-s")
		if word == "" || word[0] == '-' || seen[word] {
			continue
		}
		seen[word] = true
		tree, err := c.git("", "rev-parse", "-q", "--verify", word+"^{tree}")
		if err != nil {
			continue // a path, or a repository with no commit yet
		}
		out, err := c.git("", "diff-index", "--cached", "--diff-filter=D", "--name-only", "-z", tree)
		if err != nil {
			return nil, nil, err
		}
		for _, path := range strings.Split(strings.TrimSuffix(out, "\x00"), "\x00") {
			info, err := os.Lstat(filepath.Join(top, path))
			switch {
			case path == "" || seen["/"+path] || err != nil || !info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0:
			case info.Size() > untracked:
				tooBig = append(tooBig, path)
			default:
				list = append(list, path)
			}
			seen["/"+path] = true
		}
	}
	return list, tooBig, nil
}

func copyFile(from, to string) error {
	in, err := os.Open(from)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(to, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

// clears prints how to get back the stashes that `git stash clear` drops: unlike `git
// stash drop`, it does not say which commits they were.
func (c call) clears() {
	if c.command != "stash" || len(c.rest) == 0 || c.rest[0] != "clear" {
		return
	}
	if list, _ := c.git("", "stash", "list", "--format=%H %gs"); list != "" {
		fmt.Fprintf(os.Stderr, "hov-guard: git still holds these stashes for two weeks. To get one back: git stash apply <commit>\n%s\n", list)
	}
}

func quoted(word string) string { return "'" + strings.ReplaceAll(word, "'", `'\''`) + "'" }
