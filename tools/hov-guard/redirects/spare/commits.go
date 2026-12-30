package spare

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io/fs"
	"os/exec"
	"path"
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
//
// A file in .git has the name of the last pack. While it is there the repository is the same one,
// and commits that are gone from it were cleaned up by Git.

// Pack is the argument that makes this program do that and nothing else: <checkout> <folder>.
const Pack = "--commits"

const (
	atMost = time.Minute      // for one pack
	tooBig = 10 * time.Minute // until the next try, after one that was too large
	enough = 20 << 20         // for a pack that has more than what no remote has
)

var between = 3 * time.Second // two packs of one checkout

// tips is a mark of where the branches, also those of a remote, the tags and the stash are. It is
// empty when there is no repository here.
func tips(top string) string {
	in := filepath.Join(top, ".git")
	if _, err := os.Stat(filepath.Join(in, "HEAD")); err != nil {
		return ""
	}
	sum := sha256.New()
	for _, name := range []string{"HEAD", "packed-refs", "refs", "logs/refs/stash", "reftable"} {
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

func markIn(git string) string { return filepath.Join(git, "hov-guard", "pack") }

// marked gives the name of the pack that was last made of a repository.
func marked(git string) string {
	name, _ := os.ReadFile(markIn(git))
	return string(name)
}

func mark(git, name string) error {
	if err := os.MkdirAll(filepath.Dir(markIn(git)), 0o700); err != nil {
		return err
	}
	return os.WriteFile(markIn(git), []byte(name), 0o600)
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

// commits looks whether the repository is still the one it was, and sees to a new pack. It
// returns what to say when it is not. after says that the event's command has just run.
func (c *checkout) commits(ev Event, after bool) (said string) {
	if c.names != nil || c.throwaway() {
		return ""
	}
	git := filepath.Join(c.Top, ".git")
	info, err := os.Stat(git)
	if err == nil && !info.IsDir() || err != nil && !errors.Is(err, fs.ErrNotExist) {
		return "" // the repository is elsewhere: this is a worktree, or was made to be like one
	}
	now, last := tips(c.Top), lastPack(c.dir)
	if had := marked(git); last != "" && had != filepath.Base(last) {
		lost, sure := c.replaced(last, now == "")
		switch {
		case !sure && had != "":
			return "" // an older pack of the same one, most likely: the next hook looks again
		case !lost && now != "":
			if mark(git, filepath.Base(last)) != nil {
				return ""
			}
		default:
			said, last = c.gone(ev, after, last, now == ""), ""
		}
	}
	if now == "" || last != "" && packedAt(last) == now {
		return said
	}
	failed, err := os.Stat(noPack(c.dir))
	if err == nil {
		if at, _ := os.ReadFile(noPack(c.dir)); string(at) == now || len(at) == 0 && time.Since(failed.ModTime()) < tooBig {
			return said
		}
	}
	pack(c.Top, c.dir, last == "" && err != nil && said == "")
	return said
}

// noPack is a file that says where the branches were when no pack could be made. It is empty when
// one was too large.
func noPack(dir string) string { return filepath.Join(dir, "commits.failed") }

func packedAt(pack string) string {
	at, _ := os.ReadFile(filepath.Join(pack, "tips"))
	return string(at)
}

// replaced reports whether anything in a pack is not to be had in the repository that is there
// now: a branch or tag that none leads to, or a stash that is not in the list. A clone of a folder
// on the same disk has the objects of a stash, and nothing that leads to it.
func (c *checkout) replaced(last string, all bool) (lost, sure bool) {
	if all {
		return true, true
	}
	var ids strings.Builder
	for _, name := range []string{"refs", "head"} {
		list, err := os.ReadFile(filepath.Join(last, name))
		if err != nil {
			return true, false
		}
		for line := range strings.Lines(string(list)) {
			if id, _, _ := strings.Cut(strings.TrimSpace(line), " "); !strings.HasPrefix(id, "refs/") {
				ids.WriteString(id + "\n")
			}
		}
	}
	stash, err := os.ReadFile(filepath.Join(last, "stash"))
	if err != nil {
		return true, false
	}
	if len(stash) > 0 {
		there, _ := ask(c.Top, "", nil, "reflog", "show", "--format=%H", "refs/stash", "--")
		beside, err := ask(c.Top, "", nil, "for-each-ref", "--format=%(objectname)", "refs/hov-guard")
		if err != nil {
			return true, false
		}
		for line := range strings.Lines(string(stash)) {
			if id, _, _ := strings.Cut(strings.TrimSpace(line), " "); !strings.Contains(there+beside, id) {
				return true, true
			}
		}
	}
	if ids.Len() == 0 {
		return false, true
	}
	out, err := ask(c.Top, ids.String(), nil, "cat-file", "--batch-check=%(objecttype)")
	if err != nil || strings.Contains(out, " missing\n") {
		return true, err == nil
	}
	// What only a name of another remote leads to is gone with the next git fetch --prune.
	leads := []string{"--all"}
	was, _ := ask(c.Top, "", nil, "config", "-f", filepath.Join(last, "config"), "--get-regexp", `^remote\..*\.url$`)
	is, _ := ask(c.Top, "", nil, "config", "--get-regexp", `^remote\..*\.url$`)
	for line := range strings.Lines(is) {
		if _, url, _ := strings.Cut(line, " "); !strings.Contains(was, " "+url) {
			leads = []string{"--branches", "--tags", "--glob=refs/hov-guard"}
		}
	}
	out, err = ask(c.Top, ids.String(), nil, append([]string{"rev-list", "--objects", "--max-count=1", "--stdin", "--not"}, leads...)...)
	return err != nil || out != "", err == nil
}

// gone sets the pack of a repository aside that is not there any more, and says so unless the
// command moved it or was told to delete it.
func (c *checkout) gone(ev Event, after bool, last string, all bool) string {
	count, _ := os.ReadFile(filepath.Join(last, "count"))
	stash, _ := os.ReadFile(filepath.Join(last, "stash"))
	alone, _ := strconv.Atoi(strings.TrimSpace(string(count)))
	stashes := bytes.Count(stash, []byte("\n"))
	took, ran, named := c.whose(ev, ".git/HEAD", after)
	moved, maybe := c.elsewhere(took, ran, filepath.Base(last))
	quiet := alone == 0 && stashes == 0 || // a remote has all of it
		moved || strings.Contains(took.Command, "HOV_GUARD_REMOVE")
	dir := filepath.Join(c.dir, "taken", fmt.Sprintf("%s-%d-commits", time.Now().Format("20060102-150405.000"), os.Getpid()))
	if quiet {
		dir += "-quiet"
	}
	if os.MkdirAll(filepath.Dir(dir), 0o700) != nil || os.Rename(last, dir) != nil {
		return "" // another hook was first
	}
	now := time.Now()
	os.Chtimes(dir, now, now) // two weeks from here
	if quiet {
		return ""
	}
	var had []string
	if alone > 0 {
		had = append(had, plural(alone, "commit"))
	}
	if stashes > 0 {
		had = append(had, plural(stashes, "stash"))
	}
	what := "is another one now, without what no remote had of the last"
	if all && maybe {
		what = "was moved or is gone, and with it what no remote has"
	} else if all {
		what = "is gone, and with it what no remote has"
	}
	doubt := ""
	if !named {
		doubt = " No command names it, so another chat, a program or a person may have done this on purpose: put it back only if your command did it, or if it was not meant."
	}
	return fmt.Sprintf("hov-guard: the Git repository in %s %s: %s. It is kept for two weeks.%s To get it back: sh %s", c.Top, what, strings.Join(had, " and "), doubt, quoted(filepath.Join(dir, "restore")))
}

// elsewhere reports whether a repository was moved: it is beside where it was or in a place the
// command names, or the command moves it to a place that it works out. maybe is for a command that
// works out what it moves.
func (c *checkout) elsewhere(ev Event, ran bool, name string) (moved, maybe bool) {
	look := []string{filepath.Dir(c.Top)}
	if ran {
		if thrownAway(parts(ev.Command), filepath.Join(c.Top, ".git"), append([]string{ev.Cwd, c.Top}, c.spots(ev).in...)) {
			return false, false
		}
		in := append([]string{ev.Cwd, c.Top}, c.spots(ev).in...)
		for _, one := range parts(ev.Command) {
			if len(one.words) < 3 || filepath.Base(one.words[0]) != "mv" || !one.expands() {
				continue
			}
			for _, from := range one.words[1 : len(one.words)-1] {
				if from == "" {
					maybe = true
				} else if !strings.HasPrefix(from, "-") && slices.ContainsFunc(in, func(dir string) bool {
					if filepath.IsAbs(from) {
						dir = "/"
					}
					return under(filepath.Join(c.Top, ".git"), filepath.Join(dir, from))
				}) {
					return true, false
				}
			}
		}
		for _, word := range words(ev.Command) {
			for _, dir := range in {
				if filepath.IsAbs(word) {
					dir = "/"
				}
				look = append(look, filepath.Join(dir, word))
			}
		}
	}
	left, seen := 2000, map[string]bool{}
	for _, dir := range look {
		if seen[dir] {
			continue
		}
		seen[dir] = true
		entries, err := os.ReadDir(dir)
		if err != nil {
			continue
		}
		if marked(dir) == name || marked(filepath.Join(dir, ".git")) == name {
			return true, false
		}
		for _, entry := range entries {
			if left--; left < 0 {
				return false, true
			}
			if entry.IsDir() && (marked(filepath.Join(dir, entry.Name())) == name || marked(filepath.Join(dir, entry.Name(), ".git")) == name) {
				return true, false
			}
		}
	}
	return false, maybe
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
	time.AfterFunc(10*atMost, func() { os.Exit(1) })
	repack(top, dir)
}

// repack makes packs until there is one of what is there. A second process finds the lock taken
// and leaves: the first one looks again after it has let go.
func repack(top, dir string) {
	for range 20 {
		free := lock(filepath.Join(dir, "commits.lock"), 0)
		if free == nil {
			return
		}
		last := lastPack(dir)
		if made, err := os.Stat(last); last != "" && err == nil {
			time.Sleep(between - time.Since(made.ModTime()))
		}
		ok := packed(top, dir, last)
		free()
		if !ok || tips(top) == packedAt(lastPack(dir)) {
			return
		}
	}
}

// packed makes one pack. The one before it goes only when the repository is still the same.
func packed(top, dir, last string) (ok bool) {
	git := filepath.Join(top, ".git")
	at, same := tips(top), func() bool { return last == "" || marked(git) == filepath.Base(last) }
	if at == "" || !same() || room(filepath.Dir(dir), 0) != nil {
		return false
	}
	why := at
	defer func() {
		if ok {
			os.Remove(noPack(dir))
		} else {
			os.WriteFile(noPack(dir), []byte(why), 0o600)
		}
	}()
	all, err := ask(top, "", nil, "for-each-ref", "--format=%(objectname) %(refname)")
	if err != nil {
		return false
	}
	// A branch can be gone from the remote while this repository still has the name. What was on
	// it is packed too, unless that is a lot, and only the remote's main branch is taken to stay.
	var mine, want, stays, others strings.Builder
	for line := range strings.Lines(all) {
		id, name, _ := strings.Cut(strings.TrimSpace(line), " ")
		if on, ok := strings.CutPrefix(name, "refs/remotes/"); ok {
			others.WriteString("^" + id + "\n")
			if _, on, _ = strings.Cut(on, "/"); slices.Contains([]string{"HEAD", "main", "master", "trunk", "develop"}, on) {
				stays.WriteString("^" + id + "\n")
			}
		} else if name != "refs/stash" {
			mine.WriteString(line)
			want.WriteString(id + "\n")
		}
	}
	head, err := ask(top, "", nil, "symbolic-ref", "-q", "HEAD")
	if err != nil { // it is at a commit, not on a branch
		if head, err = ask(top, "", nil, "rev-parse", "--verify", "-q", "HEAD"); err != nil {
			return false
		}
		want.WriteString(head)
	}
	count, err := ask(top, want.String()+others.String(), nil, "rev-list", "--exclude-promisor-objects", "--count", "--stdin")
	if err != nil {
		return false
	}
	stash, _ := ask(top, "", nil, "reflog", "show", "--format=%H %gs", "refs/stash", "--")
	for line := range strings.Lines(stash) {
		id, _, _ := strings.Cut(line, " ")
		want.WriteString(strings.TrimSpace(id) + "\n")
	}
	half, _ := filepath.Glob(filepath.Join(dir, "commits-*.new")) // of a process that was stopped
	for _, one := range half {
		os.RemoveAll(one)
	}
	name := fmt.Sprintf("commits-%020d", time.Now().UnixNano())
	to := filepath.Join(dir, name)
	making := to + ".new"
	defer os.RemoveAll(making)
	if os.MkdirAll(making, 0o700) != nil {
		return false
	}
	if !packInto(top, making, want.String()+stays.String(), enough) && !packInto(top, making, want.String()+others.String(), together) {
		why = ""
		return false
	}
	for name, text := range map[string]string{"refs": mine.String(), "stash": stash, "head": head, "count": count, "tips": at} {
		if os.WriteFile(filepath.Join(making, name), []byte(text), 0o600) != nil {
			return false
		}
	}
	if os.WriteFile(filepath.Join(making, "restore"), []byte(fmt.Sprintf(bringBack, quoted(top))), 0o700) != nil {
		return false
	}
	for _, name := range []string{"config", "info/exclude"} {
		if text, err := read(filepath.Join(git, name)); err == nil {
			os.WriteFile(filepath.Join(making, path.Base(name)), text, 0o600)
		}
	}
	if !same() || os.Rename(making, to) != nil || mark(git, name) != nil {
		return false
	}
	// The script for the files names this one too, and there is none yet when none was copied.
	if _, err := os.Lstat(filepath.Join(dir, "restore")); err != nil && os.MkdirAll(filepath.Join(dir, "files"), 0o700) == nil {
		info, err := os.Lstat(top)
		script(dir, top, err == nil && info.Mode()&fs.ModeSymlink != 0)
	}
	if last != "" {
		os.RemoveAll(last)
	}
	return true
}

// packInto writes the pack, unless it gets too large.
func packInto(top, dir, revs string, most int64) bool {
	os.Remove(filepath.Join(dir, "pack")) // of the first try
	file, err := os.OpenFile(filepath.Join(dir, "pack"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		return false
	}
	ctx, stop := context.WithTimeout(context.Background(), atMost)
	defer stop()
	run := gitIn(ctx, top, nil, "pack-objects", "--revs", "--stdout", "-q", "--threads=1", "--exclude-promisor-objects")
	run.Stdin, run.Stdout = strings.NewReader(revs), &upTo{file, most}
	err = run.Run()
	return errors.Join(err, file.Close()) == nil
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

// bringBack is the way back. It only adds to a repository that is there. A new one is put
// together beside its place, and moved there when all of it is right.
const bringBack = `#!/bin/sh
# Puts back the commits, branches, tags and stashes beside this script. It changes no branch, no
# file and no stash that is there: what has gone on since stays, and the kept one gets a name of
# its own. It can be run again.
kept=$(cd "$(dirname "$0")" && pwd) || exit 1
top=%s
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_NAMESPACE
export HOV_GUARD_GIT=off GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=include.path GIT_CONFIG_VALUE_0=/dev/null
export GIT_CONFIG_KEY_1=core.hooksPath GIT_CONFIG_VALUE_1=/dev/null GIT_CONFIG_KEY_2=core.fsmonitor GIT_CONFIG_VALUE_2=false
at=$top/.git new= bad=0 away=
if [ -f "$at" ]; then
  echo "Nothing was changed: $at is a file that leads to a repository elsewhere." >&2
  exit 1
fi
if [ ! -e "$at/HEAD" ]; then
  new=1 at=$top/.git.coming-back
  mkdir -p "$top" || exit 1
  if [ -e "$at" ]; then mv "$at" "$kept/unfinished-$$" || exit 1; fi
  format=$(git config -f "$kept/config" extensions.objectformat)
  git init -q --bare ${format:+--object-format="$format"} "$at" && cp "$kept/config" "$at/config" || exit 1
  git config -f "$at/config" --unset extensions.refstorage # git init has made the usual one
  if [ -f "$kept/exclude" ]; then mkdir -p "$at/info" && cp "$kept/exclude" "$at/info/exclude"; fi
fi
cd "$top" || exit 1
export GIT_DIR="$at"
if [ -n "$new" ]; then
  for remote in $(git remote); do
    git fetch -q --tags -- "$remote" || away="$away $remote" # a name can look like an option
  done
fi
git index-pack --stdin <"$kept/pack" >/dev/null || exit 1
head=$(cat "$kept/head")
whole() { git rev-list --objects --quiet "$1" --not --remotes >/dev/null 2>&1; }
short() { echo "$1" | cut -c 1-7; }
all() {
  cut -d ' ' -f 1 "$kept/refs" "$kept/stash"
  case $head in refs/*) ;; *) echo "$head" ;; esac
}
gaps() { all | while read -r id; do whole "$id" || echo "$id"; done; }
if [ -z "$new" ] && [ -n "$(gaps)" ]; then # this repository has less than the last one had
  deep=
  if [ "$(git rev-parse --is-shallow-repository)" = true ]; then deep=--unshallow; fi
  for remote in $(git config -f "$kept/config" --name-only --get-regexp '^remote\..*\.url$' | sed 's/^remote\.//; s/\.url$//'); do
    # An address can need the settings that it was used with, such as url.<base>.insteadOf.
    url=$(git config -f "$kept/config" "remote.$remote.url")
    GIT_CONFIG_VALUE_0=$kept/config git fetch -q $deep --no-tags -- "$url" "+refs/heads/*:refs/hov-guard/remote/$remote/*" || away="$away $remote"
    deep=
  done
fi
if [ -n "$new" ] && [ -n "$away" ] && [ -n "$(gaps)" ]; then
  mv "$at" "$kept/unfinished-$$"
  echo "Nothing was changed: some of the history is on a remote that could not be reached:$away. Run this again when it can." >&2
  exit 1
fi
why="the remotes do not have the history below it any more"
if [ -n "$away" ]; then why="some of its history is on a remote that could not be reached:$away. Run this again when it can"; fi
born=1
git rev-parse -q --verify HEAD >/dev/null || born=
name() { # <commit> <name>
  if ! whole "$1"; then
    echo "not put back: $2. $why" >&2
    bad=1
    return
  fi
  for as in "$2" "$2-kept-$(short "$1")" "refs/heads/kept-$(short "$1")"; do
    # What is staged for the first commit of a new branch is not to land on this one.
    if [ -z "$new$born" ] && [ "$as" = "$(git symbolic-ref -q HEAD)" ] && [ -n "$(git ls-files | head -n 1)" ]; then continue; fi
    have=$(git rev-parse -q --verify "$as" 2>/dev/null)
    if [ "$have" = "$1" ]; then return 0; fi
    if [ -n "$have" ]; then
      if git merge-base --is-ancestor "$1" "$have" 2>/dev/null; then return 0; fi
    elif git update-ref "$as" "$1" "" 2>/dev/null; then
      echo "put back $as"
      return 0
    fi
  done
  echo "not put back: $2, $1" >&2
  bad=1
}
while read -r id ref; do name "$id" "$ref"; done <"$kept/refs"
case $head in
  refs/*) ;;
  *) if [ -z "$new" ] && [ -z "$(git for-each-ref --contains "$head" refs/heads refs/tags refs/remotes 2>/dev/null)" ]; then name "$head" "refs/heads/kept-$(short "$head")"; fi ;;
esac
if [ -z "$new$born" ] && git rev-parse -q --verify HEAD >/dev/null; then git read-tree HEAD || bad=1; fi
there=$(git reflog show --format=%%H refs/stash -- 2>/dev/null)
sed '1!G;h;$!d' "$kept/stash" >"$kept/stash.order"
while read -r id note; do
  case $there in *"$id"*) continue ;; esac
  if ! whole "$id"; then
    echo "not put back: the stash $note. $why" >&2
    bad=1
  elif [ -z "$there" ]; then
    git stash store -m "$note" "$id" && echo "put back the stash $note" || bad=1
  elif ! git rev-parse -q --verify "refs/hov-guard/stash-$(short "$id")" >/dev/null; then
    # git stash pop is to take the newest one, as before
    git update-ref "refs/hov-guard/stash-$(short "$id")" "$id" "" && echo "put back a stash beside those that are there: $note. To use it: git stash apply $id" || bad=1
  fi
done <"$kept/stash.order"
git for-each-ref --format='delete %%(refname)' refs/hov-guard/remote | git update-ref --stdin
if [ -n "$new" ]; then
  case $head in
    refs/*) git symbolic-ref HEAD "$head" ;;
    *) git update-ref --no-deref HEAD "$head" ;;
  esac || bad=1
  if git rev-parse -q --verify HEAD >/dev/null; then git read-tree HEAD || bad=1; fi
  mkdir -p "$at/hov-guard" && : >"$at/hov-guard/unfinished" || exit 1
  if [ -e "$top/.git/HEAD" ] || [ -f "$top/.git" ]; then
    mv "$at" "$kept/unfinished-$$"
    echo "None of that is in place: somebody made a new repository in $top meanwhile, and it was left alone. Run this again to add to that one." >&2
    exit 1
  fi
  if [ -e "$top/.git" ]; then mv "$top/.git" "$kept/replaced-$$" || exit 1; fi
  mv "$at" "$top/.git" || exit 1
  GIT_DIR=$top/.git
fi
if [ -e "$GIT_DIR/hov-guard/unfinished" ]; then
  # Files that Git has and that are not there. One that is there stays as it is.
  if git ls-files -d -z | git checkout-index -q -z --stdin; then rm -f "$GIT_DIR/hov-guard/unfinished"; else bad=1; fi
  echo "put back the repository in $top"
fi
exit $bad
`
