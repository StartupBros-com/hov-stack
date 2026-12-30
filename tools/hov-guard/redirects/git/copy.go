package git

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What is copied, each file and together. A larger file is linked.
const (
	single   = 50 << 20
	together = 200 << 20
	stays    = 14 * 24 * time.Hour
)

// A hold is what a call could take from a checkout, set aside before it runs, for a machine
// without the harness's work copies. It is a folder in the repository's own, so no push
// sends it and nothing in the checkout shows it. Files in it are plain copies, byte for byte.
// A large one is a second link to the file in the checkout, which takes no time: git makes a
// new file where it writes, so this one stays, though a program that has it open can still
// write to it. Once git has run, what it did not take leaves the hold.
type hold struct {
	call   call // as it was asked
	aside  call // puts questions to git about the checkout, with an index of their own
	top    string
	dir    string // the folder
	head   string // the commit the checkout is at
	branch string
	common string // the repository
	linked bool   // the checkout is a worktree of it
	files  []held
	merge  []string // the files in which git keeps a merge that is not finished
	seen   map[string]bool
	copied int64
	absent []string // what is staged as deleted and is not there
	staged string   // the entries of the index that are not in HEAD, for git update-index
}

type held struct {
	path string
	as   string // for one that git calls unchanged, going by what a filter leaves of it: what git has
	was  fs.FileInfo
}

// nested is a repository of its own that the call would take or write into.
type nested string

func (path nested) Error() string { return "a repository of its own is in the way: " + string(path) }

// setAside makes the hold of a call, or nil when there is nothing at stake. An error means
// that something is, and could not be kept.
func setAside(c call, at []string, top string, ignored bool) (h *hold, err error) {
	places, err := call{global: at}.git("", "rev-parse", "--path-format=absolute", "--absolute-git-dir", "--git-common-dir")
	if err != nil {
		return nil, err
	}
	dir, common, _ := strings.Cut(places, "\n")
	scratch, err := os.MkdirTemp("", "hov-guard-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(scratch)
	// An index of its own, so that the caller's stays as it is.
	own, from := filepath.Join(scratch, "index"), index(dir, top)
	if err := copyFile(from, own, 0o600); err != nil && !os.IsNotExist(err) {
		return nil, err
	}
	global := []string{"-C", top, "--git-dir=" + dir, "--work-tree=" + top}
	h = &hold{call: c, top: top, common: common, linked: dir != common, seen: map[string]bool{},
		aside: call{global: append(global, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"), env: []string{"GIT_INDEX_FILE=" + own}}}
	h.head, _ = h.aside.git("", "rev-parse", "-q", "--verify", "HEAD^{commit}")
	h.branch, _ = h.aside.git("", "symbolic-ref", "-q", "--short", "HEAD")
	if err := h.unmark(); err != nil {
		return nil, err
	}

	store := filepath.Join(common, "hov-guard")
	expire(store)
	h.dir = filepath.Join(store, fmt.Sprintf("%s-%d", time.Now().Format("20060102-150405"), os.Getpid()))
	defer func() {
		if err != nil || len(h.files) == 0 && h.staged == "" {
			os.RemoveAll(h.dir)
			os.Remove(store) // when it is empty
			h = nil
		}
	}()
	if err := os.MkdirAll(h.dir, 0o700); err != nil {
		return h, err
	}
	switch c.command {
	case "clean":
		return h, h.loose(at, ignored, options(c.rest, "e", "--exclude").operands)
	case "worktree":
		err = h.loose(at, true, nil)
	default:
		err = h.covered()
	}
	if err == nil && c.command != "mv" { // which takes the changes in a file along
		err = h.changed()
	}
	if err == nil && c.stages() {
		h.staged, err = h.unlike()
	}
	if err == nil && h.staged != "" {
		// A file that is as it was staged is only in the index and the checkout, and the
		// call can take it from both.
		for _, entry := range strings.Split(h.staged, "\x00") {
			about, path, _ := strings.Cut(entry, "\t")
			if info, gone := os.Lstat(filepath.Join(top, path)); path != "" && gone == nil && err == nil {
				err = h.take(held{path: path}, info)
			} else if gone != nil && strings.HasPrefix(about, "000000 ") {
				h.absent = append(h.absent, path)
			}
		}
		if err == nil {
			err = h.pack()
		}
		for _, name := range []string{"MERGE_HEAD", "MERGE_MODE", "MERGE_MSG"} {
			if err == nil && exists(filepath.Join(dir, "MERGE_HEAD")) && exists(filepath.Join(dir, name)) {
				h.merge = append(h.merge, filepath.Join(dir, name))
				err = copyFile(filepath.Join(dir, name), filepath.Join(h.dir, name), 0o600)
			}
		}
	}
	if err == nil {
		err = h.script()
	}
	return h, err
}

func index(dir, top string) string {
	from := os.Getenv("GIT_INDEX_FILE")
	if from == "" {
		return filepath.Join(dir, "index")
	} else if !filepath.IsAbs(from) {
		return filepath.Join(top, from)
	}
	return from
}

// stages reports a call that can change what is staged.
func (c call) stages() bool {
	switch c.command {
	case "apply", "checkout-index", "mv":
		return false
	case "restore":
		o := options(c.rest, "sU")
		return o.short['S'] || o.has("--staged")
	}
	return true
}

// unmark has git look at every file that is there: one marked "assume unchanged" is not
// looked at while it has the mark, and one outside a sparse checkout is not expected.
func (h *hold) unmark() error {
	marks, err := h.aside.git("", "ls-files", "-v", "-z")
	if err != nil {
		return err
	}
	unmark := map[string][]string{}
	for _, entry := range strings.Split(marks, "\x00") {
		mark, path, _ := strings.Cut(entry, " ")
		if mark != strings.ToUpper(mark) {
			unmark["--no-assume-unchanged"] = append(unmark["--no-assume-unchanged"], path)
		}
		if strings.ToUpper(mark) == "S" && exists(filepath.Join(h.top, path)) {
			unmark["--no-skip-worktree"] = append(unmark["--no-skip-worktree"], path)
		}
	}
	for option, paths := range unmark {
		if _, err := h.aside.git(strings.Join(paths, "\x00"), "update-index", option, "-z", "--stdin"); err != nil {
			return err
		}
	}
	return nil
}

// changed takes the files that are not as the index has them. Git goes by what a filter
// such as nbstripout leaves of a file, so those with a filter are taken as well: git-lfs
// alone keeps all of a file.
func (h *hold) changed() error {
	out, err := h.aside.git("", "diff-files", "--name-only", "-z", "--ignore-submodules")
	if err != nil {
		return err
	}
	var files []held
	for _, path := range strings.Split(out, "\x00") {
		files = append(files, held{path: path})
	}
	keys, _ := h.aside.git("", "config", "-z", "--name-only", "--get-regexp", `^filter\..*\.(clean|process)$`)
	for _, key := range strings.Split(keys, "\x00") {
		name := strings.TrimPrefix(key, "filter.")
		if name = name[:max(0, strings.LastIndex(name, "."))]; name == "" || name == "lfs" {
			continue
		}
		list, _ := h.aside.git("", "ls-files", "--stage", "-z", ":(attr:filter="+name+")")
		for _, entry := range strings.Split(list, "\x00") {
			about, path, _ := strings.Cut(entry, "\t")
			if part := strings.Fields(about); len(part) == 3 {
				files = append(files, held{path: path, as: part[1]})
			}
		}
	}
	for _, file := range files {
		info, err := os.Lstat(filepath.Join(h.top, file.path))
		if file.path == "" || errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ENOTDIR) || err == nil && info.IsDir() {
			continue // what stands in its place is not git's, and covered takes it
		}
		if err == nil {
			err = h.take(file, info)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

// take puts a file in the hold.
func (h *hold) take(file held, info fs.FileInfo) error {
	path := file.path
	if h.seen[path] || !info.Mode().IsRegular() && info.Mode()&fs.ModeSymlink == 0 {
		return nil
	}
	from, to := filepath.Join(h.top, path), filepath.Join(h.dir, "files", path)
	if err := os.MkdirAll(filepath.Dir(to), 0o700); err != nil {
		return err
	}
	if info.Mode()&fs.ModeSymlink != 0 {
		target, err := os.Readlink(from)
		if err == nil {
			err = os.Symlink(target, to)
		}
		if err != nil {
			return err
		}
	} else if size := info.Size(); size <= single && h.copied+size <= together {
		h.copied += size
		if err := copyFile(from, to, info.Mode().Perm()); err != nil {
			return err
		}
	} else if err := os.Link(from, to); err != nil {
		return fmt.Errorf("%s is too large for a copy, and could not be linked: %w", path, err)
	}
	h.seen[path], file.was = true, info
	h.files = append(h.files, file)
	return nil
}

// add takes a file, or every file in a folder.
func (h *hold) add(path string, ignored bool) error {
	return filepath.WalkDir(filepath.Join(h.top, path), func(full string, entry fs.DirEntry, err error) error {
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		} else if err != nil {
			return err
		}
		if entry.IsDir() {
			if exists(filepath.Join(full, ".git")) {
				if h.call.command == "clean" && options(h.call.rest, "e", "--exclude").forced < 2 {
					return fs.SkipDir // git leaves it
				}
				return nested(full)
			}
			if ignored && remade[entry.Name()] {
				return fs.SkipDir
			}
			return nil
		}
		path, err := filepath.Rel(h.top, full)
		if err != nil {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		return h.take(held{path: path}, info)
	})
}

// unlike lists the entries of the index that differ from HEAD, those of a merge that is not
// resolved included, as `git update-index --index-info` reads them.
func (h *hold) unlike() (string, error) {
	tree := h.head
	if tree == "" {
		var err error
		if tree, err = h.aside.git("", "hash-object", "-t", "tree", "--stdin"); err != nil {
			return "", err
		}
	}
	out, err := h.aside.git("", "diff-index", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=none", tree)
	if err != nil {
		return "", err
	}
	stages, err := h.aside.git("", "ls-files", "--unmerged", "-z")
	if err != nil {
		return "", err
	}
	var list strings.Builder
	words := strings.Split(out, "\x00")
	for i := 0; i+1 < len(words); i += 2 { // :<mode> <mode> <hash> <hash> <letter>, the path
		if part := strings.Fields(words[i]); len(part) == 5 {
			fmt.Fprintf(&list, "%s %s\t%s\x00", part[1], part[3], words[i+1])
		}
	}
	return list.String() + stages, nil
}

// pack keeps the contents of what is staged, which git deletes when it is older than two
// weeks and nothing leads to it.
func (h *hold) pack() error {
	var hashes strings.Builder
	for _, entry := range strings.Split(h.staged, "\x00") {
		if part := strings.Fields(entry); len(part) > 2 && part[0] != "160000" && strings.Trim(part[1], "0") != "" {
			hashes.WriteString(part[1] + "\n")
		}
	}
	if err := os.WriteFile(filepath.Join(h.dir, "staged"), []byte(h.staged), 0o600); err != nil {
		return err
	}
	name, err := h.aside.git(hashes.String(), "pack-objects", "-q", filepath.Join(h.dir, "staged"))
	if err != nil {
		return err
	}
	os.Remove(filepath.Join(h.dir, "staged-"+name+".idx"))
	os.Remove(filepath.Join(h.dir, "staged-"+name+".rev"))
	return os.Rename(filepath.Join(h.dir, "staged-"+name+".pack"), filepath.Join(h.dir, "staged.pack"))
}

// script writes the way back. It is a file of its own, for an agent or a person to read, and
// it works when this program is gone.
func (h *hold) script() error {
	git := "git"
	if h.call.elsewhere() || h.call.command != "worktree" && !exists(filepath.Join(h.top, ".git")) {
		git += " " + quoted(h.aside.global[2]) + " " + quoted(h.aside.global[3])
	}
	var s strings.Builder
	fmt.Fprintf(&s, `#!/bin/sh
# Puts back what "git %s" took from this folder on %s.
# What stands in its place now is moved to a folder beside this file.
set -e
kept=%s
export top=%s instead="$kept/replaced-$$"
aside='
  aside() {
    if [ ! -e "$top/$1" ] && [ ! -L "$top/$1" ]; then return; fi
    over=$1
    while [ "$over" != "${over%%/*}" ]; do
      over=${over%%/*}
      if [ -L "$top/$over" ]; then return; fi # it is not in this checkout
    done
    case $1 in */*) mkdir -p "$instead/${1%%/*}" ;; *) mkdir -p "$instead" ;; esac
    mv "$top/$1" "$instead/$1"
  }'
`, h.call.command, time.Now().Format("2 January 2006 at 15:04"), quoted(h.dir), quoted(h.top))
	if h.linked && h.head != "" { // the worktree may be gone by then, by this call or a later one
		fmt.Fprintf(&s, "if [ ! -e \"$top\" ]; then\n  git -C %s worktree add -f --detach \"$top\" %s\n", quoted(h.common), h.head)
		if h.branch != "" {
			fmt.Fprintf(&s, "  git -C \"$top\" checkout -q %s -- || true # it can be in use elsewhere by now\n", quoted(h.branch))
		}
		s.WriteString("fi\n")
	}
	if len(h.files) > 0 {
		s.WriteString(`cd "$kept/files"
find . ! -type d -exec sh -ec "$aside"'
  for file; do
    up=. rest=${file#./}
    while [ "$rest" != "${rest#*/}" ]; do
      up=$up/${rest%%/*} rest=${rest#*/}
      if [ -L "$top/$up" ] || [ ! -d "$top/$up" ]; then aside "$up"; fi
    done
    aside "$file"
    mkdir -p "$top/${file%/*}"
    cp -Pp "$file" "$top/$file"
  done' sh {} +
`)
	}
	if h.staged != "" {
		if len(h.absent) > 0 {
			s.WriteString("eval \"$aside\" # what was staged as deleted\n")
		}
		for _, path := range h.absent {
			fmt.Fprintf(&s, "aside %s\n", quoted(path))
		}
		if from := os.Getenv("GIT_INDEX_FILE"); from != "" {
			fmt.Fprintf(&s, "export GIT_INDEX_FILE=%s\n", quoted(index("", h.top)))
		}
		fmt.Fprintf(&s, "cd \"$top\"\n%s unpack-objects -q <\"$kept/staged.pack\"\n%s update-index -z --index-info <\"$kept/staged\"\n", git, git)
		for _, path := range h.merge {
			fmt.Fprintf(&s, "cp \"$kept/%s\" %s\n", filepath.Base(path), quoted(path))
		}
	}
	return os.WriteFile(filepath.Join(h.dir, "restore"), []byte(s.String()), 0o700)
}

// settle runs once git has, and leaves in the hold what git took.
func (h *hold) settle() {
	var gone []string
	var size int64
	files := h.files
	h.files = nil
	for _, file := range files {
		kept := filepath.Join(h.dir, "files", file.path)
		now, err := os.Lstat(filepath.Join(h.top, file.path))
		untouched := err == nil && os.SameFile(now, file.was) && now.Size() == file.was.Size() && now.ModTime().Equal(file.was.ModTime()) && now.Mode() == file.was.Mode()
		if untouched || alike(kept, filepath.Join(h.top, file.path)) || file.as != "" && h.known(file, kept) {
			os.Remove(kept)
			for dir := filepath.Dir(kept); dir != h.dir && os.Remove(dir) == nil; dir = filepath.Dir(dir) {
			}
			continue
		}
		h.files = append(h.files, file)
		gone = append(gone, file.path)
		if info, err := os.Lstat(kept); err == nil {
			size += info.Size()
		}
	}
	if h.staged != "" {
		h.aside.env = nil // the index as git left it
		if now, err := h.unlike(); err == nil && now == h.staged {
			h.staged = ""
			os.Remove(filepath.Join(h.dir, "staged"))
			os.Remove(filepath.Join(h.dir, "staged.pack"))
		}
		for _, entry := range strings.Split(h.staged, "\x00") {
			if _, path, ok := strings.Cut(entry, "\t"); ok && !slices.Contains(gone, path) {
				gone = append(gone, path)
			}
		}
	}
	if len(gone) == 0 {
		os.RemoveAll(h.dir)
		os.Remove(filepath.Dir(h.dir)) // when it is empty
		return
	}
	if err := h.script(); err != nil {
		fmt.Fprintf(os.Stderr, "hov-guard: %v\n", err)
	}
	fmt.Fprintf(os.Stderr, "hov-guard: git %s took uncommitted work in %s: %s. It is kept for two weeks. To get it back: sh %s\n",
		h.call.command, h.top, sample(gone), quoted(filepath.Join(h.dir, "restore")))
	if size > 1<<30 {
		fmt.Fprintf(os.Stderr, "hov-guard: That is %.1f GB of disk. To have it back now: rm -r %s\n", float64(size)/(1<<30), quoted(h.dir))
	}
	keep.Record(map[string]any{"via": "git", "reason": "kept", "path": h.top, "copy": h.dir})
}

// known reports a file that git writes just so from what it has.
func (h *hold) known(file held, kept string) bool {
	is, errIs := os.ReadFile(kept)
	was, err := h.aside.git("", "cat-file", "--filters", "--path="+file.path, file.as)
	return errIs == nil && err == nil && was == strings.TrimSuffix(string(is), "\n")
}

// alike reports two files that are one and the same, or hold the same and both run or not.
func alike(kept, now string) bool {
	a, errA := os.Lstat(kept)
	b, errB := os.Lstat(now)
	if errA != nil || errB != nil || a.Mode().Type() != b.Mode().Type() ||
		a.Mode().IsRegular() && a.Mode()&0o100 != b.Mode()&0o100 {
		return false
	}
	if a.Mode()&fs.ModeSymlink != 0 {
		was, _ := os.Readlink(kept)
		is, _ := os.Readlink(now)
		return was == is
	}
	if os.SameFile(a, b) {
		return true
	}
	if a.Size() != b.Size() {
		return false
	}
	x, errX := os.Open(kept)
	y, errY := os.Open(now)
	if errX != nil || errY != nil {
		return false
	}
	defer x.Close()
	defer y.Close()
	one, two := make([]byte, 64<<10), make([]byte, 64<<10)
	for {
		n, err := io.ReadFull(x, one)
		m, _ := io.ReadFull(y, two)
		if !bytes.Equal(one[:n], two[:m]) {
			return false
		}
		if err != nil {
			return errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF)
		}
	}
}

var ofAHold = regexp.MustCompile(`^\d{8}-\d{6}-\d+$`)

// expire removes the holds that are more than two weeks old.
func expire(store string) {
	entries, _ := os.ReadDir(store)
	for _, entry := range entries {
		info, err := entry.Info()
		if err == nil && entry.IsDir() && ofAHold.MatchString(entry.Name()) && time.Since(info.ModTime()) > stays {
			os.RemoveAll(filepath.Join(store, entry.Name()))
		}
	}
}

// loose takes the files git does not track, in the whole checkout or in the paths a call
// names. Of the ignored ones, it leaves out those that a build makes again.
func (h *hold) loose(at []string, ignored bool, paths []string) error {
	args := []string{"--porcelain", "-z", "--untracked-files=all", "--ignore-submodules"}
	if ignored {
		args = append(args, "--ignored=matching")
	}
	out, err := call{global: at}.git("", "status", append(append(args, "--"), paths...)...)
	if err != nil {
		return err
	}
	for _, entry := range strings.Split(out, "\x00") {
		kind, path, _ := strings.Cut(entry, " ")
		if kind != "??" && kind != "!!" || kind == "!!" && rebuilt(path) {
			continue
		}
		if kind == "??" && strings.HasSuffix(path, "/") { // a repository of its own: erases asks
			continue
		}
		if err := h.add(path, kind == "!!"); err != nil {
			return err
		}
	}
	return nil
}

// covered finds the files git does not track that a call writes over or clears out of the
// way, about which git says nothing: those that stand where it puts a file, in a folder
// that stands there, or where it needs a folder.
func (h *hold) covered() error {
	// Where git tracks a file that is not there now, the call puts it back.
	paths, err := h.aside.absent("diff-files")
	if err != nil {
		return err
	}
	switch h.call.command {
	case "mv":
		paths = append(paths, h.call.moves(h.top)...)
	case "checkout-index": // which can put its files in another folder
		if prefix, given := value(h.call.rest, "--prefix", false); given && !filepath.IsAbs(prefix) {
			all, err := h.aside.git("", "ls-files", "-z")
			if err != nil {
				return err
			}
			for _, path := range strings.Split(all, "\x00") {
				paths = append(paths, filepath.Clean(prefix+path))
			}
		}
	}
	trees := map[string]bool{}
	for _, name := range h.aside.commits(h.call) {
		commit, err := h.aside.git("", "rev-parse", "-q", "--verify", name)
		if err != nil {
			continue // a path, or a repository with no commit yet
		}
		tree, err := h.aside.git("", "rev-parse", "-q", "--verify", commit+"^{tree}")
		if err != nil || trees[tree] {
			continue
		}
		trees[tree] = true
		more, err := h.aside.absent("diff-index", "--cached", tree)
		if err != nil {
			return err
		}
		paths = append(paths, more...)
	}
	for _, path := range paths {
		if err := h.inTheWay(path); err != nil {
			return err
		}
	}
	return nil
}

// inTheWay takes what stands where a call puts a file: a file or a folder at that path,
// or a file that has the name of one of its folders.
func (h *hold) inTheWay(path string) error {
	for at := 0; at < len(path); {
		if next := strings.IndexByte(path[at+1:], '/'); next < 0 {
			at = len(path)
		} else {
			at += 1 + next
		}
		info, err := os.Lstat(filepath.Join(h.top, path[:at]))
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		} else if err != nil {
			return err
		}
		if at == len(path) || !info.IsDir() {
			return h.add(path[:at], false)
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
		if asked.command == "restore" && len(word) > 1 && word[0] == '-' && word[1] != '-' { // -s main, -smain, -qsmain
			_, word, _ = strings.Cut(word, "s")
		}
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

// copyFile copies a file with its date.
func copyFile(from, to string, mode fs.FileMode) error {
	in, err := os.Open(from)
	if err != nil {
		return err
	}
	defer in.Close()
	info, err := in.Stat()
	if err != nil {
		return err
	}
	out, err := os.OpenFile(to, os.O_CREATE|os.O_EXCL|os.O_WRONLY, mode)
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
	if err := os.Chmod(to, mode); err != nil { // the umask had a say in it
		return err
	}
	// Git takes a file written after its index to be changed, and else goes by size and date.
	return os.Chtimes(to, info.ModTime(), info.ModTime())
}

// clears prints how to get back the stashes that `git stash clear` drops, and the one that
// `git stash drop -q` does: unlike `git stash drop`, they do not say which commits they were.
func (c call) clears() {
	if c.command != "stash" || len(c.rest) == 0 {
		return
	}
	verb, rest := "stash", []string{"list", "--format=%H %gs"}
	switch {
	case c.rest[0] == "clear":
	case c.rest[0] == "drop" && slices.ContainsFunc(c.rest[1:], func(arg string) bool { return arg == "-q" || arg == "--quiet" }):
		one := "stash@{0}"
		for _, arg := range c.rest[1:] {
			if !strings.HasPrefix(arg, "-") {
				one = arg
			}
		}
		if strings.Trim(one, "0123456789") == "" {
			one = "stash@{" + one + "}"
		}
		verb, rest = "log", []string{"-g", "-n", "1", "--format=%H %gs", one, "--"}
	default:
		return
	}
	if list, _ := c.git("", verb, rest...); list != "" {
		fmt.Fprintf(os.Stderr, "hov-guard: git still holds these stashes for two weeks. To get one back: git stash apply <commit>\n%s\n", list)
	}
}

func quoted(word string) string { return "'" + strings.ReplaceAll(word, "'", `'\''`) + "'" }
