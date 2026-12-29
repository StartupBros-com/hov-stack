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
	keys bool   // its words are typed one after the other: `tmux send-keys ls Enter 'rm x' Enter`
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
		"tmux":        {far: true, text: true, keys: true, skip: ownPath},
		"screen":      {far: true, text: true, keys: true, skip: ownPath},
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

// from gives the place behind the word that says a program follows, -1 when none does: `uv pip list`.
func (l launch) from(words []string) int {
	if l.verb == "" {
		return 0
	}
	for i, w := range words {
		switch {
		case slices.Contains(strings.Fields(l.verb), w):
			return i + 1
		case strings.HasPrefix(w, "-") || beforeProgram[w] || w == "compose" || w == "container" || i > 0 && strings.HasPrefix(words[i-1], "-"):
		default:
			return -1
		}
	}
	return -1
}

// programs finds the words that may be the program, in what a launcher is handed.
func (l launch) programs(words []string) (at []int) {
	if !l.far {
		return launched(words)
	}
	for i, w := range words[:min(len(words), ownWords)] {
		switch {
		case i > 0 && words[i-1] == "--":
			return append(at, i)
		case w == "" || strings.HasPrefix(w, "-") || strings.ContainsAny(w, " \t\n="):
		case !l.keys && onlyShown(words, i):
			return append(at, i)
		default:
			at = append(at, i)
		}
	}
	return at
}

// prints are programs that show the words they are given, or look for them.
var prints = set("echo printf grep egrep fgrep rg cat ls which whereis man")

// onlyShown reports that the words behind this one are text to it: `flock x echo rm -rf /`. No other
// name says so, because a service, a session or a lock can be called `test` or `rails` too.
func onlyShown(words []string, i int) bool {
	return (prints[words[i]] || words[i] == "git" && i > 0 && !strings.HasPrefix(words[i-1], "-")) &&
		!slices.ContainsFunc(words[i:], func(w string) bool { return w != "" && strings.Trim(w, ";&|") == "" })
}

// shown blanks the words of tmux that are a title or a message and never run, up to the next `;`.
func shown(words []string) {
	starts, shows := true, false
	for i, w := range words {
		last := strings.HasSuffix(w, ";")
		if starts && !strings.HasPrefix(w, "-") && (i == 0 || !slices.Contains([]string{"-L", "-S", "-f"}, words[i-1])) {
			starts = false
			shows = w == "renamew" || w == "setb" || len(w) > 4 && slices.ContainsFunc([]string{"rename-window", "rename-session", "display-message", "set-buffer"},
				func(verb string) bool { return strings.HasPrefix(verb, w) })
		}
		if shows {
			words[i] = ""
		}
		if last {
			starts, shows = true, false
		}
	}
}

var (
	// onFiles are programs that lose nothing but files and disks of the system they run on.
	onFiles = set("rm find dd cp ddrescue mv chmod chown chgrp rsync git lvm lvreduce lvresize diskutil btrfs")
	// further are the programs with a rule in decide.go that reach something else, and are in no list of
	// their own.
	further = set("terraform tofu hcloud gh supabase rimraf dropdb pg_dropcluster kubectl oc k3s microk8s mongosh mongo mongorestore curl wget glab http https xh xhs ansible su eval")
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
	if len(run.raw) != len(run.args) || runners[run.name] || run.name == "source" || run.name == "." {
		return
	}
	if sh.depth >= maxDepth {
		if ok {
			d.lose(sh.written(st), sh.skipReason())
		}
		return
	}
	words := plain(run.args)
	if run.name == "tmux" {
		shown(words)
	}
	from := how.from(words)
	if !ok {
		// Behind -- of a tool that nothing here knows, a program with a rule is most likely run.
		from = slices.Index(words, "--") + 1
		if from == 0 || from == len(words) || !judged(words[from]) || judged(run.name) || ofThisMachine[run.name] || prints[run.name] {
			return
		}
	}
	if from < 0 || from >= len(words) {
		return
	}
	line := " " + strings.Join(words, " ") + " "
	cut := how.box && offline.MatchString(line) && !strings.Contains(line, " --share-net ")
	if cut && dockerLike[run.name] == "" {
		return
	}
	in := *sh
	in.depth++
	in.cwd = run.cwd
	next := running{cwd: run.cwd, skip: cmp.Or(run.skip, how.skip), piped: run.piped, inside: true, other: run.other, away: run.away, boxed: run.boxed || how.box}
	if next.boxed {
		defer func(box, apart bool, in *container, purpose []string) {
			d.box, d.apart, d.within, d.purpose = box, apart, in, purpose
		}(d.box, d.apart, d.within, d.purpose)
		if d.box = true; how.box {
			d.apart, d.within = d.remotely(), nil
		}
	}
	if d.launched == nil {
		d.launched = map[*syntax.Word]bool{}
		defer func() { d.launched = nil }()
	}
	first := func(i int) bool { // one launcher in another gives the same word more than once
		was := d.launched[run.raw[i]]
		d.launched[run.raw[i]] = true
		return !was
	}
	entry, starter, starterRaw := len(words), word{}, &syntax.Word{}
	if i := slices.IndexFunc(words, func(w string) bool { return strings.HasPrefix(w, "--entrypoint=") }); i >= 0 {
		entry, starter = i, word{text: strings.TrimPrefix(words[i], "--entrypoint="), known: true}
	}
	if i := slices.Index(words, "--entrypoint") + 1; i > 0 && i < len(words) {
		entry, starter, starterRaw = i, run.args[i], run.raw[i]
	}
	compose := slices.Contains(words[:from], "compose") || strings.HasSuffix(run.name, "-compose")
	for _, i := range slices.Backward(how.programs(words[from:])) { // the likeliest is the last
		if i += from; strings.ContainsAny(words[i], " \t\n") || !first(i) {
			continue // a whole command is read below
		}
		if dockerLike[run.name] != "" {
			own, seen := run, d.launched
			if i > entry { // --entrypoint sh image -c '...': any later word may be the image
				own.args = slices.Insert(slices.Clone(run.args), i+1, starter)
				own.raw = slices.Insert(slices.Clone(run.raw), i+1, starterRaw)
				d.launched = nil // --entrypoint flock image x rm ... starts one of the words behind it
			}
			within := d.container(own, len(words)-i, compose, sh)
			within.offline = cut
			d.boxed(st, c, own, len(words)-i, within, sh)
			d.launched = seen
		} else {
			d.program(st, c, run.args[i:], run.raw[i:], next, &in)
		}
	}
	if !how.text {
		return
	}
	for i, text := range words[from:] {
		if !how.keys && onlyShown(words[from:], i) {
			return
		}
		if strings.ContainsAny(text, " \t\n") && first(from+i) && isScript(text) {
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
