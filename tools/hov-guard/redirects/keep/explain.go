package keep

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

// Named is the variable that lists the folders to remove on purpose, separated like
// PATH. The rm stand-in reads it when the removal runs, and the command check reads it
// from the command as written.
const Named = "HOV_GUARD_REMOVE"

// Meant words the way past a refusal. Agents paste what a refusal prints: told by mistake
// that a volume was disposable, they went straight past one that only named the variable
// and lost it. Asked to look first they kept it, and still deleted what could go.
func Meant(how string, args ...any) string {
	return "Look at what it holds before you delete it, also when you were told it can go: read what the project's README says about it, and list what is inside.\n" +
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
