package main

import (
	"bytes"
	"encoding/json"
	"io"
	"maps"
	"regexp"
	"slices"
	"strings"
	"sync"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
)

// In Claude Code and omp every shell finds the stand-ins first. In Codex and agy a command
// has to bring them, and it brings them when it hands something a script that names a
// program with a stand-in, or one that starts a further script. Where nobody can say what
// script that is, it brings them too: a line too many costs little.

var (
	scriptFiles = set(".sh .bash .zsh .ksh .fish .mk .py .js .mjs .cjs .ts .mts .cts .tsx .jsx .rb .pl .php")
	// startsMore is what starts a further script, in the text of one.
	startsMore = regexp.MustCompile(`\.sh\b|\b(?:ba|z|da|k)?sh\b|\b(?:source|make|MAKE|RM|include|npm|pnpm|yarn)\b|` +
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

// heard is the text of a script for a shell, the folder it runs in, and its file if it has one.
type heard struct{ cwd, text, file string }

// names reports a script that names a tool. Where somebody asks for the scripts themselves, it
// hands this one over instead, and the search goes on.
func (d *decider) names(cwd, text, file string) bool {
	if d.hears == nil {
		return namesTool(text)
	}
	select {
	case d.hears <- heard{cwd, text, file}:
	default:
		d.calls.Store(true) // more than are looked at
	}
	return false
}

// scriptsAtMost is how much of them is read for one command, about a tenth of a second.
const scriptsAtMost = 512 << 10

// scriptText is the text of a file, when it is one that something could run. A command with
// more of them than can be read in time brings the stand-ins unread.
func (d *decider) scriptText(path string) (text string, ok bool) {
	if texts := d.wrote[filepath.Clean(path)]; len(texts) > 0 {
		return strings.Join(texts, "\n"), true
	}
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || d.calls.Load() {
		return "", false
	}
	f, err := os.Open(path)
	if err != nil {
		return "", false
	}
	defer f.Close()
	head := make([]byte, 8<<10)
	n, _ := io.ReadFull(f, head)
	if bytes.IndexByte(head[:n], 0) >= 0 {
		return "", false
	}
	if d.scripts.Add(info.Size()) > scriptsAtMost {
		d.calls.Store(true)
		return "", false
	}
	rest, err := io.ReadAll(io.LimitReader(f, scriptsAtMost))
	text = string(head[:n]) + string(rest)
	if winSaves.MatchString(text) {
		d.saves.Store(true)
	}
	if strings.HasPrefix(text, "#!") { // names what runs this one
		_, text, _ = strings.Cut(text, "\n")
	}
	return text, err == nil
}

// fileTexts is what a file of SQL or of code holds when the command gets to it. That is more
// than one text when the command may have written it by then, or may not.
func (d *decider) fileTexts(cwd, file string) []string {
	if !filepath.IsAbs(file) {
		if cwd == "" || file == "" {
			return nil
		}
		file = filepath.Join(cwd, file)
	}
	if texts, ok := d.wrote[filepath.Clean(file)]; ok {
		return texts
	}
	return d.onDisk(file)
}

func (d *decider) onDisk(file string) []string {
	info, err := os.Stat(file)
	if err != nil || !info.Mode().IsRegular() || d.codeRead.Add(min(info.Size(), most)) > 16*most {
		return nil
	}
	f, err := os.Open(file)
	if err != nil {
		return nil
	}
	defer f.Close()
	all, err := io.ReadAll(io.LimitReader(f, most))
	if err != nil || bytes.IndexByte(all[:min(len(all), 8<<10)], 0) >= 0 {
		return nil
	}
	text := string(all)
	if len(text) == most { // the start of a long one, up to the end of a statement
		text = text[:max(strings.LastIndex(text, ";\n"), 0)+1]
	}
	return []string{text}
}

// says is what a statement prints, as far as it is written out: echo, printf, cat with a text
// of its own or with files, and several of them in { } or ( ).
func (d *decider) says(st *syntax.Stmt, cwd string) (texts []string) {
	several := func(parts []*syntax.Stmt) []string {
		var all strings.Builder
		for _, part := range parts {
			if said := d.says(part, cwd); len(said) > 0 {
				all.WriteString(said[0] + "\n")
			}
		}
		return []string{all.String()}
	}
	switch c := st.Cmd.(type) {
	case *syntax.Block:
		return several(c.Stmts)
	case *syntax.Subshell:
		return several(c.Stmts)
	case *syntax.CallExpr:
		if len(c.Args) == 0 {
			return nil
		}
		switch c.Args[0].Lit() {
		case "echo", "printf":
			if text := (shellInputData{pipe: &syntax.Stmt{Cmd: c}}).text(); text != "" {
				return []string{text}
			}
		case "cat", "tee":
			if doc := stdinDocument(st.Redirs); doc != nil && doc.Hdoc != nil {
				text := doc.Hdoc.Lit()
				if bare(doc.Word) {
					text, _ = d.handed(doc.Hdoc.Parts, "$`\\")
				}
				return []string{text}
			}
			if c.Args[0].Lit() == "tee" {
				return nil
			}
			var all strings.Builder
			for _, w := range c.Args[1:] {
				file, _ := d.handed(unslashed(w.Parts), "")
				for _, text := range d.fileTexts(cwd, file) {
					all.WriteString(text + "\n")
				}
			}
			return []string{all.String()}
		}
	}
	return nil
}

var copies = set("tee cp mv")

// writes notes a file that a statement writes out itself, for what runs it afterwards:
// cat > reset.py <<'EOF', { echo ...; echo ...; } > x.sql, tee, or cp old.sql x.sql.
func (d *decider) writes(st *syntax.Stmt, cwd string, sh *shell) {
	call, plain := st.Cmd.(*syntax.CallExpr)
	if d.away || d.box || len(st.Redirs) == 0 && !(plain && len(call.Args) > 1 && copies[call.Args[0].Lit()]) {
		return
	}
	filled := *st
	filled.Redirs = d.filledRedirs(st.Redirs, sh)
	if plain {
		held := *call
		held.Args = d.filledAll(call.Args, sh)
		call, filled.Cmd = &held, &held
	}
	st = &filled
	note := func(file string, adds bool, texts []string) {
		if !filepath.IsAbs(file) {
			if cwd == "" || file == "" {
				return
			}
			file = filepath.Join(cwd, file)
		}
		if adds {
			before, after := d.fileTexts(cwd, file), texts
			texts = nil
			for _, was := range before {
				for _, more := range after {
					texts = append(texts, was+"\n"+more)
				}
			}
			if len(before) == 0 {
				texts = after
			}
		}
		if d.wrote == nil {
			d.wrote = map[string][]string{}
		}
		d.wrote[filepath.Clean(file)] = texts[:min(len(texts), 4)]
	}
	var words []string
	if plain && len(call.Args) > 1 && copies[call.Args[0].Lit()] {
		for _, w := range call.Args[1:] {
			if text, _ := d.handed(unslashed(w.Parts), ""); !strings.HasPrefix(text, "-") {
				words = append(words, text)
			}
		}
		if name := call.Args[0].Lit(); name == "tee" {
			adds := slices.ContainsFunc(call.Args, func(w *syntax.Word) bool { return w.Lit() == "-a" || w.Lit() == "--append" })
			if texts := d.says(st, cwd); texts != nil {
				for _, file := range words {
					note(file, adds, texts)
				}
			}
		} else if len(words) == 2 {
			if texts := d.fileTexts(cwd, words[0]); texts != nil {
				note(words[1], false, texts)
			}
		}
	}
	for _, r := range st.Redirs {
		if r.N != nil && r.N.Value != "1" || r.Op != syntax.RdrOut && r.Op != syntax.RdrClob && r.Op != syntax.AppOut {
			continue
		}
		if texts := d.says(st, cwd); texts != nil {
			file, _ := d.handed(unslashed(r.Word.Parts), "")
			note(file, r.Op == syntax.AppOut, texts)
		}
	}
}

// perhaps keeps, after a part of the script that may not have run, what a file held before it.
func (d *decider) perhaps(before map[string][]string) {
	for file, texts := range d.wrote {
		was, ok := before[file]
		if ok && slices.Equal(was, texts) {
			continue
		}
		if !ok {
			was = d.onDisk(file)
		}
		for _, text := range was {
			if !slices.Contains(texts, text) {
				texts = append(slices.Clip(texts), text)
			}
		}
		d.wrote[file] = texts
	}
}

// named reports a file that says itself what runs it.
func named(path string) bool {
	if !isRegular(path) {
		return false
	}
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer f.Close()
	head := make([]byte, 2)
	_, err = io.ReadFull(f, head)
	return err == nil && string(head) == "#!"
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
	// ./test is a script of the project, whatever the shell has under that name.
	ours := strings.Contains(run.file, "/")
	if run.away || run.boxed || !ours && (senders[run.name] || keepers[run.name] || spare.Reads(sh.written(st)) || run.name != "find" && spare.Reads(run.name+" x")) {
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
	unread := func(is bool) bool {
		if is {
			d.missing.Store(true)
		}
		return is
	}
	runs := func(path string) bool { // a script that is not there yet can be written on the way
		text, ok := d.scriptText(at(path))
		return !ok || d.names(run.cwd, text, at(path))
	}
	if ours {
		if text, ok := d.scriptText(at(run.file)); ok && d.names(run.cwd, text, at(run.file)) || !isRegular(at(run.file)) {
			return unread(filepath.Ext(run.file) == ".sh") || d.hears == nil
		}
	}
	switch {
	case shells[run.name]:
		for len(args) > 0 && len(args[0]) > 1 && (args[0][0] == '-' || args[0][0] == '+') {
			option := args[0]
			args = args[1:]
			switch {
			case option == "--version" || option == "--help":
				return false
			case option == "--rcfile" || option == "--init-file" || option[1] != '-' && strings.ContainsAny(option, "oO"):
				args = args[min(1, len(args)):]
			case option[1] == '-':
			case strings.Contains(option, "c"): // read like the rest of the command
				return d.hears != nil && len(args) > 0 && d.names(run.cwd, args[0], "")
			case strings.Contains(option, "s"):
				return unread(!typed())
			}
		}
		if len(args) == 0 || args[0] == "-" {
			return unread(!typed())
		}
		return unread(runs(args[0]))
	case run.name == "." || run.name == "source":
		is := len(args) > 0 && runs(args[0])
		return unread(is && !d.native) || is // a dot in PowerShell is read as that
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
		text, ok := d.scriptText(file)
		return !ok || d.hears == nil && namesTool(text)
	case runners[run.name]:
		if d.packageRuns(args, run.cwd, at) {
			return true
		}
	case interpreter.MatchString(run.name):
		if code := d.code(st, run, sh, hashed(run.name)); code != "" {
			return toolNames().MatchString(code)
		}
		if !slices.ContainsFunc(args, func(arg string) bool { return arg[:min(1, len(arg))] != "-" }) && !strings.Contains(strings.Join(args, " "), "-version") {
			return !typed()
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
		if interprets && !isRegular(at(arg)) && isRegular(at(arg+".js")) {
			arg += ".js" // Node finds it
		}
		listed := scriptFiles[filepath.Ext(arg)]
		if isRegular(at(arg)) && (listed || interprets && !found || named(at(arg))) {
			found = true
			if text, ok := d.scriptText(at(arg)); ok && (d.hears == nil || !interprets) && d.names(run.cwd, text, at(arg)) {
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
func (d *decider) packageRuns(args []string, cwd string, at func(string) string) bool {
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
	case "install", "i", "ci", "add":
		asked = []string{"install", "prepare"}
	case "it", "cit", "install-test", "install-ci-test":
		asked = []string{"install", "prepare", "test"}
	case "t", "tst":
		asked = []string{"test"}
	case "workspace", "workspaces":
		return true
	default:
		if spread {
			return true // in packages that are not looked for
		}
	}
	var pack struct {
		Scripts map[string]string `json:"scripts"`
	}
	file := nearest(dir, "package.json")
	text, _ := d.scriptText(file)
	if json.Unmarshal([]byte(text), &pack) != nil {
		return dir == ""
	}
	for more := true; more; {
		more = false
		for name, line := range pack.Scripts {
			plain := strings.TrimPrefix(strings.TrimPrefix(name, "pre"), "post")
			if slices.Contains(asked, name) || slices.Contains(asked, plain) {
				words := strings.Fields(line)
				starts := func(word string) bool { // Node finds scripts/post.js for scripts/post
					path := filepath.Join(filepath.Dir(file), strings.Trim(word, `"';()`))
					text, ok := d.scriptText(path)
					if !ok {
						text, ok = d.scriptText(path + ".js")
					}
					return ok && d.hears == nil && namesTool(text)
				}
				if d.hears != nil {
					d.names(filepath.Dir(file), line, "")
				} else if toolNames().MatchString(line) || startsMore.MatchString(line) && !onlyPackage.MatchString(line) || slices.ContainsFunc(words, starts) {
					return true
				}
				asked, more = append(asked, words...), true
				delete(pack.Scripts, name)
			}
		}
	}
	return false
}

// onlyPackage is a script that does no more than call others of the same package.
var onlyPackage = regexp.MustCompile(`^(?:\s*(?:npm|pnpm|yarn)(?: run)? [\w:.-]+(?: (?:-s|--silent|--))*\s*(?:&&|;|$))+$`)
