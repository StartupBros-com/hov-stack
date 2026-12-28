package git

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os/exec"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/standin"
)

// A loss is what a call would erase that nothing here can bring back: no commit, no
// reflog, no work copy.
type loss struct {
	reason string // for the record
	path   string // the checkout or repository it is about, "" for a remote
	what   string // one sentence
	safe   string // what to do instead
	way    string // how to go ahead all the same, "" for a call that has no override

	// A call git turns down by itself loses nothing: these are its own words and exit code.
	words []byte
	code  int
}

// checking is how long git may take to say what a call would erase. The calls asked
// about are slow themselves, and one that cannot be judged is refused.
var checking = 2 * time.Minute

// erases asks git what a call would erase for good. files says that the call also takes
// ignored files a work copy can hold, so it may only go ahead once one has been made.
// Every call it asks about is one of the few that destroy what the other losses are
// recovered from, so a check that fails refuses the call; for all other calls it
// returns at once.
func (c call) erases() (lost *loss, files bool) {
	defer func() {
		if fault := recover(); fault != nil {
			lost = unknown(fmt.Errorf("%v", fault))
		}
	}()
	if len(c.rest) > 0 && (c.rest[0] == "--help" || len(c.rest) == 1 && c.rest[0] == "-h") {
		return nil, false
	}
	if lost := c.others(); lost != nil {
		return lost, false
	}
	switch c.command {
	case "clean":
		return c.cleaned()
	case "prune":
		when, given := value(c.rest, "--expire", true)
		if !options(c.rest, "").dry && (!given || now(when)) {
			return c.unreachable(), false
		}
	case "gc":
		expiry := c.expiries()
		when, given := value(c.rest, "--prune", false)
		if now(when) || !given && !options(c.rest, "").has("--no-prune") && now(expiry["gc.pruneexpire"]) {
			if lost := c.unreachable(); lost != nil {
				return lost, false
			}
		}
		if expiry.reflog(nil) {
			return c.unlogged(), false
		}
	case "reflog":
		if len(c.rest) == 0 || c.rest[0] != "expire" || options(c.rest[1:], "").dry {
			break
		}
		// --expire is the start of --expire-unreachable, and either one will do.
		if when, _ := value(c.rest[1:], "--expire-unreachable", true); now(when) || c.expiries().reflog(c.rest[1:]) {
			return c.unlogged(), false
		}
	case "push":
		o := options(c.rest, pushTaking, pushValued...)
		if o.dry {
			return nil, false
		}
		refs, mirror := c.refspecs(o)
		if lost := c.pushed(o, refs, mirror); lost != nil {
			return lost, false
		}
		return c.removes(o, refs, mirror), false
	}
	return nil, false
}

// The options of a push whose value is the next word.
const pushTaking = "o"

var pushValued = []string{"--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules"}

// Forces reports a push that can take commits or branches from a remote, by its words alone:
// what it would take, only the git in front of the real one asks.
func Forces(args []string) bool {
	c := read(args)
	if c.command != "push" {
		return false
	}
	o := options(c.rest, pushTaking, pushValued...)
	return !o.dry && (o.short['f'] || o.short['d'] || o.has("--force") || o.has("--delete") || o.has("--mirror") || o.has("--prune") ||
		slices.ContainsFunc(o.operands[min(1, len(o.operands)):], func(ref string) bool { return strings.HasPrefix(ref, "+") || len(ref) > 1 && ref[0] == ':' }))
}

// others is the work a call would take that is in a submodule, or in another repository or
// worktree inside the one it removes. A clean looks for these itself.
func (c call) others() *loss {
	at, list := call{global: c.global}, ""
	o := options(c.rest, "")
	var paths []string // what the call names, when it is about no more than that
	untracked := false // whether it removes folders whole; else a new file in a submodule stays
	switch c.command {
	case "worktree":
		loses, _, tree := c.discards()
		if !loses {
			return nil
		}
		untracked = o.forced > 0 // else git does not remove one that has any
		list, _ = at.git("", "worktree", "list", "--porcelain")
		at.global = append(at.global[:len(at.global):len(at.global)], "-C", worktree(list, tree))
	case "rm":
		if loses, _, _ := c.discards(); !loses {
			return nil
		}
		untracked, paths = true, o.operands
	case "submodule":
		o = options(c.rest, "j", "--jobs", "--depth", "--filter", "--reference")
		if len(o.operands) == 0 || o.forced == 0 || o.operands[0] != "update" && o.operands[0] != "deinit" {
			return nil
		}
		untracked, paths = o.operands[0] == "deinit", o.operands[1:]
	case "reset", "checkout", "switch", "restore", "read-tree":
		if loses, _, _ := c.discards(); !loses || o.has("--no-recurse-submodules") {
			return nil
		}
		if !o.has("--recurse-submodules") {
			if on, _ := c.git("", "config", "--type=bool", "--get", "submodule.recurse"); on != "true" {
				return nil
			}
		}
		if c.command == "restore" {
			paths = options(c.rest, "sU", "--source").operands
		} else if i := slices.Index(c.rest, "--"); i >= 0 {
			paths = c.rest[i+1:]
		}
	default:
		return nil
	}
	top, err := at.git("", "rev-parse", "--show-toplevel")
	if err != nil && !said(err) {
		return unknown(err)
	}
	if err != nil || top == "" || temporary(top) {
		return nil
	}
	var found []string
	for _, line := range strings.Split(list, "\n") {
		if path, ok := strings.CutPrefix(line, "worktree "+top+"/"); ok && exists(filepath.Join(top, path)) {
			found = append(found, path+"/")
		}
	}
	if c.command != "worktree" || untracked {
		args := []string{"--porcelain=v2", "-z", "--untracked-files=all", "--ignore-submodules=none", "--"}
		out, err := at.git("", "status", append(args, paths...)...)
		if err != nil {
			return unknown(err)
		}
		for _, entry := range strings.Split(out, "\x00") {
			path, ok := strings.CutPrefix(entry, "? ")
			if ok && c.command == "worktree" && strings.HasSuffix(path, "/") {
				found = append(found, path)
			} else if part := strings.SplitN(entry, " ", 9); len(part) == 9 && part[0] == "1" && part[2][0] == 'S' &&
				(part[2][2] == 'M' || untracked && part[2] != "S...") {
				found = append(found, part[8]) // 1 .M S.M. <three modes> <two hashes> <path>
			}
		}
	}
	if len(found) == 0 {
		return nil
	}
	slices.Sort(found)
	return apart(top, slices.Compact(found)) // a worktree is in both lists
}

func apart(top string, found []string) *loss {
	return &loss{reason: "nested", path: top,
		what: fmt.Sprintf("It would also take what is in %s: a repository, worktree or submodule of its own, whose changes and commits no copy of this checkout holds.", sample(found)),
		safe: "Commit and push what is in there, or move it out of the way, first.",
		way:  "Look at what is in there first, also when you were told it can go. If it really can go, set " + switchVar + "=off on the command."}
}

// now reports an expiry that spares nothing. Git reads "0" as this moment.
func now(when string) bool {
	when = strings.ToLower(when)
	return when == "now" || when == "all" || when == "0"
}

// value returns what a long option was given: the last value that spares nothing if
// there is one, else the last. separate says the value may be the next word.
func value(args []string, name string, separate bool) (when string, given bool) {
	for i, arg := range args {
		if arg == "--" {
			break
		}
		word, v, joined := strings.Cut(arg, "=")
		if len(word) < 3 || !strings.HasPrefix(name, word) {
			continue
		}
		if !joined && separate && i+1 < len(args) {
			v = args[i+1]
		}
		if given = true; !now(when) {
			when = v
		}
	}
	return when, given
}

type expiries map[string]string

// expiries are the ages set for this call, by -c or in a settings file.
func (c call) expiries() expiries {
	found := expiries{}
	out, _ := c.git("", "config", "--get-regexp", `^gc\..*expire`)
	for _, line := range strings.Split(out, "\n") {
		key, when, _ := strings.Cut(line, " ")
		found[key] = when
	}
	return found
}

// reflog reports a reflog age that spares nothing, for all refs or for some. args are the
// words of a `git reflog expire`: an age given there is used instead of its setting.
func (e expiries) reflog(args []string) bool {
	given := map[string]bool{}
	for _, arg := range args {
		word, _, _ := strings.Cut(arg, "=")
		if word == "--expire" {
			given["reflogexpire"] = true
		} else if len(word) > len("--expire") && strings.HasPrefix("--expire-unreachable", word) {
			given["reflogexpireunreachable"] = true
		}
	}
	for key, when := range e {
		if age := key[strings.LastIndex(key, ".")+1:]; now(when) && strings.HasPrefix(age, "reflogexpire") && !given[age] {
			return true
		}
	}
	return false
}

// repository is the folder that holds the history this call works on, or nothing when
// there is none, or it is in a temporary folder.
func (c call) repository() string {
	dir, err := c.git("", "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil && !said(err) {
		panic(err)
	}
	if err != nil || temporary(dir) {
		return ""
	}
	return dir
}

func temporary(path string) bool { return everywhere == "" && keep.Here().Temporary(path) }

// unreachable is what a prune of every age deletes: the objects no branch, tag, reflog
// or index leads to.
func (c call) unreachable() *loss {
	dir := c.repository()
	if dir == "" {
		return nil
	}
	out, err := c.git("", "fsck", "--connectivity-only", "--unreachable", "--no-progress")
	count := map[string]int{}
	var commits strings.Builder
	for _, line := range strings.Split(out, "\n") {
		if words := strings.Fields(line); len(words) == 3 && words[0] == "unreachable" {
			count[words[1]]++
			if words[1] == "commit" {
				commits.WriteString(words[2] + "\n")
			}
		}
	}
	lost := &loss{reason: "prune", path: dir, safe: "Plain `git gc` keeps what is newer than two weeks, and `git prune -n` lists what would go."}
	switch {
	case count["commit"] > 0:
		newest, _ := c.git(commits.String(), "rev-list", "-3", "--no-walk", "--stdin", "--no-commit-header", "--format=%h %s") // -3 undoes a --no-walk before it
		lost.what = fmt.Sprintf("It would delete %s that nothing else holds, which is where a dropped stash, an amended commit or a deleted branch is got back from. The newest: %s.",
			number(count["commit"], "commit"), strings.Join(strings.Split(newest, "\n"), "; "))
	case count["blob"]+count["tree"]+count["tag"] > 0:
		lost.what = fmt.Sprintf("It would delete %s that nothing else holds, which is where a staged and then overwritten file is got back from.",
			number(count["blob"]+count["tree"]+count["tag"], "saved object"))
	case err != nil:
		return unknown(err)
	default:
		return nil
	}
	return lost
}

// unlogged is what emptying the reflog gives up: the commits only a reflog leads to,
// every stash but the newest among them.
func (c call) unlogged() *loss {
	dir := c.repository()
	if dir == "" {
		return nil
	}
	out, err := c.git("", "log", "--format=%h %s", "--reflog", "--not", "--all")
	if err != nil {
		return unknown(err)
	}
	if out == "" {
		return nil
	}
	commits := strings.Split(out, "\n")
	return &loss{reason: "reflog", path: dir,
		what: fmt.Sprintf("It would forget %s that only the reflog leads to: work from before a reset, an amend or a rebase, and every stash but the newest. The newest: %s.",
			number(len(commits), "commit"), strings.Join(commits[:min(3, len(commits))], "; ")),
		safe: "Leave the reflog alone: git drops old entries on its own schedule."}
}

// pushed is what a push that makes the remote match this clone takes from it.
func (c call) pushed(o parsed, refs []string, mirror bool) *loss {
	forced := o.short['f'] || o.has("--force") || o.short['d'] || o.has("--delete") ||
		slices.ContainsFunc(refs, func(ref string) bool { return strings.HasPrefix(ref, "+") || len(ref) > 1 && ref[0] == ':' })
	whole := mirror || o.has("--prune")
	if !whole && !forced {
		return nil
	}
	// Without this, a partial clone fetches a commit it lacks when git compares the two, and
	// so would seem to have had it.
	c.env = append(c.env[:len(c.env):len(c.env)], "GIT_NO_LAZY_FETCH=1")
	out, err := c.git("", "push", dry(c.rest, "--porcelain", "--no-verify")...)
	var gone, over []string
	skip, answered := false, false
	var sent string // where the push goes, less any password
	for _, line := range strings.Split(out, "\n") {
		if to, ok := strings.CutPrefix(line, "To "); ok {
			sent, to = to, strings.TrimPrefix(to, "file://")
			answered, skip = true, filepath.IsAbs(to) && temporary(to)
			continue
		}
		fields := strings.Split(line, "\t")
		if skip || len(fields) < 2 {
			continue
		}
		_, ref, _ := strings.Cut(fields[1], ":")
		switch {
		case fields[0] == "-":
			gone = append(gone, ref)
		case fields[0] == "+" && (mirror || !whole):
			over = append(over, ref)
		}
	}
	if err != nil && !answered {
		var exit *exec.ExitError
		if errors.As(err, &exit) && exit.Exited() {
			return &loss{words: exit.Stderr, code: exit.ExitCode()}
		}
		return unknown(err)
	}
	if len(gone)+len(over) == 0 {
		return nil
	}
	if !whole {
		return c.replaced(c.remote(o), sent, gone, over)
	}
	var parts []string
	if len(gone) > 0 {
		parts = append(parts, fmt.Sprintf("delete %d branches or tags there that this clone does not have (%s)", len(gone), sample(gone)))
	}
	if len(over) > 0 {
		parts = append(parts, fmt.Sprintf("overwrite %d that have moved on without it (%s)", len(over), sample(over)))
	}
	return &loss{reason: "push",
		what: "It would make the remote match this clone: " + strings.Join(parts, ", and ") + ". Other people's and other agents' work can be among them.",
		safe: "Use `git push <remote> <branch>` for the branch you mean."}
}

// refspecs are what a push was told to send, or else what the settings say, and whether it
// makes the remote a mirror: a clone made with --mirror does so without being told to.
func (c call) refspecs(o parsed) (refs []string, mirror bool) {
	refs = o.operands[min(1, len(o.operands)):]
	if o.has("--mirror") {
		return refs, true
	}
	mirrors, usual, matching := map[string]string{}, map[string][]string{}, false // of mirror, the last value counts
	out, _ := c.git("", "config", "--get-regexp", `^(push\.default|remote\..*\.(mirror|push))$`)
	for _, line := range strings.Split(out, "\n") {
		key, set, ok := strings.Cut(line, " ")
		name := strings.TrimPrefix(key, "remote.")
		if key == "push.default" {
			matching = set == "matching"
		} else if remote, is := strings.CutSuffix(name, ".push"); is {
			usual[remote] = append(usual[remote], set)
		} else if remote, is := strings.CutSuffix(name, ".mirror"); is {
			if mirrors[remote] = strings.ToLower(set); !ok {
				mirrors[remote] = "true"
			}
		}
	}
	if len(mirrors)+len(usual) > 0 {
		remote := c.remote(o)
		mirror = !slices.Contains([]string{"", "false", "no", "off", "0"}, mirrors[remote])
		if len(refs) == 0 && !o.has("--tags") {
			refs = usual[remote]
		}
	}
	if len(refs) == 0 && matching && !o.has("--tags") {
		refs = []string{":"}
	}
	return refs, mirror
}

// password is the part of an address that git leaves out when it prints one.
var password = regexp.MustCompile(`^([a-z+]+://)[^/@]*@`)

// replaced is what a forced push takes from the branches or tags of a remote that it deletes
// (gone) or writes over: nothing that cannot be put back, where this clone holds the commits
// they are at. For one that is deleted, it gets them. Writing over a branch that has work
// this clone never saw is a mistake even so.
func (c call) replaced(remote, sent string, gone, over []string) *loss {
	refs := append(gone, over...)
	// A push goes to every push URL of a remote. A URL given in place of a name can still be
	// one that a setting rewrites.
	urls, err := c.git("", "remote", "get-url", "--push", "--all", remote)
	if err != nil {
		if urls = remote; password.ReplaceAllString(remote, "$1") != sent {
			urls = sent
		}
	}
	var back, unheld []string
	list := strings.Split(urls, "\n")
	for _, url := range list {
		if path := strings.TrimPrefix(url, "file://"); filepath.IsAbs(path) && temporary(path) {
			continue
		}
		out, err := c.git("", "ls-remote", append([]string{url}, refs...)...)
		if err != nil {
			return unknown(err)
		}
		to := remote
		if len(list) > 1 {
			to = quoted(url)
		}
		for _, line := range strings.Split(out, "\n") {
			commit, ref, ok := strings.Cut(line, "\t")
			if !ok || !slices.Contains(refs, ref) {
				continue
			}
			short := strings.TrimPrefix(strings.TrimPrefix(ref, "refs/heads/"), "refs/tags/")
			_, err := c.git("", "cat-file", "-e", commit)
			if err != nil && slices.Contains(gone, ref) {
				_, err = c.git("", "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", url, ref)
			}
			if err != nil {
				unheld = append(unheld, short)
			} else {
				back = append(back, fmt.Sprintf("%s was at %.12s; to put it back: git push --force %s %.12s:%s", short, commit, to, commit, ref))
			}
		}
	}
	if len(unheld) > 0 {
		return &loss{reason: "push",
			what: fmt.Sprintf("On %s, %s has commits that this clone does not hold, so nothing here could put them back. They can be another person's or another agent's work.", remote, sample(unheld)),
			safe: fmt.Sprintf("Run `git fetch %s %s` and look at `git log HEAD..FETCH_HEAD` first.", remote, unheld[0]),
			way:  "Once this clone holds them, the same push goes through."}
	}
	if len(back) > 0 {
		fmt.Fprintf(os.Stderr, "hov-guard: on %s, %s\n", remote, strings.Join(back, "\nhov-guard: "))
	}
	return nil
}

// remote is the name of the remote a push goes to.
func (c call) remote(o parsed) string {
	if len(o.operands) > 0 {
		return o.operands[0]
	}
	if name, given := value(c.rest, "--repo", true); given {
		return name
	}
	branch, _ := c.git("", "symbolic-ref", "-q", "--short", "HEAD")
	for _, key := range []string{"branch." + branch + ".pushRemote", "remote.pushDefault", "branch." + branch + ".remote"} {
		if name, _ := c.git("", "config", "--get", key); name != "" {
			return name
		}
	}
	if names, _ := c.git("", "remote"); names != "" && !strings.Contains(names, "\n") {
		return names
	}
	return "origin"
}

// Folders and files a build, an install or a test run makes again. scripts/lib/
// wt-preserve.sh keeps a shorter list for closing a worktree nobody is asked about.
var remade = words(`node_modules __pycache__ .pytest_cache .mypy_cache .ruff_cache .turbo .next .astro .vite .velite
	.svelte-kit .nuxt .parcel-cache .eslintcache dist build target coverage .coverage htmlcov .tox .venv venv next-env.d.ts .DS_Store`)

func rebuilt(path string) bool {
	for _, part := range strings.Split(path, "/") {
		if remade[part] || strings.HasSuffix(part, ".egg-info") {
			return true
		}
	}
	return strings.HasSuffix(path, ".pyc") || strings.HasSuffix(path, ".tsbuildinfo")
}

// What scripts/work-copies.py leaves out of a copy: larger files, and ignored files
// after the first thousand. It leaves out what is in an ignored folder too.
const (
	largest = 5 << 20
	most    = 1000
)

// cleaned is what `git clean -x` or -X takes that git ignores, no build makes again and
// no work copy holds. files reports ignored files that a copy does hold, once made.
func (c call) cleaned() (lost *loss, files bool) {
	o := options(c.rest, "e", "--exclude")
	if !o.short['x'] && !o.short['X'] && o.forced < 2 || o.dry {
		return nil, false
	}
	at, err := c.git("", "rev-parse", "--show-toplevel", "--show-prefix")
	if err != nil && !said(err) {
		return unknown(err), false
	}
	top, inside, _ := strings.Cut(at, "\n")
	if err != nil || top == "" || temporary(top) {
		return nil, false
	}
	listed, err := c.git("", "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching")
	if err != nil {
		return unknown(err), false
	}
	ignored := map[string]bool{} // whether a copy has room for each
	count := 0                   // the copier counts rebuilt files too, in the order git lists them
	var nested []string          // repositories of their own
	for _, entry := range strings.Split(listed, "\x00") {
		if path, ok := strings.CutPrefix(entry, "?? "); ok && strings.HasSuffix(path, "/") {
			nested = append(nested, strings.TrimSuffix(path, "/"))
		}
		path, ok := strings.CutPrefix(entry, "!! ")
		if !ok {
			continue
		}
		folder, isFolder := strings.CutSuffix(path, "/")
		if !isFolder {
			count++
		}
		ignored[folder] = !isFolder && count <= most
	}
	// `git clean -xdf node_modules .cache` names the ignored folders it means. A shell's *
	// names the ones git tracks as well, and git reads a pattern itself, so neither counts.
	named := map[string]bool{}
	for _, word := range o.operands {
		path := filepath.Join(inside, word)
		if filepath.IsAbs(word) {
			path, _ = filepath.Rel(top, word)
		}
		_, err := os.Lstat(filepath.Join(top, path))
		if base := filepath.Base(filepath.Clean(word)); strings.HasPrefix(word, ":") || strings.ContainsAny(word, `*?[\`) ||
			base == "." || base == ".." || err == nil && !within(path, ignored) {
			clear(named)
			break
		}
		named[path] = true
	}
	c.global = append(append([]string{}, c.global...), "-c", "core.quotePath=false")
	out, err := c.git("", "clean", dry(c.rest, "--no-interactive")...)
	if err != nil {
		if said(err) {
			return nil, false // git will turn the call down itself
		}
		return unknown(err), false
	}
	taken := map[string]bool{}
	var gone []string
	for _, line := range strings.Split(out, "\n") {
		path, ok := strings.CutPrefix(line, "Would remove ")
		if !ok {
			continue
		}
		if plain, err := strconv.Unquote(path); err == nil {
			path = plain
		}
		path = filepath.Join(inside, path)
		taken[path] = true
		if _, itself := ignored[path]; !itself && within(path, ignored) && !within(path, named) && !rebuilt(path) {
			gone = append(gone, path)
		}
	}
	nested = slices.DeleteFunc(nested, func(path string) bool { // `git clean -ffd old-clone` means that one
		return !within(path, taken) || slices.ContainsFunc(o.operands, func(word string) bool { return filepath.Join(inside, word) == path })
	})
	if len(nested) > 0 {
		return apart(top, nested), false
	}
	if copier() == "" {
		return nil, false // a hold takes all of it
	}
	for path, room := range ignored {
		if !within(path, taken) || within(path, named) || rebuilt(path) {
			continue
		}
		info, err := os.Lstat(filepath.Join(top, path))
		if err != nil {
			continue
		}
		linked := info.Mode()&os.ModeSymlink != 0
		if room && (linked || info.Mode().IsRegular() && info.Size() <= largest) {
			files = true
			continue
		}
		if info.IsDir() {
			path += "/"
		}
		gone = append(gone, path)
	}
	if len(gone) == 0 {
		return nil, files
	}
	sort.Strings(gone)
	return ignoredLoss(top, fmt.Sprintf("It would delete ignored files that no commit and no work copy holds, and no build is known to make again: %s.", sample(gone))), false
}

func ignoredLoss(top, what string) *loss {
	return &loss{reason: "clean", path: top, what: what,
		safe: "Remove the build folders you mean by name, such as `rm -r node_modules`; `git clean -ndx` lists what would go."}
}

// within reports a path that is in the set, or below a folder that is.
func within(path string, set map[string]bool) bool {
	for ; path != "." && path != "/" && path != ""; path = filepath.Dir(path) {
		if _, ok := set[path]; ok {
			return true
		}
	}
	_, everything := set["."]
	return everything
}

// dry returns the arguments of a call with --dry-run and the options given put after
// its own, where they win over a --no-dry-run or a -q, which would leave nothing to read.
// --dry-run is there twice because an option that lacks its value (`clean -x -e`) takes
// the first word that follows, and the call would otherwise run for real.
func dry(args []string, more ...string) []string {
	end := len(args)
	for i, arg := range args {
		if arg == "--" || arg == "--end-of-options" {
			end = i
			break
		}
	}
	out := append(append([]string{}, args[:end]...), "--dry-run", "--dry-run", "--no-quiet")
	return append(append(out, more...), args[end:]...)
}

// git asks the real git, in the caller's place, for something that changes nothing.
func (c call) git(input, command string, args ...string) (string, error) {
	program, _ := standin.Real("git", depthVar)
	if program == "" {
		return "", errors.New("no git to ask")
	}
	limit := checking
	if c.limit > 0 {
		limit = c.limit
	}
	ctx, stop := context.WithTimeout(context.Background(), limit)
	defer stop()
	run := exec.CommandContext(ctx, os.Native(program), os.Handed(append(append(append([]string{}, c.global...), command), args...))...)
	run.Env = append(append(os.Environ(), "LC_ALL=C", "GIT_OPTIONAL_LOCKS=0"), os.Handed(c.env)...)
	run.Stdin = strings.NewReader(input)
	run.WaitDelay = time.Second
	out, err := run.Output()
	if ctx.Err() != nil {
		err = fmt.Errorf("no answer after %v", limit)
	}
	return strings.TrimSuffix(string(out), "\n"), err
}

// said reports a git that ran and turned the call down, as it does outside a repository.
func said(err error) bool {
	var exit *exec.ExitError
	return errors.As(err, &exit) && exit.Exited()
}

func why(err error) string {
	var exit *exec.ExitError
	if errors.As(err, &exit) && len(bytes.TrimSpace(exit.Stderr)) > 0 {
		return string(bytes.TrimSpace(exit.Stderr))
	}
	return err.Error()
}

func unknown(err error) *loss {
	return &loss{reason: "fault", what: "It can erase what nothing brings back, and the check of what would go failed: " + why(err),
		safe: "Fix that first and run it again."}
}

func number(n int, what string) string {
	if n == 1 {
		return "1 " + what
	}
	return fmt.Sprintf("%d %ss", n, what)
}

func sample(names []string) string {
	if len(names) <= 5 {
		return strings.Join(names, ", ")
	}
	return fmt.Sprintf("%s and %d more", strings.Join(names[:5], ", "), len(names)-5)
}

// refuse says what would have been lost and ends the call.
func refuse(l *loss) {
	if l.code != 0 {
		os.Stderr.Write(l.words)
		os.Exit(l.code)
	}
	// Printed first: nothing that goes wrong with the record may hold it back.
	way := l.way
	if way == "" {
		way = "This one has no override. If it really is meant, stop and ask the person you work for: they can run it in a terminal of their own. Do not reach for another git."
	}
	fmt.Fprintf(os.Stderr, "git: hov-guard refused this command. Nothing was changed.\ngit: %s\ngit: %s\ngit: %s\n",
		strings.ReplaceAll(l.what, "\n", "\ngit: "), l.safe, way)
	cwd, _ := os.Getwd()
	keep.Record(map[string]any{"via": "git", "reason": l.reason, "path": l.path, "cwd": cwd})
	os.Exit(1)
}
