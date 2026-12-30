package spare

import (
	"bytes"
	"context"
	"crypto/sha256"
	"fmt"
	"io/fs"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// A program other than rm can delete a checkout with its .git, or put a fresh clone in its
// place. What only that repository held is kept as well: the commits that no remote has, the
// branches and the stash. They are in one pack, made again after a branch or the stash moved.

// Pack is the argument that makes this program do that and nothing else: <checkout> <folder>.
const Pack = "--commits"

const atMost = time.Minute // for one pack

var between = 10 * time.Second // two packs of one checkout

// tips is a mark of where the branches, also those of a remote, the tags and the stash are. It is empty when there is no
// repository here, or when it is a worktree of one that is elsewhere.
func tips(top string) string {
	in := filepath.Join(top, ".git")
	if info, err := os.Lstat(filepath.Join(in, "HEAD")); err != nil || !info.Mode().IsRegular() {
		return ""
	}
	sum := sha256.New()
	for _, name := range []string{"HEAD", "packed-refs", "refs/stash", "logs/refs/stash", "refs/heads", "refs/tags", "refs/remotes", "reftable"} {
		filepath.WalkDir(filepath.Join(in, name), func(path string, entry fs.DirEntry, err error) error {
			if err == nil && !entry.IsDir() {
				if info, err := entry.Info(); err == nil {
					fmt.Fprintln(sum, path, info.Size(), info.ModTime().UnixNano())
				}
			}
			return nil
		})
	}
	return fmt.Sprintf("%x", sum.Sum(nil)[:8])
}

// commits looks whether commits are gone since the last hook, and sees to a new pack. It returns
// what to say about those that are.
func (c *checkout) commits() (said string) {
	if c.names != nil || c.throwaway() {
		return ""
	}
	now, first := tips(c.Top), c.Tips == ""
	if now == "" && first {
		return ""
	}
	if now != c.Tips {
		said = c.missing(now == "")
		c.Tips, c.Moved = now, now != ""
	}
	last := lastPack(c.dir)
	if made, err := os.Stat(last); c.Moved && (last == "" || err != nil || time.Since(made.ModTime()) > between) {
		c.Moved = false
		pack(c.Top, c.dir, first)
	}
	return said
}

// lastPack is the folder of the newest pack that is whole.
func lastPack(dir string) string {
	all, _ := filepath.Glob(filepath.Join(dir, "commits-*"))
	all = slices.DeleteFunc(all, func(one string) bool { return strings.HasSuffix(one, ".new") })
	if len(all) == 0 {
		return ""
	}
	return slices.Max(all)
}

// missing sets the pack aside when the repository has lost any commit in it.
func (c *checkout) missing(all bool) string {
	last := lastPack(c.dir)
	list, err := os.ReadFile(filepath.Join(last, "refs"))
	stash, _ := os.ReadFile(filepath.Join(last, "stash"))
	count, _ := os.ReadFile(filepath.Join(last, "count"))
	if last == "" || err != nil {
		return ""
	}
	alone, _ := strconv.Atoi(strings.TrimSpace(string(count)))
	stashes := bytes.Count(stash, []byte("\n"))
	if alone == 0 && stashes == 0 { // a remote has all of it
		return ""
	}
	if !all {
		var ids strings.Builder
		for line := range strings.Lines(string(list) + string(stash)) {
			id, _, _ := strings.Cut(line, " ")
			ids.WriteString(id + "\n")
		}
		out, err := ask(c.Top, ids.String(), nil, "cat-file", "--batch-check=%(objecttype)")
		if err != nil || !strings.Contains(out, " missing\n") {
			return ""
		}
	}
	dir := filepath.Join(c.dir, "taken", fmt.Sprintf("%s-%d-commits", time.Now().Format("20060102-150405.000"), os.Getpid()))
	if os.MkdirAll(filepath.Dir(dir), 0o700) != nil || os.Rename(last, dir) != nil {
		return ""
	}
	now := time.Now()
	os.Chtimes(dir, now, now) // two weeks from here
	var had []string
	if alone > 0 {
		had = append(had, plural(alone, "commit"))
	}
	if stashes > 0 {
		had = append(had, plural(stashes, "stash"))
	}
	what := "has lost"
	if all {
		what = "is gone, and with it"
	}
	return fmt.Sprintf("hov-guard: the Git repository in %s %s what no remote has: %s. It is kept for two weeks. To get it back: sh %s", c.Top, what, strings.Join(had, " and "), quoted(filepath.Join(dir, "restore")))
}

func plural(n int, one string) string {
	if n == 1 {
		return "1 " + one
	}
	if strings.HasSuffix(one, "sh") {
		one += "e"
	}
	return fmt.Sprintf("%d %ss", n, one)
}

// pack has the commits packed in a process of its own. The first time there is nothing yet that
// could bring them back, so the command waits for it, a second at most.
var pack = func(top, dir string, wait bool) {
	self, err := os.Executable()
	if err != nil {
		return
	}
	run := exec.Command(os.Native(self), Pack, top, dir)
	apart(run)
	if run.Start() != nil {
		return
	}
	if !wait {
		run.Process.Release()
		return
	}
	done := make(chan bool, 1)
	go func() { run.Wait(); done <- true }()
	select {
	case <-done:
	case <-time.After(listing):
	}
}

// Commits is what that process does.
func Commits(top, dir string) {
	yield()
	listing = atMost // nobody waits for this one
	time.AfterFunc(3*atMost, func() { os.Exit(1) })
	repack(top, dir)
}

func repack(top, dir string) {
	free := lock(filepath.Join(dir, "commits.lock"), 0)
	if free == nil {
		return
	}
	defer free()
	for range 3 { // a branch can move meanwhile
		at := tips(top)
		if at == "" || !packed(top, dir) || tips(top) == at {
			return
		}
	}
}

func packed(top, dir string) bool {
	if room(filepath.Dir(dir), 0) != nil {
		return false
	}
	all, err := ask(top, "", nil, "for-each-ref", "--format=%(objectname) %(refname)")
	if err != nil {
		return false
	}
	var mine, revs strings.Builder
	remote := false
	for line := range strings.Lines(all) {
		id, name, _ := strings.Cut(line, " ")
		switch {
		case strings.HasPrefix(name, "refs/remotes/"):
			revs.WriteString("^" + id + "\n")
			remote = true
		case name != "refs/stash\n":
			mine.WriteString(line)
			revs.WriteString(id + "\n")
		}
	}
	head, err := ask(top, "", nil, "symbolic-ref", "-q", "HEAD")
	if err != nil { // it is at a commit, not on a branch
		if head, err = ask(top, "", nil, "rev-parse", "--verify", "-q", "HEAD"); err != nil {
			return false
		}
		revs.WriteString(head)
	}
	count, err := ask(top, revs.String(), nil, "rev-list", "--count", "--stdin")
	if err != nil {
		return false
	}
	stash, _ := ask(top, "", nil, "reflog", "show", "--format=%H %gs", "refs/stash", "--")
	for line := range strings.Lines(stash) {
		id, _, _ := strings.Cut(line, " ")
		revs.WriteString(id + "\n")
	}
	to := filepath.Join(dir, fmt.Sprintf("commits-%020d", time.Now().UnixNano()))
	making := to + ".new"
	defer os.RemoveAll(making)
	if os.MkdirAll(making, 0o700) != nil {
		return false
	}
	file, err := os.OpenFile(filepath.Join(making, "pack"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return false
	}
	ctx, stop := context.WithTimeout(context.Background(), atMost)
	defer stop()
	run := gitIn(ctx, top, nil, "pack-objects", "--revs", "--stdout", "-q", "--threads=1")
	run.Stdin, run.Stdout = strings.NewReader(revs.String()), &upTo{file, together}
	err = run.Run()
	if closed := file.Close(); err != nil || closed != nil {
		return false
	}
	for name, text := range map[string]string{"refs": mine.String(), "stash": stash, "head": head, "count": count} {
		if os.WriteFile(filepath.Join(making, name), []byte(text), 0o600) != nil {
			return false
		}
	}
	if os.WriteFile(filepath.Join(making, "restore"), []byte(fmt.Sprintf(bringBack, quoted(top))), 0o700) != nil {
		return false
	}
	if remote {
		os.WriteFile(filepath.Join(making, "remote"), nil, 0o600)
	}
	for _, name := range []string{"config", "info/exclude"} {
		if text, err := read(filepath.Join(top, ".git", name)); err == nil {
			os.WriteFile(filepath.Join(making, filepath.Base(name)), text, 0o600)
		}
	}
	if os.Rename(making, to) != nil {
		return false
	}
	// The script for the files names this one too, and there is none yet when none was copied.
	if _, err := os.Lstat(filepath.Join(dir, "restore")); err != nil && os.MkdirAll(filepath.Join(dir, "files"), 0o700) == nil {
		info, err := os.Lstat(top)
		script(dir, top, err == nil && info.Mode()&fs.ModeSymlink != 0)
	}
	old, _ := filepath.Glob(filepath.Join(dir, "commits-*"))
	for _, one := range old {
		if one < to {
			os.RemoveAll(one)
		}
	}
	return true
}

// upTo writes no more than a number of bytes, and fails instead.
type upTo struct {
	file *os.File
	left int64
}

func (u *upTo) Write(text []byte) (int, error) {
	if u.left -= int64(len(text)); u.left < 0 {
		return 0, fs.ErrInvalid
	}
	return u.file.Write(text)
}

// bringBack is the way back. It takes nothing from the repository that is there now.
const bringBack = `#!/bin/sh
# Puts back the commits, branches and stashes beside this script. A branch that has gone on
# elsewhere since stays as it is, and the kept one gets a name of its own.
umask 077
kept=$(cd "$(dirname "$0")" && pwd) || exit 1
top=%s
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
export HOV_GUARD_GIT=off
new= bad=0
if [ ! -e "$top/.git/HEAD" ]; then
  if [ -e "$top/.git" ]; then mv "$top/.git" "$kept/replaced-$$" || exit 1; fi
  format=$(git config -f "$kept/config" extensions.objectformat)
  mkdir -p "$top" && git init -q ${format:+--object-format="$format"} "$top" || exit 1
  cp "$kept/config" "$top/.git/config" || exit 1
  git config -f "$top/.git/config" --unset extensions.refstorage # git init has made the usual one
  if [ -f "$kept/exclude" ]; then mkdir -p "$top/.git/info" && cp "$kept/exclude" "$top/.git/info/exclude"; fi
  new=1
fi
cd "$top" || exit 1
if [ -n "$new" ] && [ -f "$kept/remote" ] && ! git fetch -q --all --tags; then
  mv "$top/.git" "$kept/failed-$$"
  echo "The rest of the commits is on the remote, and it could not be reached. Run this again when it can." >&2
  exit 1
fi
if ! git index-pack --stdin <"$kept/pack" >/dev/null; then exit 1; fi
while read -r id ref; do
  have=$(git rev-parse -q --verify "$ref^{}" 2>/dev/null)
  if [ -z "$have" ]; then
    git update-ref "$ref" "$id" && echo "put back $ref" || bad=1
  elif ! git merge-base --is-ancestor "$id" "$have" 2>/dev/null; then
    other=$ref-kept-$(printf %%.7s "$id")
    git update-ref "$other" "$id" && echo "put back $ref as $other" || bad=1
  fi
done <"$kept/refs"
if [ -s "$kept/stash" ]; then
  there=$(git reflog show --format=%%H refs/stash -- 2>/dev/null)
  sed '1!G;h;$!d' "$kept/stash" >"$kept/stash.order"
  while read -r id note; do
    case $there in *"$id"*) continue ;; esac
    git stash store -m "$note" "$id" && echo "put back the stash $note" || bad=1
  done <"$kept/stash.order"
fi
if [ -n "$new" ]; then
  head=$(cat "$kept/head")
  case $head in
    refs/*) git symbolic-ref HEAD "$head" ;;
    *) git update-ref --no-deref HEAD "$head" ;;
  esac || bad=1
  # Files that Git has and that are not there. One that is there stays as it is.
  git read-tree HEAD && git ls-files -d -z | git checkout-index -q -z --stdin || bad=1
  echo "put back the repository in $top"
fi
exit $bad
`
