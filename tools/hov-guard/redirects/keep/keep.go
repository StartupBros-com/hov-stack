// Package keep says whether removing a directory tree would destroy something this
// machine cannot get back: the home folder and what holds it, a Git checkout and its
// history, a linked worktree, a folder of checkouts, or a folder of keys and settings.
// It judges what is on disk at the moment it is asked, never the text of a command, so
// a path built from an empty variable is judged as the path it became.
package keep

import (
	"bytes"
	"context"
	_ "embed"
	"os/exec"
	"os/user"
	"regexp"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// Reasons a removal is refused.
const (
	Home       = "home"       // the home folder, or a folder that holds it
	System     = "system"     // the root folder, or a folder the system or another account lives in
	Drive      = "drive"      // a Windows drive seen from WSL: its top folders and its home folders
	Account    = "account"    // keys, logins or tool settings at the top of the home folder
	Checkout   = "checkout"   // a Git checkout that owns its history
	Worktree   = "worktree"   // a linked Git worktree that holds uncommitted work
	History    = "history"    // the Git history inside a checkout, or a bare repository
	Checkouts  = "checkouts"  // a folder that holds checkouts or linked worktrees
	Unsearched = "unsearched" // a folder with too many folders in it to search for checkouts
	Records    = "records"    // the only copy of unpushed work, or of what past sessions did and learned
	Outside    = "outside"    // a folder that a backup of the home folder does not reach
)

// A Verdict with an empty Reason lets the removal go ahead.
type Verdict struct {
	Reason string
	Path   string   // the resolved folder the reason is about
	Holds  []string // for Checkouts: some of the checkouts inside
	All    bool     // the removal named everything in Path, not Path itself
	Fixed  bool     // true when no override clears it
	// Cleared lists the refusals an override let through, whatever Reason says.
	Cleared []Verdict
}

// Where describes the machine. Here builds it from the running process; tests build
// one by hand, because every test folder is under a scratch root.
type Where struct {
	Home    string   // the account's home folder with links resolved, "" when unknown
	Scratch []string // roots whose contents are temporary files
	// Clean reports a linked worktree with nothing in it that Git does not already
	// hold. Nil means nobody can say, and every linked worktree is kept.
	Clean func(worktree string) bool
}

// Every folder directly inside one of these is the system's, another account's, or a
// whole mounted disk.
var systemHolders = set("/usr", "/var", "/home", "/mnt", "/Users", "/Volumes", "/private", "/System", "/Library")

// Folders at the top of the home folder that hold keys, logins, the settings and records
// of the tools agents run, or a person's own files. Nothing routine removes one whole.
var accountTop = set(".ssh", ".gnupg", ".age", ".password-store", ".aws", ".azure", ".kube", ".docker", ".config", ".local", ".claude", ".codex",
	".mozilla", ".thunderbird", "Documents", "Desktop", "Pictures", "Movies", "Videos", "Music", "Library")

// Where services keep their data: a folder for each. The store of a database or of
// containers is no less so further down.
var (
	serviceData = set("/var/lib", "/usr/local/var", "/opt/homebrew/var")
	stores      = regexp.MustCompile(`^/(?:var/lib|usr/local/var|opt/homebrew/var)/(?:postgres|pgsql|mysql|mariadb|mongo|redis|docker|containerd|rancher|etcd)[^/]*/`)
)

// StoreMark is the file at the top of the folder that work not pushed yet is copied to
// (MARKER in scripts/work-copies.py). Losing that folder loses what this check counts
// on everywhere else: that work in a checkout can be brought back.
const StoreMark = "WORK-COPIES-STORE"

// Below the home folder: the conversations of past sessions with the notes agents keep
// beside them, and the archive those conversations are moved to.
const (
	sessions  = ".claude/projects"
	sessions2 = ".codex/sessions"
	archive   = ".local/share/session-archive"
)

// Below the home folder, what sits inside a folder with one of these names is scratch.
// Test suites and tools leave throwaway checkouts there by the hundred.
var scratchNames = set("tmp", ".tmp", "temp", "cache", ".cache", "Caches", "Trash", ".Trash")

// Most folders read in one search for checkouts. The removal itself would read every
// one of them, so the search costs no more than the removal does; past this many the
// removal is refused, because an unfinished search has not shown the folder is safe.
var scanBudget = 250000

func set(names ...string) map[string]bool {
	m := make(map[string]bool, len(names))
	for _, n := range names {
		m[n] = true
	}
	return m
}

// Here describes the machine this process runs on.
func Here() Where {
	w := Where{Clean: gitClean}
	for _, root := range []string{"/tmp", "/var/tmp", "/dev/shm", "/private/tmp", "/private/var/tmp", "/private/var/folders"} {
		if dir, ok := realDir(root); ok {
			w.Scratch = append(w.Scratch, dir)
		}
	}
	// The account's own record, not $HOME: a test or a sandbox often points HOME at a
	// folder it then deletes, and that folder is not the home this check protects.
	// $HOME is used only where the record cannot be read.
	account := os.Getenv("HOME")
	if u, err := user.Current(); err == nil {
		account = u.HomeDir
	}
	if home, ok := realDir(account); ok && home != "/" && !w.scratch(home) {
		w.Home = home
	}
	// A root named by the environment counts only outside the home folder, so a wrong
	// TMPDIR cannot switch the check off for the projects in it.
	for _, name := range []string{"TMPDIR", "XDG_RUNTIME_DIR"} {
		dir, ok := realDir(os.Getenv(name))
		if ok && !system(dir) && !w.holdsHome(dir) && (w.Home == "" || !under(dir, w.Home)) {
			w.Scratch = append(w.Scratch, dir)
		}
	}
	return w
}

func realDir(path string) (string, bool) {
	if !filepath.IsAbs(path) {
		return "", false
	}
	dir, err := filepath.EvalSymlinks(path)
	if err != nil {
		return "", false
	}
	info, err := os.Stat(dir)
	return spelled(dir), err == nil && info.IsDir()
}

// spelled gives a path without links the names its parts have on disk. Where the file
// system ignores case, as on a Mac, ~/documents opens ~/Documents.
func spelled(path string) string {
	out := "/"
	for _, name := range strings.Split(strings.Trim(path, "/"), "/") {
		dir := out
		out = filepath.Join(dir, name)
		other := strings.ToUpper(name)
		if other == name {
			other = strings.ToLower(name)
		}
		a, errA := os.Lstat(out)
		b, errB := os.Lstat(filepath.Join(dir, other))
		if other == name || errA != nil || errB != nil || !os.SameFile(a, b) {
			continue
		}
		entries, _ := os.ReadDir(dir)
		for _, entry := range entries {
			if entry.Name() == name {
				out = filepath.Join(dir, name)
				break
			}
			if strings.EqualFold(entry.Name(), name) {
				out = filepath.Join(dir, entry.Name())
			}
		}
	}
	return out
}

func system(path string) bool {
	parent := filepath.Dir(path)
	return path == "/" || parent == "/" || systemHolders[parent]
}

func (w Where) holdsHome(dir string) bool {
	return w.Home != "" && (dir == w.Home || under(w.Home, dir))
}

func under(path, root string) bool {
	if root == "/" {
		return path != "/"
	}
	return strings.HasPrefix(path, root+"/")
}

// scratch reports a path inside a scratch root, or below the home folder inside a
// folder with a scratch name. The scratch folder itself is not scratch, and neither is
// the inside of a repository that only has a scratch name: a checkout named cache is a
// checkout.
func (w Where) scratch(path string) bool {
	for _, root := range w.Scratch {
		if under(path, root) {
			return true
		}
	}
	if w.Home == "" || !under(path, w.Home) {
		return false
	}
	for up := filepath.Dir(path); up != w.Home; up = filepath.Dir(up) {
		if scratchNames[filepath.Base(up)] && kind(up) == plain {
			return true
		}
	}
	return false
}

// Temporary reports a path this package takes for scratch.
func (w Where) Temporary(path string) bool { return w.scratch(path) }

// What a folder is to Git.
const (
	plain  = iota // nothing, or a .git this check does not take for a repository
	main          // .git is a directory with a HEAD: a checkout that owns its history
	linked        // .git is a file that points into a checkout's worktrees folder
	bare          // no .git, but the HEAD, objects and refs of a repository with no checkout
)

func kind(dir string) int {
	info, err := os.Lstat(dir + "/.git")
	switch {
	case err != nil:
		// The .git of a checkout looks bare itself, and is judged as that checkout's.
		if filepath.Base(dir) != ".git" && isFile(dir+"/HEAD") && isDir(dir+"/objects") && isDir(dir+"/refs") {
			return bare
		}
	case info.IsDir():
		if isFile(dir + "/.git/HEAD") {
			return main
		}
	case info.Mode().IsRegular() && info.Size() <= 4096:
		text, err := os.ReadFile(dir + "/.git")
		if err == nil && strings.HasPrefix(string(text), "gitdir:") && strings.Contains(string(text), "/worktrees/") {
			return linked
		}
	}
	return plain
}

func isFile(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.Mode().IsRegular()
}

func isDir(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

// above finds the nearest checkout or linked worktree at or above dir, below the home
// folder. A stray .git on the way up is not a checkout, and does not hide the ones
// below it.
func (w Where) above(dir string) string {
	for up := dir; up != "/" && up != "." && !w.holdsHome(up); up = filepath.Dir(up) {
		if k := kind(up); k == main || k == linked {
			return up
		}
	}
	return ""
}

// kept reports a checkout that owns its history, outside scratch and not inside
// another checkout. A clone inside a checkout is that project's build input or test
// fixture; a clone in scratch is a throwaway.
func (w Where) kept(dir string) bool {
	if kind(dir) != main || w.scratch(dir) {
		return false
	}
	return w.above(filepath.Dir(dir)) == ""
}

// call is one judgement, with what it has already read from disk.
type call struct {
	Where
	trees     map[string][]string // Git's folder of worktree records -> the worktrees, links resolved
	onPurpose string              // the folders the caller asked to remove, separated like PATH
	cleared   []Verdict           // the refusals that list let through
}

// asked reports a refusal the caller's list clears, and keeps it for the answer.
func (c *call) asked(v Verdict) bool {
	if !asked(v, c.onPurpose) {
		return false
	}
	c.cleared = append(c.cleared, v)
	return true
}

// Removal judges one recursive removal: its operands as written, from cwd. onPurpose
// lists folders the caller asked to remove by their resolved path, separated like
// PATH: a refusal about one of them is dropped, unless it is Fixed, and listed in the
// answer's Cleared. Of the refusals left, one that is Fixed wins, then the first.
func (w Where) Removal(cwd string, operands []string, onPurpose string) Verdict {
	c := &call{Where: w, onPurpose: onPurpose}
	v := c.removal(cwd, operands)
	v.Cleared = c.cleared
	return v
}

func (c *call) removal(cwd string, operands []string) Verdict {
	var first Verdict
	fixed := func(v Verdict) bool {
		if v.Reason == "" || c.asked(v) {
			return false
		}
		// Outside says the least about what is lost, so any other reason goes before it.
		if v.Fixed || first.Reason == "" || first.Reason == Outside {
			first = v
		}
		return v.Fixed
	}
	names := map[string]map[string]bool{}
	var parents, search []string
	for _, operand := range operands {
		full, dir, ok := locate(cwd, operand)
		if !ok {
			continue
		}
		if dir {
			v, deeper := c.tree(full)
			if fixed(v) {
				return first
			}
			if deeper {
				search = append(search, full)
			}
		}
		parent := filepath.Dir(full)
		if names[parent] == nil {
			names[parent] = map[string]bool{}
			parents = append(parents, parent)
		}
		names[parent][filepath.Base(full)] = true
	}
	// A glob run from inside a project names everything in it without naming it.
	for _, parent := range parents {
		if fixed(c.everything(parent, names[parent])) {
			return first
		}
	}
	if first.Reason != "" && first.Reason != Outside {
		return first
	}
	if v := c.holding(search); v.Reason != "" {
		return v
	}
	return first
}

// tree applies every rule that needs no search below path, and reports whether such a
// search is still owed: it is when path is in no checkout.
func (c *call) tree(path string) (Verdict, bool) {
	drive, fixed := windows(path)
	drive = drive && !(host.Windows && c.Home != "" && under(path, c.Home)) // every home folder is on a drive there
	only, whole := c.onlyCopy(path)
	switch {
	case path == c.Home:
		return Verdict{Reason: Home, Path: path, Fixed: true}, false
	case system(path):
		return Verdict{Reason: System, Path: path, Fixed: true}, false
	case c.holdsHome(path):
		return Verdict{Reason: Home, Path: path, Fixed: true}, false
	case drive:
		return Verdict{Reason: Drive, Path: path, Fixed: fixed}, false
	case only:
		return Verdict{Reason: Records, Path: path, Fixed: whole}, false
	case c.Home != "" && (filepath.Dir(path) == c.Home && accountTop[filepath.Base(path)] || host.Windows && ofWindows(c.Home, path)):
		return Verdict{Reason: Account, Path: path}, false
	case c.scratch(path):
		return Verdict{}, false
	case c.history(path):
		return Verdict{Reason: History, Path: path}, false
	}
	own := kind(path)
	up := c.above(filepath.Dir(path))
	switch {
	case own == main && up == "":
		return Verdict{Reason: Checkout, Path: path}, false
	case own == bare && up == "":
		return Verdict{Reason: History, Path: path}, false
	case own == linked:
		// A worktree made inside this one is not in Git's answer about this one, so
		// those are looked for first, and the refusal names them.
		if v := c.holdsWorktrees(path, path); v.Reason != "" {
			return v, false
		}
		// Its commits live in the checkout it is linked from. What only it holds is
		// uncommitted work, and Git is asked whether there is any.
		if c.clean(path) {
			return Verdict{}, false
		}
		return Verdict{Reason: Worktree, Path: path}, false
	case up == "" && c.outside(path):
		return Verdict{Reason: Outside, Path: path}, true
	case up == "":
		return Verdict{}, true
	}
	// Inside a checkout or a linked worktree, only the linked worktrees of that
	// repository are at stake, and Git records where each one is.
	return c.holdsWorktrees(up, path), false
}

// onlyCopy reports a folder of records that nothing else holds, or a part of one, and
// whether path is the whole of it. A project's folder of conversations counts when it
// holds notes of its own: the conversations are archived, and the notes are not.
func (w Where) onlyCopy(path string) (only, whole bool) {
	if w.scratch(path) {
		return false, false
	}
	for _, name := range []string{sessions, sessions2, archive} {
		root, ok := realDir(w.Home + "/" + name)
		switch {
		case w.Home == "" || !ok:
		case path == root || under(root, path):
			return true, true
		case under(path, root):
			return name == archive || holdsNotes(root, path), false
		}
	}
	for up := path; up != "/" && up != "."; up = filepath.Dir(up) {
		if marksStore(up + "/" + StoreMark) {
			return true, up == path
		}
	}
	return false, false
}

func marksStore(path string) bool {
	info, err := os.Lstat(path)
	return err == nil && info.Mode().IsRegular()
}

// holdsNotes reports a project's folder below root that has a memory folder with
// something in it, or that memory folder. Where the memory is a link, the notes are
// another project's.
func holdsNotes(root, path string) bool {
	part := strings.Split(path[len(root)+1:], "/")
	if len(part) > 1 && part[1] != "memory" {
		return false
	}
	notes := root + "/" + part[0] + "/memory"
	if info, err := os.Lstat(notes); err != nil || !info.IsDir() {
		return false
	}
	entries, _ := os.ReadDir(notes)
	return len(entries) > 0
}

// holdsWorktrees refuses path when a linked worktree of the repository at root lives
// below it.
func (c *call) holdsWorktrees(root, path string) Verdict {
	if holds := c.worktreesUnder(root, path); len(holds) > 0 {
		return Verdict{Reason: Checkouts, Path: path, Holds: sample(holds)}
	}
	return Verdict{}
}

// history reports the part of a repository's Git folder that holds its commits, its
// branches and tags, the record of where each branch has been, and the history of its
// submodules. The Git folder is the .git of a kept checkout, or a bare repository that
// is in no checkout. Hooks, locks, remote branches and the leftovers of a stopped
// rebase are not that.
func (c *call) history(path string) bool {
	if cut := strings.LastIndex(path+"/", "/.git/"); cut >= 0 {
		rest := path[cut+len("/.git"):]
		return holdsHistory(path, rest) && c.kept(path[:cut]) && !(rest == "" && unused(path))
	}
	// A bare repository is all Git folder. One inside a checkout is that project's
	// fixture, as a clone there is.
	for repo := filepath.Dir(path); repo != "/" && repo != "." && !c.holdsHome(repo); repo = filepath.Dir(repo) {
		switch kind(repo) {
		case main, linked:
			return false
		case bare:
			return c.above(filepath.Dir(repo)) == "" && holdsHistory(path, path[len(repo):])
		}
	}
	return false
}

// unused reports the Git folder that `git init` makes, before anything is saved in it.
// What cannot be read counts as used.
func unused(git string) bool {
	for _, dir := range []string{"objects/info", "objects/pack", "refs/heads", "refs/tags"} {
		if entries, err := os.ReadDir(git + "/" + dir); err != nil || len(entries) > 0 {
			return false
		}
	}
	objects, err := os.ReadDir(git + "/objects")
	if err != nil || len(objects) != 2 {
		return false
	}
	for _, name := range []string{"packed-refs", "logs", "modules", "worktrees", "index", "objects/info/alternates"} {
		if _, err := os.Lstat(git + "/" + name); !os.IsNotExist(err) {
			return false
		}
	}
	return true
}

// holdsHistory reports whether rest, the part of path inside a Git folder and "" for
// the folder itself, is one of the parts that hold history.
func holdsHistory(path, rest string) bool {
	part := strings.Split(strings.TrimPrefix(rest, "/"), "/")
	switch {
	case part[0] == "", part[0] == "objects", part[0] == "logs":
	case part[0] == "refs" && (len(part) == 1 || part[1] == "heads" || part[1] == "tags"):
	case part[0] == "worktrees" && len(part) == 1:
	case part[0] == "modules" && (len(part) == 1 || kind(path) == bare):
	default:
		return false
	}
	return true
}

// everything refuses a removal that names every visible entry of the home folder, a
// kept checkout or a linked worktree.
func (c *call) everything(dir string, named map[string]bool) Verdict {
	if len(named) < 2 {
		return Verdict{}
	}
	var v Verdict
	switch {
	case dir == c.Home:
		v = Verdict{Reason: Home, Path: dir, All: true, Fixed: true}
	case c.scratch(dir):
		return Verdict{}
	case c.kept(dir):
		v = Verdict{Reason: Checkout, Path: dir, All: true}
	case kind(dir) == linked:
		v = Verdict{Reason: Worktree, Path: dir, All: true}
	default:
		return Verdict{}
	}
	entries, _ := os.ReadDir(dir)
	visible := 0
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), ".") {
			continue
		}
		if !named[entry.Name()] {
			return Verdict{}
		}
		visible++
	}
	if visible < 2 || (v.Reason == Worktree && c.clean(dir)) {
		return Verdict{}
	}
	return v
}

// holding searches below each folder for checkouts, linked worktrees, bare
// repositories and the store of unpushed work, the nearest level of every folder first, and stops at the first one.
// It does not look inside a checkout or inside scratch, and it leaves alone a folder
// that was asked for by path. A search it cannot finish refuses the folder it was in.
func (c *call) holding(seeds []string) Verdict {
	type folder struct{ seed, path string }
	queue := make([]folder, 0, len(seeds))
	for _, seed := range seeds {
		queue = append(queue, folder{seed, seed})
	}
	settled := map[string]bool{}
	refused := func(v Verdict) bool {
		settled[v.Path] = true
		return !c.asked(v)
	}
	for read := 0; len(queue) > 0; {
		at := queue[0]
		queue = queue[1:]
		if settled[at.seed] || c.scratch(at.path+"/-") {
			continue
		}
		if read++; read > scanBudget {
			if v := (Verdict{Reason: Unsearched, Path: at.seed}); refused(v) {
				return v
			}
			continue
		}
		names, repo, store := folders(at.path)
		if store {
			return Verdict{Reason: Records, Path: at.seed, Holds: []string{strings.TrimPrefix(at.path[len(at.seed):], "/")}, Fixed: true}
		}
		if repo && at.path != at.seed && kind(at.path) != plain {
			if v := (Verdict{Reason: Checkouts, Path: at.seed, Holds: []string{at.path[len(at.seed)+1:]}}); refused(v) {
				return v
			}
			continue
		}
		for _, name := range names {
			queue = append(queue, folder{at.seed, at.path + "/" + name})
		}
	}
	return Verdict{}
}

// folders reads a folder and returns the folders in it, whether its entries are those
// of a repository (a .git, or the HEAD, objects and refs of a bare one), and whether
// they are those of the store of unpushed work. The names come from the one read the
// search has to make anyway.
func folders(dir string) (names []string, repo, store bool) {
	f, err := os.Open(dir)
	if err != nil {
		return nil, false, false
	}
	defer f.Close()
	marks := 0
	for len(names) <= scanBudget {
		entries, err := f.ReadDir(1024)
		for _, entry := range entries {
			switch entry.Name() {
			case ".git":
				repo = true
			case "HEAD", "objects", "refs":
				marks++
			case StoreMark:
				store = entry.Type().IsRegular()
			}
			if entry.IsDir() {
				names = append(names, entry.Name())
			}
		}
		if err != nil {
			break
		}
	}
	return names, repo || marks == 3, store
}

// records returns the folder where Git keeps one record for each linked worktree of
// the repository root belongs to. For a checkout that is its .git/worktrees. A linked
// worktree's .git names its own record, and the others sit beside it.
func records(root string) string {
	text, err := os.ReadFile(root + "/.git")
	if err != nil {
		return root + "/.git/worktrees"
	}
	own := strings.TrimSpace(strings.TrimPrefix(string(text), "gitdir:"))
	if !filepath.IsAbs(own) {
		own = filepath.Join(root, own)
	}
	return filepath.Dir(own)
}

// worktreesUnder lists the linked worktrees of the repository root belongs to that
// live below path, at any depth. Git records each one's folder in <name>/gitdir.
func (c *call) worktreesUnder(root, path string) []string {
	admin := records(root)
	trees, read := c.trees[admin]
	if !read {
		entries, _ := os.ReadDir(admin)
		for _, entry := range entries {
			text, err := os.ReadFile(filepath.Join(admin, entry.Name(), "gitdir"))
			if err != nil {
				continue
			}
			link := strings.TrimSpace(string(text))
			if !filepath.IsAbs(link) {
				link = filepath.Join(admin, entry.Name(), link)
			}
			// A record whose worktree is gone does not resolve, and does not count.
			if tree, err := filepath.EvalSymlinks(filepath.Dir(link)); err == nil {
				trees = append(trees, tree)
			}
		}
		if c.trees == nil {
			c.trees = map[string][]string{}
		}
		c.trees[admin] = trees
	}
	var below []string
	for _, tree := range trees {
		if under(tree, path) && !c.scratch(tree) {
			below = append(below, tree[len(path)+1:])
		}
	}
	return below
}

// onDrive gives the folders that lead to a path from the top of a Windows drive, which WSL
// has at /mnt/c and Git Bash at /c.
func onDrive(path string) (below []string, ok bool) {
	rest, ok := strings.CutPrefix(path, host.Drives)
	parts := strings.Split(rest, "/")
	return parts[1:], ok && len(parts[0]) == 1
}

// windows reports a folder on a Windows drive that nothing routine removes whole: a folder at
// the top of the drive, a home folder, or a folder at the top of a home folder. The folder of
// home folders and each home folder are fixed. The drive itself is a system folder.
func windows(path string) (kept, fixed bool) {
	below, ok := onDrive(path)
	if !ok || len(below) < 1 || len(below) > 3 {
		return false, false
	}
	users := strings.EqualFold(below[0], "users")
	return len(below) == 1 || users, users && len(below) < 3
}

// ofWindows reports the folders in which Windows and its programs keep a person's settings
// and records, and the ones it copies to the cloud.
func ofWindows(home, path string) bool {
	in, name := filepath.Dir(path), filepath.Base(path)
	return in == home+"/AppData" || in == home && (name == "AppData" || strings.HasPrefix(name, "OneDrive"))
}

// Folders a build or an install makes again.
var rebuilt = set("build", "dist", "out", "output", "target", "node_modules", "venv", ".venv", "scratch")

// Disposable reports a path in, or named as, a scratch folder or one that a build makes
// again. It reads the name alone, for a folder this machine cannot look into.
func Disposable(path string) bool {
	for _, part := range strings.Split(path, "/") {
		// Windows writes Temp and Cache with a capital.
		if name := strings.ToLower(part); scratchNames[part] || scratchNames[name] || rebuilt[name] || strings.HasPrefix(name, "tmp.") {
			return true
		}
	}
	return false
}

// outside reports a folder further down a Windows drive as WSL sees it, the data of a service,
// and the folder of backups in the home folder or one directly in it: the backup of a home
// folder reaches none of them, the last because a copy of copies is mostly left out.
func (c *call) outside(path string) bool {
	if below, ok := onDrive(path); ok && len(below) > 1 && !host.Windows {
		return !Disposable(path)
	}
	if serviceData[filepath.Dir(path)] || stores.MatchString(path) && !Disposable(path) {
		return true
	}
	backups := c.Home + "/backups"
	return c.Home != "" && (path == backups || filepath.Dir(path) == backups)
}

// clean reports a linked worktree that Git says has no changed, staged or untracked
// file. Any doubt counts as not clean.
func (w Where) clean(worktree string) bool {
	return w.Clean != nil && w.Clean(worktree)
}

//go:embed skipped.py
var skippedCheck string

// gitIn asks Git about one repository, and reports the environment it asks in. The
// caller's GIT_ variables must not make a different repository or index answer.
func gitIn(ctx context.Context, dir string) (func(args ...string) ([]byte, error), []string) {
	env := []string{"GIT_NO_LAZY_FETCH=1"}
	for _, pair := range os.Environ() {
		if !strings.HasPrefix(pair, "GIT_") {
			env = append(env, pair)
		}
	}
	return func(args ...string) ([]byte, error) {
		base := []string{"-c", "core.fsmonitor=false", "-c", "log.showSignature=false", "--no-optional-locks", "-C", os.Native(dir)}
		cmd := exec.CommandContext(ctx, "git", append(base, args...)...)
		cmd.Env = env
		cmd.WaitDelay = 100 * time.Millisecond // a program Git started may hold its output open
		return cmd.Output()
	}, env
}

// One deadline holds for every question.
func gitClean(worktree string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	git, env := gitIn(ctx, worktree)
	out, err := git("status", "--porcelain", "--untracked-files=normal")
	if err != nil || len(out) != 0 {
		return false
	}
	ordinaryCached := []byte("H ")
	index, err := git("ls-files", "-v", "--stage", "-z")
	if err != nil || (len(index) != 0 && index[len(index)-1] != 0) {
		return false
	}
	for record := range bytes.SplitSeq(index, []byte{0}) {
		if len(record) != 0 && (!bytes.HasPrefix(record, ordinaryCached) || bytes.HasPrefix(record, []byte("H 160000 "))) {
			cmd := exec.CommandContext(ctx, "python3", "-I", "-S", "-c", skippedCheck, os.Native(worktree))
			cmd.Env = env
			cmd.Stdin = bytes.NewReader(index)
			return cmd.Run() == nil
		}
	}
	return ctx.Err() == nil
}

// locate resolves the folders above an operand and reports the entry rm would act on,
// and whether rm would descend into it. It reports false for a missing path and for
// "." and "..", which rm itself refuses. A link is the entry itself unless the operand
// ends in a slash: then rm empties the folder the link points to.
func locate(cwd, operand string) (full string, dir, ok bool) {
	if operand == "" {
		return "", false, false
	}
	path := filepath.FromShell(operand)
	if !filepath.IsAbs(path) {
		if !filepath.IsAbs(cwd) {
			return "", false, false
		}
		// Not filepath.Join: it folds ".." before the links are resolved.
		path = cwd + "/" + path
	}
	slash := strings.HasSuffix(path, "/")
	path = strings.TrimRight(path, "/")
	if path == "" {
		return "/", true, true
	}
	cut := strings.LastIndexByte(path, '/')
	base := path[cut+1:]
	if base == "." || base == ".." {
		return "", false, false
	}
	parent, err := filepath.EvalSymlinks(path[:cut+1])
	if err != nil {
		return "", false, false
	}
	full = filepath.Join(parent, base)
	info, err := os.Lstat(full)
	if err != nil {
		return "", false, false
	}
	if info.Mode()&os.ModeSymlink != 0 && slash {
		if full, err = filepath.EvalSymlinks(full); err != nil {
			return "", false, false
		}
		if info, err = os.Lstat(full); err != nil {
			return "", false, false
		}
	}
	return spelled(full), info.IsDir(), true
}

func sample(names []string) []string {
	if len(names) > 3 {
		return names[:3]
	}
	return names
}

// asked reports whether the folder a refusal is about was asked for by path. list
// holds absolute paths separated like PATH, and one of them must be the folder the
// removal resolved to. A refusal prints that folder, so the override is typed from
// what the removal would really do and not from the variable that produced it.
func asked(v Verdict, list string) bool {
	if v.Fixed || v.Reason == "" || list == "" {
		return false
	}
	home, _ := os.UserHomeDir()
	for _, item := range filepath.SplitList(list) {
		if rest, ok := strings.CutPrefix(item, "~/"); ok {
			item = filepath.Join(home, rest) // a shell leaves ~ in quotes
		}
		if !filepath.IsAbs(item) {
			continue
		}
		if filepath.Clean(item) == v.Path {
			return true
		}
		if real, err := filepath.EvalSymlinks(item); err == nil && real == v.Path {
			return true
		}
	}
	return false
}
