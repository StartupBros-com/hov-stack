package main

import (
	"cmp"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"
)

// launch says how to find the program that a launcher runs.
type launch struct {
	verb string // the word in front of that program: `uv run`. Without it, as in `uv pip`, none is run.
	far  bool   // words of its own come first, so any of its words may be the program
	text bool   // one of its words can be a whole command
	box  bool   // the program does not have the files that are here
	skip string // why the stand-in is not the rm that is found there
}

var (
	ownPath = "it runs in a process that has a PATH of its own"

	// launchers run the program named further along in their own words. The package runners and
	// source are in the list for the house rules only: decide.go reads those itself.
	launchers = map[string]launch{
		"npx": {}, "pnpx": {}, "bunx": {}, "pnpm": {}, "npm": {}, "yarn": {}, "bun": {}, "source": {}, ".": {},

		"uv": {verb: "run"}, "uvx": {}, "pipx": {verb: "run"}, "poetry": {verb: "run"}, "pipenv": {verb: "run"}, "pdm": {verb: "run"},
		"hatch": {verb: "run"}, "pixi": {verb: "run"}, "conda": {verb: "run"}, "mamba": {verb: "run"}, "micromamba": {verb: "run"},
		"bundle": {verb: "exec"}, "rbenv": {verb: "exec"}, "pyenv": {verb: "exec"}, "asdf": {verb: "exec"},
		"mise": {verb: "exec x", far: true}, "direnv": {verb: "exec", far: true}, "devbox": {verb: "run"}, "flox": {verb: "activate"},
		"nix": {verb: "develop shell run", far: true, text: true}, "nix-shell": {text: true}, "fish": {text: true},

		"doppler": {verb: "run"}, "op": {verb: "run"}, "infisical": {verb: "run"}, "teller": {verb: "run"}, "dotenvx": {verb: "run"}, "dotenv": {},
		"cross-env": {far: true}, "sops": {verb: "exec-env", far: true, text: true}, "chamber": {verb: "exec", far: true},
		"aws-vault": {verb: "exec", far: true}, "envchain": {far: true},

		"flock": {far: true, text: true}, "watch": {far: true, text: true}, "parallel": {far: true, text: true}, "script": {far: true, text: true},
		"chronic": {far: true}, "unbuffer": {far: true}, "strace": {far: true}, "ltrace": {far: true}, "perf": {verb: "stat record trace", far: true},
		"unshare": {far: true}, "setpriv": {far: true}, "taskset": {far: true}, "chrt": {far: true}, "prlimit": {far: true},
		"caffeinate": {far: true}, "retry": {far: true, text: true}, "entr": {far: true}, "hyperfine": {text: true}, "concurrently": {text: true},
		"runuser":     {far: true, text: true, skip: ownPath},
		"sg":          {far: true, text: true},
		"systemd-run": {far: true, skip: ownPath},
		"tmux":        {far: true, text: true, skip: ownPath},
		"screen":      {far: true, text: true, skip: ownPath},
		"bwrap":       {far: true, box: true},
		"firejail":    {far: true, box: true},

		"docker": {verb: "run", far: true, box: true}, "podman": {verb: "run", far: true, box: true}, "nerdctl": {verb: "run", far: true, box: true},
		"docker-compose": {verb: "run", far: true, box: true}, "podman-compose": {verb: "run", far: true, box: true},
		"heroku": {verb: "run run:detached", far: true, text: true, box: true}, "compute-pool": {verb: "each run", far: true},
	}
)

// beforeProgram are the words of a launcher that the program, or another option, follows.
var beforeProgram = map[string]bool{
	"exec": true, "run": true, "dlx": true, "x": true, "tool": true, "-y": true, "--yes": true,
	"-q": true, "--quiet": true, "-s": true, "--silent": true, "-r": true, "--recursive": true,
}

// launched finds the words of a launcher that may be the program it runs: the first plain
// word, or one that may be an option's value instead. `npm view acme` runs no acme.
func launched(words []string) (at []int) {
	for i, w := range words {
		switch {
		case i > 0 && words[i-1] == "--":
			return append(at, i)
		case beforeProgram[w] || strings.HasPrefix(w, "-"):
		case i > 0 && strings.HasPrefix(words[i-1], "-") && !beforeProgram[words[i-1]] || w == "workspace" || i > 0 && words[i-1] == "workspace":
			at = append(at, i)
		default:
			return append(at, i)
		}
	}
	return at
}

// The words of its own that a launcher can have in front of a program, at most.
const ownWords = 40

// programs finds the words that may be the program, in what a launcher is handed.
func (l launch) programs(words []string) (at []int) {
	from := 0
	if l.verb != "" {
		for from < len(words) && !slices.Contains(strings.Fields(l.verb), words[from]) {
			if !strings.HasPrefix(words[from], "-") && !beforeProgram[words[from]] && words[from] != "compose" && words[from] != "container" && (from == 0 || !strings.HasPrefix(words[from-1], "-")) {
				return nil // `uv pip list`
			}
			from++
		}
		from++
	}
	if from >= len(words) {
		return nil
	}
	if !l.far {
		for _, i := range launched(words[from:]) {
			at = append(at, from+i)
		}
		return at
	}
	for i := from; i < min(len(words), from+ownWords); i++ {
		switch w := words[i]; {
		case i > from && words[i-1] == "--":
			return append(at, i)
		case w == "" || strings.HasPrefix(w, "-") || strings.ContainsAny(w, " \t\n="):
		default:
			if at = append(at, i); judged(w) {
				return at
			}
		}
	}
	return at
}

var (
	// onFiles are programs that lose nothing but files and disks of the system they run on.
	onFiles = set("rm find dd cp ddrescue mv chmod chown chgrp rsync git lvm lvreduce lvresize diskutil btrfs")
	// further are the programs with a rule in decide.go that reach something else, and are in no list of
	// their own.
	further = set("terraform tofu hcloud gh supabase rimraf dropdb kubectl oc k3s microk8s mongosh mongo mongorestore curl wget glab http https xh xhs ansible su eval")
)

// offline is a container or a sandbox with no network, which reaches nothing.
var offline = regexp.MustCompile(` --(?:unshare-net|unshare-all|net(?:work)?[= ]none) `)

func filesOnly(name string) bool {
	return onFiles[name] || diskTools[name] || diskEditors[name] != nil || hasStorage(name) || strings.HasPrefix(name, "mkfs.") ||
		interpreter.MatchString(name) || winTools[name]
}

// reaches reports a program with a rule here for what it does away from this system's files.
func reaches(name string) bool {
	return further[name] || senders[name] || providers[name] != nil || isSQLClient(name) || redisClients[name] || dockerLike[name] != ""
}

// judged reports a program that has a rule here, or runs another one.
func judged(program string) bool {
	name := program[strings.LastIndex(program, "/")+1:]
	_, wraps := wrappers[name]
	_, starts := launchers[name]
	starts = starts && name != "." // the folder in `direnv exec .`
	return wraps || starts || shells[name] || winShells[name] || filesOnly(name) || reaches(name)
}

// starts judges what a launcher runs, as if it had been typed without it.
func (d *decider) starts(st *syntax.Stmt, c *syntax.CallExpr, run running, sh *shell) {
	how, ok := launchers[run.name]
	if !ok && !judged(run.name) && !ofThisMachine[run.name] {
		// Behind -- of a tool that nothing here knows, a program with a rule is most likely run.
		i := slices.IndexFunc(run.args, func(a word) bool { return a.known && a.text == "--" }) + 1
		if ok = i > 0 && i < len(run.args) && run.args[i].known && judged(run.args[i].text); ok {
			run.args, run.raw = run.args[i:], run.raw[i:]
		}
	}
	if !ok || runners[run.name] || run.name == "source" || run.name == "." || sh.depth >= maxDepth || len(run.raw) != len(run.args) {
		return
	}
	in := *sh
	in.depth++
	in.cwd = run.cwd
	next := running{cwd: run.cwd, skip: cmp.Or(run.skip, how.skip), piped: run.piped, inside: true, other: run.other, away: run.away, boxed: run.boxed || how.box}
	if next.boxed && !d.box {
		d.box = true
		defer func() { d.box = false }()
	}
	words := plain(run.args)
	if line := " " + strings.Join(words, " ") + " "; how.box && offline.MatchString(line) && !strings.Contains(line, " --share-net ") {
		return
	}
	for _, i := range how.programs(words) {
		if dockerLike[run.name] != "" {
			d.boxed(st, c, run, len(words)-i, sh)
			continue
		}
		d.program(st, c, run.args[i:], run.raw[i:], next, &in)
	}
	if !how.text {
		return
	}
	for _, text := range words {
		if strings.ContainsAny(text, " \t\n") && isScript(text) {
			d.inside(&in, func(in *shell) {
				in.prefix = next.skip
				d.script(text, in)
			})
		}
	}
}

// plain gives the words that are written out, and "" for the others.
func plain(args []word) []string {
	words := make([]string, len(args))
	for i, a := range args {
		if a.known && !a.all {
			words[i] = a.text
		}
	}
	return words
}

// isScript reports text that a shell can read. What a launcher is handed can also be a title.
func isScript(text string) bool {
	_, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(text), "")
	return err == nil
}
