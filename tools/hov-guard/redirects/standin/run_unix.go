//go:build unix

package standin

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"
)

// Next replaces this process with the next program of that name: the first one on PATH
// after this file's own folder, as a shell would have found had this file not been
// there. It runs under the same name, so its messages read as its own. depthVar counts
// how many times this stand-in has passed one call on.
func Next(name, depthVar string, args []string) {
	target := next(name, depthVar, args)
	err := syscall.Exec(target, append([]string{name}, args...), os.Environ())
	if err == syscall.ENOEXEC {
		// A script that names no interpreter: a shell would run it with sh.
		err = syscall.Exec("/bin/sh", append([]string{"sh", target}, args...), os.Environ())
	}
	fmt.Fprintf(os.Stderr, "%s: %s: %v\n", name, target, err)
	os.Exit(126)
}

// Run is Next for a caller with something left to do once the program has run. It returns
// how to end as the program did.
func Run(name, depthVar string, args []string) (end func()) {
	target := next(name, depthVar, args)
	command := func(path string, args ...string) *exec.Cmd {
		return &exec.Cmd{Path: path, Args: args, Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr}
	}
	// A terminal sends these two to the program as well, and it decides what they do.
	// One that was set to be ignored, as nohup does, stays so for both.
	heed := func(to chan os.Signal, signals ...os.Signal) {
		for _, sent := range signals {
			if !signal.Ignored(sent) {
				signal.Notify(to, sent)
			}
		}
	}
	heed(make(chan os.Signal, 1), syscall.SIGINT, syscall.SIGQUIT)
	told := make(chan os.Signal, 4)
	heed(told, syscall.SIGTERM, syscall.SIGHUP)
	run := command(target, append([]string{name}, args...)...)
	err := run.Start()
	if errors.Is(err, syscall.ENOEXEC) {
		run = command("/bin/sh", append([]string{"sh", target}, args...)...)
		err = run.Start()
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s: %s: %v\n", name, target, err)
		return func() { os.Exit(126) }
	}
	go func() {
		for sent := range told {
			run.Process.Signal(sent)
		}
	}()
	run.Wait()
	return func() {
		if status, ok := run.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			signal.Reset(status.Signal())
			syscall.Kill(os.Getpid(), status.Signal())
			time.Sleep(time.Second)
			os.Exit(128 + int(status.Signal()))
		}
		os.Exit(run.ProcessState.ExitCode())
	}
}

// Named gives the file a shell runs under a name.
func Named(path string) string { return path }

func mayRun(path string) bool { return syscall.Access(path, 1) == nil } // 1: may run it
