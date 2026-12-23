//go:build unix

package git

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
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
	places, err := call{global: at}.git("", "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir")
	if err != nil {
		return false, err
	}
	dir, common, _ := strings.Cut(places, "\n")
	scratch, err := os.MkdirTemp("", "hov-guard-")
	if err != nil {
		return false, err
	}
	defer os.RemoveAll(scratch)
	// An index of its own, so that the caller's stays as it is.
	own, from := filepath.Join(scratch, "index"), os.Getenv("GIT_INDEX_FILE")
	if from == "" {
		from = filepath.Join(dir, "index")
	} else if !filepath.IsAbs(from) {
		from = filepath.Join(top, from)
	}
	if err := copyFile(from, own); err != nil && !os.IsNotExist(err) {
		return false, err
	}
	unfiltered := call{global: at}.unfiltered()
	aside := call{
		global: append([]string{"-C", top, "--git-dir=" + dir, "--work-tree=" + top, "-c", "core.safecrlf=false", "-c", "core.fsmonitor=false"}, unfiltered...),
		env: []string{"GIT_INDEX_FILE=" + own, "GIT_AUTHOR_NAME=hov-guard", "GIT_AUTHOR_EMAIL=hov-guard@localhost",
			"GIT_COMMITTER_NAME=hov-guard", "GIT_COMMITTER_EMAIL=hov-guard@localhost"},
	}
	head, _ := aside.git("", "rev-parse", "-q", "--verify", "HEAD^{commit}")
	headTree, _ := aside.git("", "rev-parse", "-q", "--verify", "HEAD^{tree}")
	if head == "" {
		if headTree, err = aside.git("", "mktree"); err != nil { // a tree with nothing in it
			return false, err
		}
	}
	staged, _ := aside.git("", "write-tree") // nothing in the middle of a merge

	// Files marked "assume unchanged" are not looked at while they have the mark, and
	// those outside a sparse checkout are not expected to be there.
	marks, err := aside.git("", "ls-files", "-v", "-z")
	if err != nil {
		return false, err
	}
	var assumed, outside []string
	for _, entry := range strings.Split(marks, "\x00") {
		mark, path, _ := strings.Cut(entry, " ")
		if mark != strings.ToUpper(mark) {
			assumed = append(assumed, path)
		}
		if strings.ToUpper(mark) == "S" && exists(filepath.Join(top, path)) {
			outside = append(outside, path)
		}
	}
	for option, paths := range map[string][]string{"--no-assume-unchanged": assumed, "--no-skip-worktree": outside} {
		if len(paths) > 0 {
			if _, err := aside.git(strings.Join(paths, "\x00"), "update-index", option, "-z", "--stdin"); err != nil {
				return false, err
			}
		}
	}

	risk := stake{top: top, seen: map[string]bool{}}
	if c.command == "clean" || c.command == "worktree" { // these take files git does not track
		err = aside.loose(&risk, ignored)
	} else {
		err = aside.covered(&risk, c)
	}
	if err != nil {
		return false, err
	}
	if len(risk.large) > 0 {
		return false, fmt.Errorf("too large for a copy: %s", sample(risk.large))
	}
	if c.command == "clean" { // leaves the files git tracks alone, and so must the way back
		_, err = aside.git("", "read-tree", "--empty")
	} else if _, err = aside.git("", "add", "--sparse", "-u", "."); err != nil && len(outside) == 0 {
		_, err = aside.git("", "add", "-u", ".") // a git from before sparse checkouts had the option
	}
	if err != nil {
		return false, err
	}
	files := len(risk.list)
	if files > 0 {
		if _, err := aside.git(strings.Join(risk.list, "\x00"), "update-index", "--add", "--replace", "-z", "--stdin"); err != nil {
			return false, err
		}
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
	index := ""
	if staged != "" && staged != headTree && staged != tree && c.command != "clean" {
		if index, err = aside.git("", "commit-tree", append([]string{staged, "-m", message + ", as staged"}, parents...)...); err != nil {
			return false, err
		}
		parents = append(parents, "-p", index)
	}
	commit, err := aside.git("", "commit-tree", append([]string{tree, "-m", message}, parents...)...)
	if err != nil {
		return false, err
	}

	// The way back puts the files where they were and stages what was staged, no more.
	back := "git -C " + quoted(top)
	if c.elsewhere() || !exists(filepath.Join(top, ".git")) {
		back += " --git-dir=" + quoted(dir) + " --work-tree=" + quoted(top)
	}
	for i := 1; i < len(unfiltered); i += 2 {
		back += " -c " + quoted(unfiltered[i])
	}
	restore := func(from, options string) string {
		return fmt.Sprintf("%s restore --source=%.12s %s", back, from, options)
	}
	way := restore(commit, "--worktree :/")
	switch {
	case c.command == "clean":
		way = restore(commit, "--overlay --worktree :/")
	case c.command == "worktree":
		way = fmt.Sprintf("git -C %s worktree add --detach <new folder> %.12s", quoted(common), commit)
	case index != "":
		way += " && " + restore(index, "--staged :/")
	case staged == tree && staged != headTree:
		way = restore(commit, "--staged --worktree :/")
	}
	if len(outside) > 0 && c.command != "worktree" && c.command != "clean" {
		way += " && " + restore(commit, "--worktree --ignore-skip-worktree-bits --")
		for _, path := range outside {
			way += " " + quoted(path)
		}
	}
	fmt.Fprintf(os.Stderr, "hov-guard: kept the changed files of %s in a commit first, which git holds for two weeks. To get them back: %s\n", top, way)
	if len(risk.left) > 0 {
		fmt.Fprintf(os.Stderr, "hov-guard: ignored files that are not in that commit: %s\n", sample(risk.left))
	}
	keep.Record(map[string]any{"via": "git", "reason": "kept", "path": top, "commit": commit})
	return true, nil
}

// unfiltered are the options that have git take files as they are, and put them back so. A
// filter such as nbstripout, which leaves the output out of a notebook, would leave it out
// of the copy too. Large files in git-lfs keep theirs: it holds all of a file.
func (c call) unfiltered() (options []string) {
	out, _ := c.git("", "config", "-z", "--name-only", "--get-regexp", `^filter\..*\.(clean|smudge|process|required)$`)
	keys := strings.Split(out, "\x00")
	slices.Sort(keys)
	for _, key := range slices.Compact(keys) {
		if key == "" || strings.HasPrefix(key, "filter.lfs.") || strings.Contains(key, "=") {
			continue
		}
		off := ""
		if strings.HasSuffix(key, ".required") {
			off = "false"
		}
		options = append(options, "-c", key+"="+off)
	}
	return options
}

// stake is what a call could take of the files that git does not track.
type stake struct {
	top   string
	list  []string // to copy
	large []string // too large to copy
	left  []string // ignored, and not copied
	seen  map[string]bool
	total int64
}

// add takes a file, or every file in a folder.
func (s *stake) add(path string) error {
	return filepath.WalkDir(filepath.Join(s.top, path), func(full string, entry fs.DirEntry, err error) error {
		if err == nil && entry.Name() == ".git" {
			err = errors.New("a repository of its own is in the way: " + filepath.Dir(full))
		}
		if err != nil || entry.IsDir() {
			return err
		}
		path, err := filepath.Rel(s.top, full)
		if err != nil || s.seen[path] || !entry.Type().IsRegular() && entry.Type()&fs.ModeSymlink == 0 {
			return err
		}
		s.seen[path] = true
		info, err := entry.Info()
		if err != nil {
			return err
		}
		if s.total += info.Size(); info.Size() > untracked || s.total > together {
			s.large = append(s.large, path)
		} else {
			s.list = append(s.list, path)
		}
		return nil
	})
}

// loose finds the files git does not track. Of the ignored ones, it leaves out those that
// a build makes again, and names the others that are large or in an ignored folder.
func (c call) loose(s *stake, ignored bool) error {
	args := []string{"--porcelain", "-z", "--untracked-files=all"}
	if ignored {
		args = append(args, "--ignored=matching")
	}
	out, err := c.git("", "status", args...)
	if err != nil {
		return err
	}
	for _, entry := range strings.Split(out, "\x00") {
		kind, path, _ := strings.Cut(entry, " ")
		if kind != "??" && kind != "!!" || kind == "!!" && rebuilt(path) {
			continue
		}
		if kind == "!!" {
			if info, err := os.Lstat(filepath.Join(s.top, path)); err == nil && (info.IsDir() || info.Size() > largest) {
				s.left = append(s.left, path)
				continue
			}
		}
		if strings.HasSuffix(path, "/") { // a repository of its own, which is not taken: erases asks
			continue
		}
		if err := s.add(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	return nil
}

// covered finds the files git does not track that a call writes over or clears out of the
// way, about which git says nothing: those that stand where it puts a file, in a folder
// that stands there, or where it needs a folder.
func (c call) covered(s *stake, asked call) error {
	// Where git tracks a file that is not there now, the call puts it back.
	paths, err := c.absent("diff-files")
	if err != nil {
		return err
	}
	if asked.command == "mv" {
		paths = append(paths, asked.moves(s.top)...)
	}
	trees := map[string]bool{}
	for _, commit := range c.commits(asked) {
		tree, err := c.git("", "rev-parse", "-q", "--verify", commit+"^{tree}")
		if err != nil || trees[tree] {
			continue // a path, or a repository with no commit yet
		}
		trees[tree] = true
		more, err := c.absent("diff-index", "--cached", tree)
		if err != nil {
			return err
		}
		paths = append(paths, more...)
	}
	for _, path := range paths {
		if err := s.inTheWay(path); err != nil {
			return err
		}
	}
	return nil
}

// inTheWay takes what stands where a call puts a file: a file or a folder at that path,
// or a file that has the name of one of its folders.
func (s *stake) inTheWay(path string) error {
	for at := 0; at < len(path); {
		if next := strings.IndexByte(path[at+1:], '/'); next < 0 {
			at = len(path)
		} else {
			at += 1 + next
		}
		info, err := os.Lstat(filepath.Join(s.top, path[:at]))
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		} else if err != nil {
			return err
		}
		if at == len(path) || !info.IsDir() {
			return s.add(path[:at])
		}
	}
	return nil
}

// absent lists the files that a tree has and the index does not, or that the index has
// and the folder does not. Submodules are not files.
func (c call) absent(command string, args ...string) (paths []string, err error) {
	out, err := c.git("", command, append([]string{"--raw", "-z", "--diff-filter=D"}, args...)...)
	words := strings.Split(out, "\x00")
	for i := 0; i+1 < len(words); i += 2 {
		if !strings.HasPrefix(words[i], ":160000") {
			paths = append(paths, words[i+1])
		}
	}
	return paths, err
}

// commits are the ones a call may take files from.
func (c call) commits(asked call) []string {
	found := []string{"HEAD"}
	switch asked.command {
	case "merge", "rebase", "cherry-pick", "revert", "am":
		return append(found, "ORIG_HEAD")
	}
	for _, word := range asked.rest {
		if word == "--" {
			break
		}
		if _, value, ok := strings.Cut(word, "="); ok { // --source=main
			word = value
		}
		word = strings.TrimPrefix(word, "-s")
		switch {
		case word == "-":
			found = append(found, "@{-1}")
		case word != "" && word[0] != '-':
			found = append(found, word)
			if asked.command == "checkout" || asked.command == "switch" { // a branch only a remote has
				remote, _ := c.git("", "for-each-ref", "--format=%(refname)", "refs/remotes/*/"+word)
				found = append(found, strings.Fields(remote)...)
			}
		}
	}
	return found
}

// moves are the places in the checkout that `git mv` puts its files.
func (c call) moves(top string) (paths []string) {
	names := options(c.rest, "").operands
	folder, err := filepath.Abs(c.folder())
	if err == nil {
		folder, err = filepath.EvalSymlinks(folder)
	}
	if err != nil || len(names) < 2 {
		return nil
	}
	for i, name := range names {
		if names[i] = filepath.Clean(name); !filepath.IsAbs(name) {
			names[i] = filepath.Join(folder, name)
		}
	}
	to := names[len(names)-1]
	for _, name := range names[:len(names)-1] {
		path := to
		if info, err := os.Stat(to); err == nil && info.IsDir() {
			path = filepath.Join(to, filepath.Base(name))
		}
		if path, err := filepath.Rel(top, path); err == nil && !strings.HasPrefix(path, "../") {
			paths = append(paths, path)
		}
	}
	return paths
}

// copyFile copies an index with its date.
func copyFile(from, to string) error {
	in, err := os.Open(from)
	if err != nil {
		return err
	}
	defer in.Close()
	info, err := in.Stat()
	if err != nil {
		return err
	}
	out, err := os.OpenFile(to, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	// Git takes a file written after its index to be changed, and else goes by size and date.
	return os.Chtimes(to, info.ModTime(), info.ModTime())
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
