package keep

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"
)

// Named is the variable that lists the folders to remove on purpose, separated like
// PATH. The rm stand-in reads it when the removal runs, and the command check reads it
// from the command as written.
const Named = "HOV_GUARD_REMOVE"

// Listed gives the names in a value of it. A shell leaves ~ alone inside quotes, and
// what is read here is often the command's text, so ~ is filled in with home.
func Listed(list, home string) []string {
	items := filepath.SplitList(list)
	for i, item := range items {
		if rest, ok := strings.CutPrefix(item, "~/"); ok && home != "" {
			items[i] = filepath.Join(home, rest)
		}
	}
	return items
}

// AfterCopy words the way past a refusal for a thing that one command can copy. Agents
// paste what a refusal prints: told by mistake that a volume was disposable, they went
// straight past one that only named the variable, and lost it. What is printed is
// therefore safe to paste, whatever the agent believes. copies fails when the thing is not
// there or cannot be read, and writes the copy to its output; both commands name the same
// thing on the same server; and a second run writes a file of its own.
func AfterCopy(name, ending, copies, deletes string) string {
	return "To delete it on purpose, save a copy first, in one line. Nothing is deleted when the copy fails:\n" +
		copyTo(name, ending) + copies + ` > "$f" && test -s "$f" && ` + Named + "=" + name + " " + deletes + "\n" +
		"Then tell the person you work for where the copy is."
}

func copyTo(name, ending string) string {
	return "f=~/" + name + "-$(date +%F-%H%M%S)." + ending + "; test ! -e \"$f\" && "
}

// AfterClone is AfterCopy for a repository on GitHub, as gh takes its name. GitHub deletes
// the forks of a private one with it. gh stops at that since 2.104, and an older gh stops
// at KeepsForks, which it does not know.
func AfterClone(repository string) string {
	return "Delete a repository only when you were asked to. If you were, this line saves a copy first, and deletes nothing when the copy fails:\n" +
		copyTo(path.Base(repository), "git") + "gh repo clone " + repository + ` "$f" -- --mirror && ` + Named + "=" + repository + " gh repo delete " + repository + " --yes " + KeepsForks + "\n" +
		"Then tell the person you work for where the copy is and what it lacks: it has the commits, branches and tags, but no issues, pull requests, releases, wiki or LFS files. " +
		"GitHub can restore the repository for 90 days, unless a fork of it, or the one it was forked from, still exists."
}

// KeepsForks is the option of `gh repo delete` that leaves a private repository with forks alone.
const KeepsForks = "--accept-cascading-deletion-of-private-forks=false"

// Meant words it for a thing that no one command copies. It asks for a look first, which
// is worth less: an agent can look in the wrong place, or misread what it sees.
func Meant(how string, args ...any) string {
	return "Look at what it holds before you delete it, also when you were told it can go: read what the project's README says about it, and list what is inside, without printing a secret.\n" +
		"If it really can go, " + fmt.Sprintf(how, args...)
}

var what = map[string]string{
	Home:       "is the home folder, or a folder that holds it",
	System:     "is the root folder, or a folder the system or another account lives in",
	Drive:      "is on a Windows drive: a folder at the top of the drive, a home folder, or a folder at the top of one",
	Account:    "is where this account keeps keys, logins, personal files or the settings and records of its tools",
	Checkout:   "is a Git checkout: the project's files, its history, and any work in it that was never pushed",
	Worktree:   "is a linked Git worktree with uncommitted work in it, or one Git could not vouch for",
	History:    "is Git history: every commit and branch of a repository, pushed or not",
	Checkouts:  "is a folder that holds Git checkouts or worktrees",
	Records:    "holds the only copy of work not pushed yet, or of past sessions and the notes agents keep",
	Outside:    "is where a backup of this home folder does not reach: on a Windows drive, on another machine, where a service keeps its data, or in the folder backups are kept in",
	Unsearched: "has too many folders in it to search for Git checkouts before removing it",
}

// Explain says what a refused folder is and what the caller can do about it, one
// sentence to a line. The rm stand-in and the command check both print these lines, so
// the words are the same whichever of them stopped the removal.
func Explain(v Verdict) []string {
	is := what[v.Reason]
	if len(v.Holds) > 0 {
		is += ": " + strings.Join(v.Holds, ", ") + " and maybe more"
	}
	var lines []string
	if v.All {
		lines = append(lines, fmt.Sprintf("It names everything in %s, which %s.", v.Path, is))
	} else {
		lines = append(lines, fmt.Sprintf("%s %s.", v.Path, is))
	}
	lines = append(lines, "If a variable was empty or a path came out wrong, print the path and name the folder you meant.")
	if v.Reason == Checkout {
		// The git stand-in puts what a git command threw away in there, where git status
		// does not show it (git/copy.go).
		if kept, _ := filepath.Glob(filepath.Join(v.Path, ".git/hov-guard/*/restore")); len(kept) > 0 {
			lines = append(lines, fmt.Sprintf("It also holds the only copy of work that a git command took from it, though `git status` looks clean. To get the latest back: sh '%s'", kept[len(kept)-1]))
		}
	}
	switch {
	case v.Fixed:
		lines = append(lines, "This one has no override. If it really is meant, stop and ask the person you work for; do not reach for another rm or another tool.")
	case v.Reason == Worktree:
		lines = append(lines, fmt.Sprintf("Check populated submodules and paths marked h, s or S by `git ls-files -v`. Even `git worktree remove %s` can discard edits hidden from status.", v.Path))
		fallthrough
	default:
		lines = append(lines, strings.Split(Meant("set %s=%s on the command you ran: it reaches an rm inside a script too. Several folders are separated by ':'.", Named, v.Path), "\n")...)
	}
	return lines
}

// OnlyHere counts the commits and stashes that go with a checkout or its history and are
// on no remote. An agent that is asked to look can misread what it sees: one took the list
// of commits that were never pushed for commits that were, and deleted them. It is "" when
// Git finds none, which does not mean that nothing would be lost, and when Git does not
// answer in time. It reads no file of the project, because that can start a program the
// repository names, and it repeats no text from the repository to the agent.
func OnlyHere(v Verdict) string {
	if v.Reason != Checkout && v.Reason != History || v.All { // everything but .git
		return ""
	}
	dir := v.Path
	if v.Reason == History && filepath.Base(dir) == ".git" {
		dir = filepath.Dir(dir)
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	git, _ := gitIn(ctx, dir)
	var found []string
	for _, ask := range []struct {
		one, many string
		args      []string
	}{
		{"commit", "commits", []string{"log", "--format=%cs", "--exclude=refs/stash", "--all", "--not", "--remotes"}},
		{"stash", "stashes", []string{"stash", "list", "--format=%cs"}},
	} {
		out, err := git(ask.args...)
		days := strings.Fields(string(out))
		if err != nil || len(days) == 0 {
			continue
		}
		name := ask.many
		if len(days) == 1 {
			name = ask.one
		}
		found = append(found, fmt.Sprintf("%d %s (the newest from %s)", len(days), name, slices.Max(days)))
	}
	if len(found) == 0 {
		return ""
	}
	return "Careful: Git finds " + strings.Join(found, " and ") + " in it that no remote has. Deleting it loses them."
}

// State is the folder for what this program notes down, "" when there is none.
func State() string {
	dir := os.Getenv("XDG_STATE_HOME")
	if !filepath.IsAbs(dir) {
		home, err := os.UserHomeDir()
		if err != nil {
			return ""
		}
		dir = filepath.Join(home, ".local", "state")
	}
	return filepath.Join(dir, "hov-guard")
}

// Record appends one row to a file on this machine, with the time added: a refusal,
// or an override that let one through. A refusal inside a script is often printed
// where nobody reads it, and an override leaves no trace at all; this file is where
// both can be counted. Nothing that goes wrong here reaches the caller.
func Record(row map[string]any) {
	dir := State()
	if dir == "" {
		return
	}
	if os.MkdirAll(dir, 0o700) != nil {
		return
	}
	// Opened so that neither the open nor the write can wait: a pipe or a device where
	// the file should be gets no record.
	f, err := os.OpenFile(filepath.Join(dir, "rm-refusals.jsonl"), os.O_APPEND|os.O_CREATE|os.O_WRONLY|syscall.O_NONBLOCK, 0o600)
	if err != nil {
		return
	}
	defer f.Close()
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		return
	}
	row["time"] = time.Now().UTC().Format(time.RFC3339)
	if entry, err := json.Marshal(row); err == nil {
		f.Write(append(entry, '\n'))
	}
}
