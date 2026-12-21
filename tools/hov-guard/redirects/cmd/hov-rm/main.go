//go:build unix

// hov-rm is a stand-in for rm. Installed under the name rm in a folder of its own that
// goes ahead of the real one on PATH, it is reached by a script that calls rm and by
// every script that script starts. It refuses a recursive removal the keep package
// says cannot be got back, and hands every other call to the next rm on PATH with its
// arguments unchanged. If the check itself fails on a recursive removal, the call is
// refused and says so: a check that fails quietly protects nothing.
//
// Run under the name hov-rm it only answers whether the same arguments would be
// refused, and removes nothing.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

const (
	switchVar = "HOV_GUARD_RM"       // "off" hands every call straight to the next rm
	namedVar  = "HOV_GUARD_REMOVE"   // folders to remove on purpose, separated like PATH
	depthVar  = "HOV_GUARD_RM_DEPTH" // how many times this stand-in has passed one call on
	maxDepth  = 16
	askName   = "hov-rm" // the name under which this program only answers
	fault     = "fault"  // the reason given when the check itself failed
	adrift    = "adrift" // the reason given when a relative path has no folder to start from
)

// removal is the check. A variable so a test can make it fail.
var removal = func(cwd string, operands []string, onPurpose string) keep.Verdict {
	return keep.Here().Removal(cwd, operands, onPurpose)
}

func main() {
	args := os.Args[1:]
	if filepath.Base(os.Args[0]) == askName {
		v := judge(args)
		if v.Reason == "" {
			fmt.Println("hov-guard would let this rm run.")
			return
		}
		fmt.Print(message(v, "hov-guard would refuse this rm."))
		os.Exit(1)
	}
	if os.Getenv(switchVar) != "off" {
		if v := judge(args); v.Reason != "" {
			// Printed first: nothing that goes wrong with the record may hold it back.
			fmt.Fprint(os.Stderr, message(v, "rm: hov-guard refused this rm. Nothing was removed."))
			record(v)
			os.Exit(1)
		}
	}
	next(args)
}

// judge returns the refusal for this call, or a zero Verdict. A check that fails
// part-way has judged nothing, and the call is refused for that reason.
func judge(args []string) (v keep.Verdict) {
	recursive, operands := parse(args)
	if !recursive || len(operands) == 0 {
		return keep.Verdict{}
	}
	defer func() {
		if recover() != nil {
			v = keep.Verdict{Reason: fault, Path: strings.Join(operands, " ")}
		}
	}()
	cwd, err := os.Getwd()
	if err != nil {
		// The folder this call runs in is gone or cannot be named, so a relative path
		// cannot be placed. One that still leads somewhere would go by unjudged.
		var unplaced []string
		for _, operand := range operands {
			if _, err := os.Lstat(operand); err == nil && !filepath.IsAbs(operand) {
				unplaced = append(unplaced, operand)
			}
		}
		if len(unplaced) > 0 {
			return keep.Verdict{Reason: adrift, Path: strings.Join(unplaced, " ")}
		}
	}
	return removal(cwd, operands, os.Getenv(namedVar))
}

// parse reads rm's arguments the way GNU rm does: options may follow paths, and "--"
// ends them. BSD rm takes a dash word after the first path as a path; reading it as an
// option here can only make this check look at a call that BSD rm would fail.
func parse(args []string) (recursive bool, operands []string) {
	for i, arg := range args {
		switch {
		case arg == "--":
			return recursive, append(operands, args[i+1:]...)
		case strings.HasPrefix(arg, "--"):
			// GNU accepts any prefix of a long option, and only --recursive starts with r.
			if name, _, _ := strings.Cut(arg, "="); len(name) > 2 && strings.HasPrefix("--recursive", name) {
				recursive = true
			}
		case len(arg) > 1 && arg[0] == '-':
			if strings.ContainsAny(arg, "rR") {
				recursive = true
			}
		default:
			operands = append(operands, arg)
		}
	}
	return recursive, operands
}

var what = map[string]string{
	keep.Home:       "is the home folder, or a folder that holds it",
	keep.System:     "is the root folder, or a folder the system or another account lives in",
	keep.Drive:      "is on a Windows drive: a folder at the top of the drive, a home folder, or a folder at the top of one",
	keep.Account:    "is where this account keeps keys, logins or the settings and records of its tools",
	keep.Checkout:   "is a Git checkout: the project's files, its history, and any work in it that was never pushed",
	keep.Worktree:   "is a linked Git worktree with uncommitted work in it, or one Git could not vouch for",
	keep.History:    "is Git history: every commit and branch of a repository, pushed or not",
	keep.Checkouts:  "is a folder that holds Git checkouts or worktrees",
	keep.Unsearched: "has too many folders in it to search for Git checkouts before removing it",
}

func message(v keep.Verdict, first string) string {
	var b strings.Builder
	line := func(format string, a ...any) { fmt.Fprintf(&b, format+"\n", a...) }
	line("%s", first)
	if v.Reason == adrift {
		line("rm: The folder this command ran in is gone, so these paths could not be placed and were not checked: %s", v.Path)
		line("rm: Run it again from a folder that exists, or give each path in full.")
		return b.String()
	}
	if v.Reason == fault {
		line("rm: Its own check failed before it could judge these paths: %s", v.Path)
		line("rm: That is a fault in hov-guard, not in the command. Print each path and check it is the folder you meant.")
		line("rm: Then set %s=off on the command you ran to run it unchecked, and report the fault.", switchVar)
		return b.String()
	}
	is := what[v.Reason]
	if len(v.Holds) > 0 {
		is += ": " + strings.Join(v.Holds, ", ") + " and maybe more"
	}
	if v.All {
		line("rm: It names everything in %s, which %s.", v.Path, is)
	} else {
		line("rm: %s %s.", v.Path, is)
	}
	line("rm: If a variable was empty or a path came out wrong, print the path and name the folder you meant.")
	switch {
	case v.Fixed:
		line("rm: This one has no override. If it really is meant, stop and ask the person you work for; do not reach for another rm or another tool.")
	case v.Reason == keep.Worktree:
		line("rm: Check populated submodules and paths marked h, s or S by `git ls-files -v`. Even `git worktree remove %s` can discard edits hidden from status.", v.Path)
		fallthrough
	default:
		line("rm: To remove it on purpose, set %s=%s on the command you ran: it reaches an rm inside a script too. Several folders are separated by ':'.", namedVar, v.Path)
	}
	return b.String()
}

// record appends the refusal to a file on this machine. A refusal inside a script is
// often printed where nobody reads it; this file is where they can be counted.
func record(v keep.Verdict) {
	dir := os.Getenv("XDG_STATE_HOME")
	if !filepath.IsAbs(dir) {
		home, err := os.UserHomeDir()
		if err != nil {
			return
		}
		dir = filepath.Join(home, ".local", "state")
	}
	dir = filepath.Join(dir, "hov-guard")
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
	cwd, _ := os.Getwd()
	entry, err := json.Marshal(map[string]any{
		"time": time.Now().UTC().Format(time.RFC3339), "reason": v.Reason, "path": v.Path, "all": v.All, "cwd": cwd,
	})
	if err == nil {
		f.Write(append(entry, '\n'))
	}
}

// next replaces this process with the next rm: the first one on PATH after this file's
// own folder, as a shell would have found had this file not been there. It runs under
// the name rm, so its messages read as rm's.
func next(args []string) {
	// This file, so the search can pass over it. Where the system cannot say which file
	// is running, the name it was run by is the lead: a path, or the first rm on PATH.
	path, err := os.Executable()
	if err != nil {
		path, _ = exec.LookPath(os.Args[0])
	}
	self, _ := os.Stat(path)
	depth, _ := strconv.Atoi(os.Getenv(depthVar))
	target := ""
	if depth < maxDepth {
		target = find(filepath.SplitList(os.Getenv("PATH")), self)
	}
	// Reached when PATH has no other rm, or when a wrapper further along keeps handing
	// the call back to the front of PATH.
	for _, system := range []string{"/bin/rm", "/usr/bin/rm"} {
		if target == "" && runnable(system, self) {
			target = system
		}
	}
	if target == "" {
		fmt.Fprintln(os.Stderr, "rm: hov-guard found no rm to run")
		os.Exit(127)
	}
	os.Setenv(depthVar, strconv.Itoa(depth+1))
	err = syscall.Exec(target, append([]string{"rm"}, args...), os.Environ())
	if err == syscall.ENOEXEC {
		// A script that names no interpreter: a shell would run it with sh.
		err = syscall.Exec("/bin/sh", append([]string{"sh", target}, args...), os.Environ())
	}
	fmt.Fprintf(os.Stderr, "rm: %s: %v\n", target, err)
	os.Exit(126)
}

// find returns the first runnable rm listed after this file's own folder. An rm listed
// before it has already run and handed the call on. When this file was run by its full
// path and is not on PATH, the whole list is searched.
func find(entries []string, self os.FileInfo) string {
	for i, entry := range entries {
		if info, err := os.Stat(candidate(entry)); err == nil && self != nil && os.SameFile(info, self) {
			entries = entries[i+1:]
			break
		}
	}
	for _, entry := range entries {
		if path := candidate(entry); runnable(path, self) {
			return path
		}
	}
	return ""
}

func candidate(entry string) string {
	if entry == "" {
		entry = "."
	}
	return filepath.Join(entry, "rm")
}

func runnable(path string, self os.FileInfo) bool {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || syscall.Access(path, 1) != nil { // 1: may run it
		return false
	}
	return self == nil || !os.SameFile(info, self)
}
