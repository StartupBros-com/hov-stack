package spare

import (
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
)

// readers write to no file of a checkout, whatever their arguments are.
var readers = func() map[string]bool {
	names := map[string]bool{}
	for _, name := range strings.Fields(`: [ basename cat cd cmp column comm cut date df diff dirname du echo expr false file fold grep egrep fgrep
		head hostname id jq less ls md5sum nl nproc od pgrep printenv printf ps pwd readlink realpath rg rev seq sha256sum sleep stat strings tac tail
		test tr true type uname uptime wait wc which whoami`) {
		names[name] = true
	}
	return names
}()

var gitReads = func() map[string]bool {
	names := map[string]bool{}
	for _, name := range strings.Fields(`blame cat-file describe diff fetch for-each-ref grep log ls-files ls-remote ls-tree merge-base push rev-list rev-parse
		shortlog show show-ref status`) {
		names[name] = true
	}
	return names
}()

var (
	linesOnly = regexp.MustCompile(`^[0-9,$ ;p]+$`)
	ghWrites  = regexp.MustCompile(`\b(?:checkout|clone|download|sync|develop|extension|alias)\b`)
)

// Reads reports a command that can be seen to write to no file: most of what an agent runs
// only looks at things. One that is not understood does not count.
func Reads(command string) bool {
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(command), "")
	if err != nil {
		return false
	}
	only := true
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Redirect:
			switch x.Op {
			case syntax.RdrIn, syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc, syntax.DplIn:
			case syntax.DplOut:
				only = only && len(x.Word.Lit()) > 0 && strings.Trim(x.Word.Lit(), "0123456789-") == ""
			default:
				only = only && x.Word.Lit() == "/dev/null"
			}
		case *syntax.FuncDecl, *syntax.CoprocClause:
			only = false
		case *syntax.CallExpr:
			only = only && (len(x.Args) == 0 || reader(x.Args))
		}
		return only
	})
	return only
}

func reader(args []*syntax.Word) bool {
	words := make([]string, len(args))
	for i, arg := range args {
		words[i] = literal(arg)
	}
	has := func(tests ...string) bool {
		for i, word := range words[1:] {
			if word == "" && len(args[i+1].Parts) > 0 {
				return true // it could be anything
			}
			for _, test := range tests {
				if strings.HasPrefix(word, test) {
					return true
				}
			}
		}
		return false
	}
	switch name := path.Base(words[0]); name {
	case "find":
		return !has("-delete", "-exec", "-ok", "-fprint", "-fls")
	case "sort":
		for _, word := range words[1:] {
			if len(word) > 1 && word[0] == '-' && word[1] != '-' && strings.Contains(word, "o") { // -uo
				return false
			}
		}
		return !has("--o")
	case "sed":
		return len(words) > 2 && words[1] == "-n" && linesOnly.MatchString(words[2]) && !has("-i", "--in", "-s", "-E", "-e", "-f")
	case "gh":
		return !ghWrites.MatchString(strings.Join(words, " ")) && !has("--output", "-O")
	case "git":
		rest := words[1:]
		for len(rest) > 1 && (rest[0] == "-C" || rest[0] == "-c") {
			rest = rest[2:]
		}
		for len(rest) > 0 && (rest[0] == "--no-pager" || rest[0] == "-P") {
			rest = rest[1:]
		}
		return len(rest) > 0 && gitReads[rest[0]] && !strings.Contains(strings.Join(rest, " "), "--output")
	default:
		return readers[name]
	}
}

// parts gives the simple commands of a script, in order, each with its text and what comes
// after it as a here-document, and other text that can end up in a variable of one.
type part struct {
	text  string
	call  string   // the text without redirections
	words []string // "" for one with an expansion in it
	outs  []string // the files it is redirected to, over what they have
	loose bool     // an assignment, a list to go through, or what is piped on
}

func parts(command string) (all []part) {
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(command), "")
	if err != nil {
		return nil
	}
	text := func(node syntax.Node) string {
		from, to := node.Pos().Offset(), min(node.End().Offset(), uint(len(command)))
		return command[min(from, to):to] // the end of an empty one comes first
	}
	functions := map[string]bool{}
	piped := uint(0) // where the last part of a pipe that was taken ends
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.FuncDecl:
			if x.Name != nil {
				functions[x.Name.Value] = true
			}
		case *syntax.BinaryCmd:
			if end := x.X.End().Offset(); (x.Op == syntax.Pipe || x.Op == syntax.PipeAll) && end > piped {
				all, piped = append(all, part{text: text(x.X), loose: true}), end
			}
		case *syntax.WordIter:
			for _, item := range x.Items {
				all = append(all, part{text: text(item), loose: true})
			}
		case *syntax.Assign:
			if x.Value != nil || x.Array != nil {
				all = append(all, part{text: text(x), loose: true})
			}
		case *syntax.Stmt:
			call, ok := x.Cmd.(*syntax.CallExpr)
			if !ok || len(call.Args) == 0 {
				return true
			}
			one := part{text: text(x), call: text(call)}
			for _, arg := range call.Args {
				one.words = append(one.words, literal(arg))
			}
			for _, r := range x.Redirs {
				if r.Op == syntax.RdrOut || r.Op == syntax.ClbOut || r.Op == syntax.RdrAll {
					name := literal(r.Word)
					if name == "" { // with an expansion in it
						if name = strings.Trim(text(r.Word), `"`); len(arguments(text(r.Word))) == 1 {
							name = arguments(text(r.Word))[0] // the home folder
						}
					}
					one.outs = append(one.outs, name)
				}
			}
			one.loose = functions[one.words[0]]
			all = append(all, one)
		}
		return true
	})
	return all
}

// expands reports a command that takes a name from somewhere else.
func (p part) expands() bool {
	return slices.Contains(p.words, "") || slices.Contains(p.words, "xargs")
}

// doomed are the paths that the deleting parts of a command spell out. When one has a name
// from a variable or a pipe, the paths that could be in there count too.
func (ev Event) doomed() (paths []string) {
	return ev.paths(func(one part) (string, bool) { return one.text, removing.MatchString(one.text) })
}

// changed are the files in which a command changes some lines.
func (ev Event) changed() (paths []string) {
	return ev.paths(func(one part) (string, bool) {
		given := bare(arguments(one.call))
		if len(given) < 2 || filepath.Base(given[0]) != "sed" || !slices.ContainsFunc(given[1:], func(arg string) bool { return strings.HasPrefix(arg, "-i") || strings.HasPrefix(arg, "--in-place") }) {
			return "", false
		}
		return asWords(given[1:]), true
	})
}

// before is what can stand in front of the tool that a command runs: sudo, timeout -k 5 60, nice -n 10
var before = regexp.MustCompile(`^(?:sudo|env|timeout|nice|ionice|nohup|time|-.*|\w+=.*|[\d.]+[smhd]?)$`)

func bare(given []string) []string {
	wrapper := ""
	for len(given) > 1 && before.MatchString(given[0]) {
		switch option := given[0]; {
		case option[0] != '-':
			wrapper = option
		case len(given) > 2 && (option == "-u" || option == "-g" || option == "-s" && wrapper == "timeout"): // sudo -u postgres
			given = given[1:]
		}
		given = given[1:]
	}
	return given
}

func asWords(names []string) string {
	for i, name := range names {
		names[i] = "'" + strings.ReplaceAll(name, "'", `'\''`) + "'"
	}
	return strings.Join(names, " ")
}

// written are the files a command writes over, and others that stand where such a name does.
func (ev Event) written() (paths []string) {
	return ev.paths(func(one part) (string, bool) {
		to := slices.Clone(one.outs)
		given := bare(arguments(one.call))
		if len(given) > 1 {
			rest := given[1:]
			switch name := filepath.Base(given[0]); {
			case name == "cp" || name == "mv" || name == "install":
				last := rest[len(rest)-1]
				to = append(to, last)
				for _, from := range rest[:len(rest)-1] {
					to = append(to, filepath.Join(last, filepath.Base(from)))
				}
			case name == "tee" && !slices.Contains(rest, "-a") && !slices.Contains(rest, "--append"):
				to = append(to, rest...)
			case name == "tar" || name == "gtar" || name == "bsdtar":
				to = append(to, archive(rest))
			default:
				for i, arg := range rest {
					option, value, ok := strings.Cut(arg, "=")
					if !ok && i > 0 {
						option, value = rest[i-1], arg
					}
					if option == "of" && ok || writesTo[option] && !slices.Contains(others[option], name) {
						to = append(to, value)
					}
				}
			}
		}
		return asWords(to), len(to) > 0
	})
}

// archive is the file that tar makes, or nothing: czf a.tgz, -c -f a.tar, --create --file=a.tar
func archive(given []string) (file string) {
	makes := false
	for i, arg := range given {
		next := ""
		if i+1 < len(given) {
			next = given[i+1]
		}
		switch name, long := strings.CutPrefix(arg, "--file="); {
		case long:
			file = name
		case arg == "--file":
			file = next
		case arg == "--create":
			makes = true
		case i > 0 && !strings.HasPrefix(arg, "-") || strings.HasPrefix(arg, "--"):
		default:
			makes = makes || strings.Contains(arg, "c")
			if strings.HasSuffix(arg, "f") || i == 0 && arg[0] != '-' && strings.Contains(arg, "f") {
				file = next
			}
		}
	}
	if !makes || file == "-" {
		return ""
	}
	return file
}

// others are the tools for which an option is something else than the file they write.
var others = map[string][]string{
	"-f": {"rm", "ln", "[", "test", "pkill", "pgrep", "readlink", "realpath", "ssh", "git", "gh", "touch", "chmod", "chown", "gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd", "unzip", "curl",
		"psql", "mysql", "docker", "docker-compose", "podman", "kubectl", "helm", "make", "awk", "gawk", "sed", "jq", "grep", "rg", "tail"},
	"--file": {"psql", "docker", "docker-compose", "podman", "make", "awk", "gawk", "sed", "grep", "rg"},
	"-o":     {"unzip", "grep", "rg", "[", "test", "ssh", "scp", "find", "mount"},
}

var writesTo = map[string]bool{"-f": true, "-o": true, "-O": true, "--file": true, "--output": true}

// paths are those named in the parts of a command that count, wherever it is by then.
func (ev Event) paths(counts func(part) (text string, does bool)) (paths []string) {
	in, unknown := []string{ev.Cwd}, false // the folders it goes through
	named := func(text string) (paths []string) {
		for _, word := range words(text) {
			if at := strings.IndexAny(word, "*?[{$"); at >= 0 {
				if word = word[:strings.LastIndex(word[:at], "/")+1]; word == "" {
					word = "."
				}
			}
			if word = filepath.Clean(word); filepath.IsAbs(word) {
				paths = append(paths, word)
				continue
			}
			for _, dir := range in {
				paths = append(paths, filepath.Join(dir, word))
			}
		}
		return paths
	}
	var loose []string
	for _, one := range parts(ev.Command) {
		switch {
		case one.loose:
			loose = append(loose, named(one.text)...)
		case one.words[0] == "cd" || one.words[0] == "pushd":
			if to := arguments(one.call); len(to) > 1 && len(to) == len(one.words) && len(in) < reach {
				dir := atHome(to[len(to)-1])
				if !filepath.IsAbs(dir) {
					dir = filepath.Join(in[len(in)-1], dir)
				}
				in = append(in, dir)
			}
		default:
			if text, does := counts(one); does {
				paths = append(paths, named(text)...)
				unknown = unknown || one.expands()
			}
		}
	}
	if unknown {
		paths = append(append(paths, loose...), in[1:]...)
	}
	seen := map[string]bool{}
	return slices.DeleteFunc(paths, func(path string) bool {
		again := seen[path]
		seen[path] = true
		return again
	})
}

var renames = regexp.MustCompile(`\b(?:os\.replace|shutil\.move|rename|renameSync)\(|\.with_(?:name|stem|suffix)\(`)

// moves are the parts of a command that take a file somewhere else. One whose names come from
// somewhere else can be about any that the command has, but for what it deletes.
func moves(command string) (texts []string) {
	rest, some := command, false
	for _, one := range parts(command) {
		word := func(names ...string) bool {
			return slices.ContainsFunc(one.words, func(word string) bool { return slices.Contains(names, path.Base(word)) })
		}
		switch {
		case one.loose:
		case word("mv", "rename", "wt-done", "wt-done.sh") || word("worktree") && word("remove", "move") || renames.MatchString(one.text):
			texts = append(texts, one.text)
			some = some || one.expands()
		case removing.MatchString(one.text):
			rest = strings.ReplaceAll(rest, one.text, "")
		}
	}
	if some {
		texts = append(texts, rest)
	}
	return texts
}

// arguments are the words of a command that hold no expansion but a home folder in front.
func arguments(command string) (words []string) {
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(command), "")
	if err != nil {
		return nil
	}
	syntax.Walk(file, func(node syntax.Node) bool {
		w, ok := node.(*syntax.Word)
		if !ok {
			return true
		}
		parts, home := w.Parts, ""
		if len(parts) > 0 {
			if q, ok := parts[0].(*syntax.DblQuoted); ok && len(q.Parts) > 0 {
				if _, home := q.Parts[0].(*syntax.ParamExp); home { // "$HOME/a b"
					parts = append([]syntax.WordPart{q.Parts[0], &syntax.DblQuoted{Parts: q.Parts[1:]}}, parts[1:]...)
				}
			}
			if p, ok := parts[0].(*syntax.ParamExp); ok && p.Param != nil && p.Param.Value == "HOME" && p.Exp == nil {
				parts, home = parts[1:], "$HOME"
			}
		}
		if text := literal(&syntax.Word{Parts: parts}); text != "" {
			words = append(words, home+text)
		}
		return true
	})
	return words
}

// literal is a word with no expansion in it, or nothing.
func literal(w *syntax.Word) string {
	var b strings.Builder
	for _, part := range w.Parts {
		switch x := part.(type) {
		case *syntax.Lit:
			b.WriteString(escape.ReplaceAllString(x.Value, "$1"))
		case *syntax.SglQuoted:
			b.WriteString(x.Value)
		case *syntax.DblQuoted:
			for _, inner := range x.Parts {
				lit, ok := inner.(*syntax.Lit)
				if !ok {
					return ""
				}
				b.WriteString(lit.Value)
			}
		default:
			return ""
		}
	}
	return b.String()
}

// Outside quotes the shell takes a backslash away and keeps what is after it.
var escape = regexp.MustCompile(`(?s)\\(.)`)
