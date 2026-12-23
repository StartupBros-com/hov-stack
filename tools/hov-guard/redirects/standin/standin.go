//go:build unix

// Package standin hands a call on from a program that sits ahead of the real one on
// PATH under the same name.
package standin

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
)

// MaxDepth is how many times one call may come back before the system's own program runs.
const MaxDepth = 16

// Next replaces this process with the next program of that name: the first one on PATH
// after this file's own folder, as a shell would have found had this file not been
// there. It runs under the same name, so its messages read as its own. depthVar counts
// how many times this stand-in has passed one call on.
func Next(name, depthVar string, args []string) {
	target, depth := Real(name, depthVar)
	if target == "" {
		fmt.Fprintf(os.Stderr, "%s: hov-guard found no %s to run\n", name, name)
		os.Exit(127)
	}
	os.Setenv(depthVar, strconv.Itoa(depth+1))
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
	// This file, so the search can pass over it. Where the system cannot say which file
	// is running, the name it was run by is the lead: a path, or the first on PATH.
	path, err := os.Executable()
	if err != nil {
		path, _ = exec.LookPath(os.Args[0])
	}
	self, _ := os.Stat(path)
	depth, _ = strconv.Atoi(os.Getenv(depthVar))
	if depth < MaxDepth {
		target = find(name, filepath.SplitList(os.Getenv("PATH")), self)
	}
	// Reached when PATH has no other, or when a wrapper further along keeps handing the
	// call back to the front of PATH.
	for _, system := range []string{"/bin/" + name, "/usr/bin/" + name} {
		if target == "" && runnable(system, self) {
			target = system
		}
	}
	return target, depth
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
