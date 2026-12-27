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
	// Not on its command line: there Git Bash takes a word for a pattern, @x for a file with
	// more words, and the backslash at the end of C:\a\ for a part of the next one.
	words := make([]string, 0, len(args)+1)
	for _, word := range append([]string{host.Unix(target)}, args...) {
		words = append(words, "'"+strings.ReplaceAll(word, "'", `'\''`)+"'")
	}
	// Git Bash makes C:\...\v9 of /v9 for a program of Windows. These words are what the caller
	// meant, so it leaves alone whatever starts like one of them.
	keep := []string{}
	if set := os.Getenv("MSYS2_ARG_CONV_EXCL"); set != "" {
		keep = append(keep, set)
	}
	for _, word := range args {
		if start, _, _ := strings.Cut(word, ";"); start != "" && strings.Contains(word, "/") {
			keep = append(keep, start)
		}
	}
	run := exec.Command(host.Shell())
	// A script written for Git Bash calls sed and the like, which only its own shells have on PATH.
	run.Env = append(os.Environ(), "HOV_GUARD_WORDS="+strings.Join(words, " "), "MSYS2_ARG_CONV_EXCL="+strings.Join(keep, ";"), "PATH="+os.Getenv("PATH")+";"+host.Native("/usr/bin"))
	run.SysProcAttr = &syscall.SysProcAttr{CmdLine: `"` + host.Shell() + `" --noprofile --norc -c "eval \"set -- $HOV_GUARD_WORDS\"; unset HOV_GUARD_WORDS; exec \"$@\""`}
	return run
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
