package standin

import (
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path"
	"strings"
	"syscall"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
)

// Next runs the next program of that name: the first one on PATH after this file's own
// folder, as a shell would have found had this file not been there. Windows cannot put
// another program in the place of this one, so this one waits and ends as that one did.
func Next(name, depthVar string, args []string) { Run(name, depthVar, args)() }

// Run is Next for a caller with something left to do once the program has run. It returns
// how to end as the program did.
func Run(name, depthVar string, args []string) (end func()) {
	target := next(name, depthVar, args)
	signal.Notify(make(chan os.Signal, 1), os.Interrupt) // reaches the program as well, which decides
	run := command(target, args)
	run.Stdin, run.Stdout, run.Stderr = os.Stdin, os.Stdout, os.Stderr
	if err := run.Run(); run.ProcessState == nil {
		fmt.Fprintf(os.Stderr, "%s: %s: %v\n", name, target, err)
		return func() { os.Exit(126) }
	}
	return func() { os.Exit(run.ProcessState.ExitCode()) }
}

// command starts a program of Windows itself, and has Git Bash start all others: a script,
// a .cmd, and its own programs.
func command(target string, args []string) *exec.Cmd {
	if path.Ext(target) == ".exe" && !strings.HasPrefix(host.Unix(target), "/usr/") && !strings.HasPrefix(host.Unix(target), "/bin/") {
		return exec.Command(host.Native(target), args...)
	}
	line := `"` + host.Shell() + `" --noprofile --norc -c "exec \"$0\" \"$@\""`
	for _, arg := range append([]string{host.Unix(target)}, args...) {
		line += " " + quoted(arg)
	}
	run := exec.Command(host.Shell())
	run.SysProcAttr = &syscall.SysProcAttr{CmdLine: line}
	return run
}

// quoted keeps Git Bash from taking an argument for a pattern, and from reading one that
// starts with @ as the name of a file with more arguments: it does both with the arguments a
// program of Windows hands it, unless they are in quotes. It leaves the backslashes of
// C:\Users as they are, and reads those in other words as Unix does.
func quoted(arg string) string {
	if len(arg) < 2 || arg[1] != ':' {
		arg = strings.ReplaceAll(arg, `\`, `\\`)
	}
	return `"` + strings.ReplaceAll(arg, `"`, `\"`) + `"`
}

// Named gives the file Git Bash runs under a name.
func Named(path string) string {
	for _, kind := range []string{".exe", "", ".cmd"} {
		if info, err := os.Stat(host.Native(path + kind)); err == nil && info.Mode().IsRegular() {
			return path + kind
		}
	}
	return path
}

func mayRun(string) bool { return true }
