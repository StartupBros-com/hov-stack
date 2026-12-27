package main

import (
	"bytes"
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
)

// In Claude Code and omp every shell finds the stand-ins first. In Codex and agy a command
// has to bring them, and it brings them when it hands something a script that names a
// program with a stand-in, or one that starts a further script. Where nobody can say what
// script that is, it brings them too: a line too many costs little.

var (
	scriptFiles = set(".sh .bash .zsh .ksh .fish .mk .py .js .mjs .cjs .ts .mts .cts .tsx .jsx .rb .pl .php")
	// startsMore is what starts a further script, in the text of one.
	startsMore = regexp.MustCompile(`\.sh\b|\b(?:ba|z|da|k)?sh\b|\b(?:source|make|MAKE|include|npm|pnpm|yarn)\b|` +
		`\b(?:python[\d.]*|node|bun|tsx|ts-node|deno|ruby|perl|php)\b[^\n;&|]*\.(?:py|[mc]?[jt]s|rb|pl|php)\b`)
	makers = set("make gmake just")
	// These only store or show what they are given. Git runs scripts of its own, never those.
	keepers = set("git gh chmod chown cp mv rm touch ln mkdir tee sed tar curl")
)

var toolNames = sync.OnceValue(func() *regexp.Regexp {
	names := append(slices.Collect(maps.Keys(cloudTools)), "git", "rm")
	return regexp.MustCompile(`\b(?:` + strings.Join(names, "|") + `)\b`)
})

func namesTool(text string) bool {
	return toolNames().MatchString(text) || startsMore.MatchString(text)
}

// script is the text of a file, when it is one that something could run.
func script(path string) (text string, ok bool) {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > 1<<20 {
		return "", false
	}
	raw, err := os.ReadFile(path)
	if err != nil || bytes.IndexByte(raw[:min(len(raw), 8<<10)], 0) >= 0 {
		return "", false
	}
	return string(raw), true
}

// nearest is the first of these files in the folder or in one above it.
func nearest(dir string, names ...string) string {
	for ; filepath.IsAbs(dir); dir = filepath.Dir(dir) {
		for _, name := range names {
			if path := filepath.Join(dir, name); isRegular(path) {
				return path
			}
		}
		if dir == "/" {
			break
		}
	}
	return ""
}

func isRegular(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.Mode().IsRegular()
}

// callsTools reports a program that needs the stand-ins brought.
func (d *decider) callsTools(st *syntax.Stmt, run running, sh *shell) bool {
	if run.away || run.boxed || keepers[run.name] || spare.Reads(sh.written(st)) || run.name != "find" && spare.Reads(run.name+" x") {
		return false
	}
	args := d.spelled(run)
	at := func(path string) string {
		if filepath.IsAbs(path) || run.cwd == "" {
			return path
		}
		return filepath.Join(run.cwd, path)
	}
	typed := func() bool { // what it reads from standard input is written out in the command
		r := stdinDocument(d.redirs(st, sh))
		return r != nil && (r.Hdoc != nil || r.Op == syntax.WordHdoc)
	}
	runs := func(path string) bool { // a script that is not there yet can be written on the way
		text, ok := script(at(path))
		return !ok || namesTool(text)
	}
	switch {
	case shells[run.name]:
		for len(args) > 0 && len(args[0]) > 1 && (args[0][0] == '-' || args[0][0] == '+') {
			option := args[0]
			args = args[1:]
			switch {
			case option == "--rcfile" || option == "--init-file" || option[1] != '-' && strings.ContainsAny(option, "oO"):
				args = args[min(1, len(args)):]
			case option[1] == '-':
			case strings.Contains(option, "c"):
				return false // read like the rest of the command
			case strings.Contains(option, "s"):
				return !typed()
			}
		}
		if len(args) == 0 || args[0] == "-" {
			return !typed()
		}
		return runs(args[0])
	case run.name == "." || run.name == "source":
		return len(args) > 0 && runs(args[0])
	case makers[run.name]:
		dir, file := run.cwd, ""
		for len(args) > 0 {
			if value, rest, ok := valueOption(args, "-C", "--directory", "--working-directory"); ok {
				dir, args = at(value), rest
			} else if value, rest, ok := valueOption(args, "-f", "--file", "--makefile", "--justfile"); ok {
				file, args = value, rest
			} else {
				args = args[1:]
			}
		}
		switch {
		case file != "":
			file = at(file)
		case run.name == "just":
			file = nearest(dir, "justfile", "Justfile", ".justfile")
		default:
			for _, name := range []string{"GNUmakefile", "makefile", "Makefile"} {
				if path := filepath.Join(dir, name); file == "" && isRegular(path) {
					file = path
				}
			}
		}
		text, ok := script(file)
		return !ok || namesTool(text)
	case runners[run.name]:
		if packageRuns(args, run.cwd, at) {
			return true
		}
	case interpreter.MatchString(run.name):
		if code := d.code(st, run, sh, hashed(run.name)); code != "" {
			return toolNames().MatchString(code)
		}
		if !slices.ContainsFunc(args, func(arg string) bool { return arg[:min(1, len(arg))] != "-" }) && !strings.Contains(strings.Join(args, " "), "-version") {
			return !typed()
		}
	case run.file != "":
		if text, ok := script(at(run.file)); ok && namesTool(text) {
			return true
		} else if _, err := os.Stat(at(run.file)); err != nil {
			return true
		}
	}
	// Any other program: what it is given can be a script, or a program that is given one.
	interprets, found := interpreter.MatchString(run.name), false
	for i, arg := range args {
		if strings.HasPrefix(arg, "-") {
			_, value, ok := strings.Cut(arg, "=")
			if !ok {
				continue
			}
			arg = value
		}
		if strings.ContainsRune(arg, elsewhere) {
			if interprets && !found {
				return true
			}
			continue
		}
		text, ok := script(at(arg))
		listed := scriptFiles[filepath.Ext(arg)]
		if ok && (listed || strings.HasPrefix(text, "#!")) {
			found = true
			if namesTool(text) {
				return true
			}
		} else if _, err := os.Stat(at(arg)); listed && interprets && err != nil {
			return true
		}
		if base := filepath.Base(arg); !interprets && (shells[base] || makers[base] || runners[base] || interpreter.MatchString(base)) {
			run.name, run.file, run.args, run.raw = base, "", run.args[i+1:], run.raw[i+1:]
			return d.callsTools(st, run, sh)
		}
	}
	return false
}

// packageRuns reports a package manager that is asked for a script of package.json which
// names such a program, or calls another one that does.
func packageRuns(args []string, cwd string, at func(string) string) bool {
	dir, asked, spread := cwd, []string{}, false
	for len(args) > 0 {
		if value, rest, ok := valueOption(args, "-C", "--dir", "--cwd", "--prefix"); ok {
			dir, args = at(value), rest
			continue
		}
		if _, rest, ok := valueOption(args, "--filter", "-F", "--workspace"); ok {
			spread, args = true, rest
			continue
		}
		switch word := args[0]; {
		case word == "-r" || word == "--recursive" || word == "-w" || strings.HasPrefix(word, "--workspace"):
			spread = true
		case !strings.HasPrefix(word, "-") && len(asked) < 2: // run build, or test
			asked = append(asked, word)
		}
		args = args[1:]
	}
	if len(asked) == 0 {
		return false
	}
	switch asked[0] {
	case "exec", "dlx", "x":
		return false // the program behind it is looked at like any other
	case "i", "ci", "add":
		asked = []string{"install"}
	case "run", "run-script":
		if spread {
			return true // in packages that are not looked for
		}
	}
	if asked[0] == "install" {
		asked = append(asked, "prepare")
	}
	var pack struct {
		Scripts map[string]string `json:"scripts"`
	}
	text, _ := script(nearest(dir, "package.json"))
	if json.Unmarshal([]byte(text), &pack) != nil {
		return dir == ""
	}
	for more := true; more; {
		more = false
		for name, line := range pack.Scripts {
			plain := strings.TrimPrefix(strings.TrimPrefix(name, "pre"), "post")
			if slices.Contains(asked, name) || slices.Contains(asked, plain) {
				if toolNames().MatchString(line) || startsMore.MatchString(line) && !onlyPackage.MatchString(line) {
					return true
				}
				asked, more = append(asked, strings.Fields(line)...), true
				delete(pack.Scripts, name)
			}
		}
	}
	return false
}

// onlyPackage is a script that does no more than call others of the same package.
var onlyPackage = regexp.MustCompile(`^(?:\s*(?:npm|pnpm|yarn)(?: run)? [\w:.-]+(?: (?:-s|--silent|--))*\s*(?:&&|;|$))+$`)
