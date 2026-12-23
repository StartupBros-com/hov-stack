//go:build unix

// Package standin hands a call on from a program that sits ahead of the real one on
// PATH under the same name.
package standin

import (
	"crypto/sha256"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

// MaxDepth is how many times one call may come back before the system's own program runs.
const MaxDepth = 16

// Next replaces this process with the next program of that name: the first one on PATH
// after this file's own folder, as a shell would have found had this file not been
// there. It runs under the same name, so its messages read as its own. depthVar counts
// how many times this stand-in has passed one call on.
func Next(name, depthVar string, args []string) {
	sentVar, call := depthVar+"_SENT", fingerprint(name, args)
	handed, again := cameBack(os.Getenv(sentVar), call)
	target, depth := locate(name, depthVar, handed, again)
	if handed != "" && !again {
		call += "+"
	}
	if target == "" {
		fmt.Fprintf(os.Stderr, "%s: hov-guard found no %s to run\n", name, name)
		os.Exit(127)
	}
	os.Setenv(depthVar, strconv.Itoa(depth+1))
	os.Setenv(sentVar, call+" "+target)
	err := syscall.Exec(target, append([]string{name}, args...), os.Environ())
	if err == syscall.ENOEXEC {
		// A script that names no interpreter: a shell would run it with sh.
		err = syscall.Exec("/bin/sh", append([]string{"sh", target}, args...), os.Environ())
	}
	fmt.Fprintf(os.Stderr, "%s: %s: %v\n", name, target, err)
	os.Exit(126)
}

// Real names the program Next would run, or nothing, and how often this call has
// already been passed on.
func Real(name, depthVar string) (target string, depth int) {
	return locate(name, depthVar, "", false)
}

// fingerprint tells one call from another without putting its arguments in the environment.
func fingerprint(name string, args []string) string {
	sum := sha256.Sum256([]byte(name + "\x00" + strings.Join(args, "\x00")))
	return fmt.Sprintf("%x", sum[:8])
}

// cameBack names the program this same call was last handed to, when it is here again, and
// whether that program has had it twice. Another stand-in or a version manager's shim looks
// from the front of PATH for the next program and finds this file, every time. A tool that
// starts itself again does so once, and gets itself. A call with other arguments is a new
// one, started by the program that ran, and gets the whole search.
func cameBack(sent, call string) (handed string, again bool) {
	before, target, _ := strings.Cut(sent, " ")
	if before == call || before == call+"+" {
		return target, before != call
	}
	return "", false
}

// locate finds the program to run: the next one on PATH or, for a call that was handed to a
// program and is back, that same one, and the one behind it when it is back again.
func locate(name, depthVar, handed string, again bool) (target string, depth int) {
	// This file, so the search can pass over it. Where the system cannot say which file
	// is running, the name it was run by is the lead: a path, or the first on PATH.
	path, err := os.Executable()
	if err != nil {
		path, _ = exec.LookPath(os.Args[0])
	}
	self, _ := os.Stat(path)
	depth, _ = strconv.Atoi(os.Getenv(depthVar))
	entries := filepath.SplitList(os.Getenv("PATH"))
	reached := false
	if past, err := os.Stat(handed); err == nil && depth < MaxDepth {
		if target, reached = findPast(name, entries, past, self); reached && !again {
			target = handed
		}
	}
	if !reached && depth < MaxDepth { // a wrapper may take its own folder off PATH
		target = find(name, entries, self)
	}
	// Reached when PATH has no other, or when a wrapper further along keeps handing the
	// call back to the front of PATH.
	for _, system := range []string{"/bin/" + name, "/usr/bin/" + name} {
		if target == "" && runnable(system, self) {
			target = system
		}
	}
	if target == "" && handed != "" && depth < MaxDepth {
		target = find(name, entries, self)
	}
	return target, depth
}

// findPast returns the first runnable program of that name after the one that sent the
// call back, wherever PATH repeats that one or this file, and whether PATH still has it.
func findPast(name string, entries []string, past, self os.FileInfo) (found string, reached bool) {
	for _, entry := range entries {
		path := candidate(name, entry)
		info, err := os.Stat(path)
		if err != nil {
			continue
		}
		if os.SameFile(info, past) {
			reached = true
		} else if reached && runnable(path, self) {
			return path, true
		}
	}
	return "", reached
}

// find returns the first runnable program of that name listed after this file's own
// folder. One listed before it has already run and handed the call on. When this file
// was run by its full path and is not on PATH, the whole list is searched.
func find(name string, entries []string, self os.FileInfo) string {
	for i, entry := range entries {
		if info, err := os.Stat(candidate(name, entry)); err == nil && self != nil && os.SameFile(info, self) {
			entries = entries[i+1:]
			break
		}
	}
	for _, entry := range entries {
		if path := candidate(name, entry); runnable(path, self) {
			return path
		}
	}
	return ""
}

func candidate(name, entry string) string {
	if entry == "" {
		entry = "."
	}
	return filepath.Join(entry, name)
}

func runnable(path string, self os.FileInfo) bool {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || syscall.Access(path, 1) != nil { // 1: may run it
		return false
	}
	return self == nil || !os.SameFile(info, self)
}
