package main

import (
	"slices"
	"strings"
)

func shortFlag(arg, letters string) bool {
	return strings.HasPrefix(arg, "-") && !strings.HasPrefix(arg, "--") && strings.ContainsAny(arg, letters)
}

func (a *assessment) git(args []string) {
	for len(args) > 0 {
		arg := args[0]
		args = args[1:]
		switch arg {
		case "--no-pager", "--no-optional-locks":
		case "-C", "--git-dir", "--work-tree", "-c", "--config-env":
			if len(args) == 0 {
				a.review("git")
				return
			}
			if arg == "-c" || arg == "--config-env" {
				a.review("git")
			}
			args = args[1:]
		default:
			if strings.HasPrefix(arg, "--git-dir=") || strings.HasPrefix(arg, "--work-tree=") || strings.HasPrefix(arg, "-C") {
				continue
			}
			a.gitVerb(arg, args)
			return
		}
	}
	a.review("git")
}

func (a *assessment) gitVerb(verb string, args []string) {
	opts := options(args)
	switch verb {
	case "status", "ls-files", "rev-parse", "ls-tree":
		return
	case "diff", "log", "show", "diff-tree":
		// Only accept self-contained options before the path separator. An
		// option taking an argument can consume '--' as its value instead.
		for _, arg := range opts {
			if !strings.HasPrefix(arg, "-") {
				continue
			}
			switch arg {
			case "--stat", "--shortstat", "--numstat", "--name-only", "--name-status", "--oneline", "--check", "--cached", "--staged", "--no-ext-diff", "--no-textconv", "--no-color", "--no-patch", "--no-renames", "-p", "-s", "-w":
			default:
				if !strings.HasPrefix(arg, "--format=") && !strings.HasPrefix(arg, "--pretty=") && strings.Trim(arg[1:], "0123456789") != "" {
					a.review("git")
				}
			}
		}
		return
	case "clean":
		dry, force := false, false
		for i := 0; i < len(args); i++ {
			arg := args[i]
			if arg == "--" {
				break
			}
			switch {
			case arg == "-e" || arg == "--exclude":
				i++ // A pattern such as '--dry-run' is not an option.
				if i == len(args) {
					a.review("git")
				}
			case arg == "--dry-run":
				dry = true
			case arg == "--force":
				force = true
			case strings.HasPrefix(arg, "-") && strings.Trim(arg[1:], "dfnxX") == "":
				dry = dry || strings.Contains(arg, "n")
				force = force || strings.Contains(arg, "f")
			case strings.HasPrefix(arg, "-"):
				a.review("git")
			}
		}
		if dry {
			return
		}
		if force {
			a.loss("git_discard")
			return
		}
	case "reset":
		if slices.Contains(opts, "--hard") {
			a.loss("git_discard")
			return
		}
	case "restore":
		staged, worktree := false, false
		for _, arg := range opts {
			staged = staged || arg == "--staged" || shortFlag(arg, "S")
			worktree = worktree || arg == "--worktree" || shortFlag(arg, "W")
		}
		if !staged || worktree {
			a.loss("git_discard")
			return
		}
	case "push":
		if slices.Contains(opts, "--dry-run") || slices.Contains(opts, "-n") {
			break
		}
		for _, arg := range opts {
			if arg == "--delete" || arg == "--mirror" || arg == "--prune" || strings.HasPrefix(arg, "--force") || shortFlag(arg, "fd") {
				a.loss("git_history")
				return
			}
		}
		for _, arg := range args {
			if strings.HasPrefix(arg, "+") || (arg != ":" && strings.HasPrefix(arg, ":")) {
				a.loss("git_history")
				return
			}
		}
	case "checkout", "switch", "branch", "tag":
		for i := 0; i < len(opts); i++ {
			arg := opts[i]
			if verb == "tag" && (arg == "-m" || arg == "--message" || arg == "-F" || arg == "--file") {
				i++
				continue
			}
			// Do not read option arguments (e.g. tag -mdraft) as clusters.
			deletion := (verb == "branch" || verb == "tag") && (arg == "--delete" || arg == "-d" || arg == "-D")
			if deletion || arg == "--force" || arg == "-f" || arg == "--discard-changes" {
				a.loss("git_discard")
				return
			}
		}
		if verb == "checkout" && len(opts) < len(args) {
			a.loss("git_discard")
			return
		}
	case "stash", "worktree":
		if len(opts) > 0 && (verb == "stash" && (opts[0] == "drop" || opts[0] == "clear") || verb == "worktree" && opts[0] == "remove") {
			a.loss("git_discard")
			return
		}
	}
	a.review("git")
}
