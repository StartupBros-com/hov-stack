//go:build unix

// hov-git is a stand-in for git. Installed under the name git in the folder that holds
// the rm stand-in, it is reached by a script that calls git and by every script that
// script starts. Before a command that can throw away changes no commit holds, it has
// scripts/work-copies.py copy that checkout, and prints how to get the copy back. It
// refuses nothing: whatever happens to the copy, git runs with its arguments unchanged.
package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/standin"
)

const (
	switchVar = "HOV_GUARD_GIT"       // "off" hands every call straight to the next git
	depthVar  = "HOV_GUARD_GIT_DEPTH" // how many times this stand-in has passed one call on
)

var (
	patience = 20 * time.Second // for the copy; git runs when it is over

	// everywhere is set when the tests build this program: every folder they work in is
	// a temporary one, and a checkout in a temporary folder is not copied.
	everywhere string
)

func main() {
	args := os.Args[1:]
	if os.Getenv(switchVar) != "off" {
		before(args)
	}
	standin.Next("git", depthVar, args)
}

// before copies the checkout this call could take changes from.
func before(args []string) {
	defer func() { _ = recover() }() // nothing that goes wrong here may hold git back
	c := read(args)
	for range 5 { // an alias may name another alias
		if c.command == "" || own[c.command] {
			break
		}
		words := strings.Fields(ask(c.global, "config", "--get", "alias."+c.command))
		if len(words) == 0 || strings.HasPrefix(words[0], "!") {
			return
		}
		c = read(append(append(append([]string{}, c.global...), words...), c.rest...))
	}
	loses, ignored, tree := c.discards()
	if !loses {
		return
	}
	at := c.global
	if tree != "" {
		at = append(append([]string{}, at...), "-C", tree)
	}
	top := ask(at, "rev-parse", "--show-toplevel")
	if top == "" || (everywhere == "" && keep.Here().Temporary(top)) {
		return
	}
	copyFirst(top, ignored)
}

// ask runs the real git and returns what it printed, or nothing when it fails.
func ask(global []string, args ...string) string {
	git, _ := standin.Real("git", depthVar)
	if git == "" {
		return ""
	}
	ctx, stop := context.WithTimeout(context.Background(), patience)
	defer stop()
	out, err := exec.CommandContext(ctx, git, append(append([]string{}, global...), args...)...).Output()
	if err != nil {
		return ""
	}
	return strings.TrimSuffix(string(out), "\n")
}

func copyFirst(top string, ignored bool) {
	saver := os.Getenv("HOV_GUARD_SAVER")
	if saver == "" {
		config := os.Getenv("CLAUDE_CONFIG_DIR")
		if config == "" {
			config = filepath.Join(os.Getenv("HOME"), ".claude")
		}
		saver = filepath.Join(config, "scripts", "work-copies.py")
	}
	if _, err := os.Stat(saver); err != nil {
		return // this machine keeps no work copies
	}
	args := []string{"-IB", saver, "save", "--worktree", top}
	if ignored {
		args = append(args, "--ignored")
	}
	ctx, stop := context.WithTimeout(context.Background(), patience)
	defer stop()
	run := exec.CommandContext(ctx, "python3", args...)
	run.Env = append(os.Environ(), switchVar+"=off")
	run.WaitDelay = time.Second
	said, err := run.CombinedOutput()
	// What git prints on standard output belongs to the caller.
	os.Stderr.Write(said)
	if err != nil {
		fmt.Fprintf(os.Stderr, "hov-guard: the changed files in %s were not copied before this git command (%v)\n", top, err)
	}
}
