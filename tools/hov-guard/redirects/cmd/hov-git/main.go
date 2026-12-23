//go:build unix

// hov-git is a stand-in for git. Installed under the name git in the folder that holds
// the rm stand-in, it is reached by a script that calls git and by every script that
// script starts. Before a command that can throw away changes no commit holds, it has
// scripts/work-copies.py copy that checkout, and prints how to get the copy back.
// Whatever happens to the copy, git then runs with its arguments unchanged.
//
// A few commands erase what every other loss is recovered from, or what no copy holds:
// a prune of every age, an emptied reflog, a push that makes the remote match this
// clone, a clean that takes ignored files. For those it asks git what would go, and
// refuses the ones that lose something.
package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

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
		// A reader of standard error that has gone must not end this process.
		signal.Notify(make(chan os.Signal, 1), syscall.SIGPIPE)
		c := resolve(args)
		lost, files := c.erases()
		if lost != nil {
			refuse(lost)
		}
		if copied := before(c); copied {
			// Another agent may have written something while the copy was made.
			if lost, _ = c.erases(); lost != nil {
				refuse(lost)
			}
		} else if files {
			refuse(ignoredLoss("", "It would delete ignored files that no commit holds, and no work copy of them could be made first."))
		}
	}
	standin.Next("git", depthVar, args)
}

// resolve reads a call, and an alias as what it stands for.
func resolve(args []string) call {
	c := read(args)
	for range 5 { // an alias may name another alias
		if c.command == "" || own[c.command] {
			break
		}
		words := split(ask(c.global, "config", "--get", "alias."+c.command))
		if len(words) == 0 || strings.HasPrefix(words[0], "!") {
			break
		}
		c = read(append(append(append([]string{}, c.global...), words...), c.rest...))
	}
	return c
}

// split cuts an alias into words the way git does: at spaces, but for those in quotes or
// after a backslash.
func split(alias string) (words []string) {
	var word strings.Builder
	var quote rune
	inWord, escaped := false, false
	for _, r := range alias {
		switch {
		case escaped:
			word.WriteRune(r)
			escaped = false
		case r == '\\' && quote != '\'':
			inWord, escaped = true, true
		case quote != 0:
			if r == quote {
				quote = 0
			} else {
				word.WriteRune(r)
			}
		case r == '\'' || r == '"':
			inWord, quote = true, r
		case strings.ContainsRune(" \t\r\n", r):
			if inWord {
				words = append(words, word.String())
				word.Reset()
			}
			inWord = false
		default:
			inWord = true
			word.WriteRune(r)
		}
	}
	if inWord {
		words = append(words, word.String())
	}
	return words
}

// before copies the checkout this call could take changes from, and reports a copy that
// was made. Nothing that goes wrong here may hold git back.
func before(c call) (copied bool) {
	defer func() { _ = recover() }()
	loses, ignored, tree := c.discards()
	if !loses {
		return false
	}
	at := c.global
	if tree != "" {
		at = append(append([]string{}, at...), "-C", worktree(ask(at, "worktree", "list", "--porcelain"), tree))
	}
	top := ask(at, "rev-parse", "--show-toplevel")
	if top == "" || temporary(top) {
		return false
	}
	return copyFirst(top, ignored)
}

// worktree is the folder `git worktree remove` takes for name: the one worktree whose
// path ends in it, else the path itself.
func worktree(list, name string) string {
	var found []string
	for _, line := range strings.Split(list, "\n") {
		path, ok := strings.CutPrefix(line, "worktree ")
		if ok && !filepath.IsAbs(name) && strings.HasSuffix(path, "/"+strings.TrimSuffix(name, "/")) {
			found = append(found, path)
		}
	}
	if len(found) == 1 {
		return found[0]
	}
	return name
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

// copyFirst has the copier save a checkout, and reports that there is a way back.
func copyFirst(top string, ignored bool) bool {
	saver := os.Getenv("HOV_GUARD_SAVER")
	for _, config := range []string{os.Getenv("CLAUDE_CONFIG_DIR"), filepath.Join(os.Getenv("HOME"), ".claude")} {
		if path := filepath.Join(config, "scripts", "work-copies.py"); saver == "" && config != "" && exists(path) {
			saver = path
		}
	}
	if !exists(saver) {
		return false // this machine keeps no work copies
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
	return err == nil && strings.Contains(string(said), "To get them back: ")
}

func exists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}
