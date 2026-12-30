// Command redirects inventories potential Bash file opens. It never interprets
// the input or emits command text, paths, variable names or parser diagnostics.
//
// With --decide it answers a guard instead: would this command, as written,
// destroy something this machine cannot get back? That mode runs nothing either,
// but it does read the disk, and a refusal names the folder it is about.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"strings"
	"unicode/utf8"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/rm"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
)

type output struct {
	Offset uint   `json:"offset"`
	Mode   string `json:"mode"`
	Target string `json:"target"`
	Hint   string `json:"hint,omitempty"`
}

type report struct {
	Shape   string       `json:"shape"`
	Heredoc bool         `json:"heredoc,omitempty"`
	Outputs []output     `json:"outputs"`
	Shells  []shellInput `json:"shells,omitempty"`
}

// Only decode words for which quote removal is trivial. In particular, do
// not clean paths, expand a tilde, look up variables or consult the host.
func literal(parts []syntax.WordPart, quoted bool) (string, bool) {
	var b strings.Builder
	for _, part := range parts {
		switch p := part.(type) {
		case *syntax.Lit:
			value, special := p.Value, "\\$`"
			if quoted && host.Windows { // "C:\Users" is what it says
				value, special = unescape(value, "$`\"\\"), "$`"
			}
			if !quoted {
				value = strings.ReplaceAll(value, `\ `, " ")
				if strings.ContainsAny(value, "~*?[]{}") {
					return "", false
				}
			}
			if strings.ContainsAny(value, special) {
				return "", false
			}
			b.WriteString(value)
		case *syntax.SglQuoted:
			if p.Dollar {
				return "", false
			}
			b.WriteString(p.Value)
		case *syntax.DblQuoted:
			s, ok := literal(p.Parts, true)
			if p.Dollar || !ok {
				return "", false
			}
			b.WriteString(s)
		default:
			return "", false
		}
	}
	return b.String(), true
}

func target(s string, fixed bool) string {
	switch {
	case !fixed || s == "":
		return "dynamic"
	case s == "/dev/null":
		return "null"
	case strings.HasPrefix(s, "/tmp/") && !strings.Contains(s+"/", "/../"):
		return "tmp_spelling"
	case strings.HasPrefix(s, "/"):
		return "absolute"
	default:
		return "relative"
	}
}

func descriptor(s string) bool {
	if s == "-" {
		return true
	}
	s = strings.TrimSuffix(s, "-")
	return s != "" && strings.Trim(s, "0123456789") == ""
}

func fileOutput(r *syntax.Redirect) (output, bool) {
	o := output{Offset: r.Pos().Offset()}
	s, fixed := literal(r.Word.Parts, false)
	o.Target = target(s, fixed)
	switch r.Op {
	case syntax.RdrOut, syntax.RdrAll:
		o.Mode = "truncate"
	case syntax.RdrClob:
		o.Mode = "clobber"
	case syntax.AppOut, syntax.AppAll:
		o.Mode = "append"
	case syntax.RdrInOut:
		o.Mode = "read_write"
	case syntax.DplOut:
		// >&word can open a file, but >&2, >&2- and >&- cannot.
		if fixed && descriptor(s) {
			return output{}, false
		}
		if fixed && r.N == nil {
			o.Mode = "truncate"
		} else {
			o.Mode = "ambiguous"
		}
	default:
		return output{}, false
	}
	return o, true
}

func analyze(cmd string) report {
	return inspect(cmd, syntax.LangBash, true, nil)
}

func inspect(cmd string, lang syntax.LangVariant, descend bool, signals *assessment) report {
	if strings.IndexByte(cmd, 0) >= 0 {
		return report{Shape: "unknown"}
	}
	file, err := syntax.NewParser(syntax.Variant(lang)).Parse(strings.NewReader(cmd), "")
	if err != nil {
		return report{Shape: "unknown"}
	}
	if signals != nil {
		if len(file.Stmts) == 0 {
			signals.review("empty")
		}
		for i := 1; i < len(file.Stmts); i++ {
			signals.assignedWrite(file.Stmts[i-1], file.Stmts[i])
		}
	}
	r := report{Shape: "other", Outputs: []output{}}
	hints := make(map[*syntax.Redirect]string)
	pipes := make(map[*syntax.Stmt]*syntax.Stmt)
	var inputs pipelineFiles
	if signals != nil && strings.Contains(cmd, ">") {
		inputs = make(pipelineFiles)
	}
	n := 0
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.BinaryCmd:
			// Walk visits the pipe before either endpoint. Only its immediate
			// right-hand command can consume the left-hand command's stdout.
			if signals != nil {
				switch x.Op {
				case syntax.Pipe:
					pipes[x.Y] = x.X
				case syntax.AndStmt:
					signals.assignedWrite(x.X, x.Y)
				}
			}
		case *syntax.Stmt:
			n++
			shell, isShell := directShell(x, descend, signals)
			if isShell {
				r.Shells = append(r.Shells, shell)
			}
			if signals != nil {
				if inputs != nil && inputs.overlaps(x) {
					signals.loss("input_truncated")
				}
				signals.statement(x, isShell, shell.Body, pipes[x])
			}
		case *syntax.ForClause:
			noteLoop(x, hints)
		case *syntax.Redirect:
			if x.Op == syntax.Hdoc || x.Op == syntax.DashHdoc {
				r.Heredoc = true
			}
			if o, ok := fileOutput(x); ok {
				o.Hint = hints[x]
				r.Outputs = append(r.Outputs, o)
			}
		}
		return true
	})
	if n == 1 {
		if _, ok := file.Stmts[0].Cmd.(*syntax.CallExpr); ok && !file.Stmts[0].Background {
			r.Shape = "single"
		}
	}
	// Walk visits a command before its redirects, even for leading redirects.
	slices.SortFunc(r.Outputs, func(a, b output) int { return int(a.Offset) - int(b.Offset) })
	return r
}

func run(in io.Reader, out io.Writer) error {
	return stream(in, out, false)
}

func stream(in io.Reader, out io.Writer, assessmentMode bool) error {
	scan := bufio.NewScanner(in)
	scan.Buffer(nil, 1<<20)
	enc := json.NewEncoder(out)
	for scan.Scan() {
		line := scan.Bytes()
		var cmd *string
		if !utf8.Valid(line) || json.Unmarshal(line, &cmd) != nil || cmd == nil {
			return fmt.Errorf("expected one JSON string per line")
		}
		if assessmentMode {
			if err := enc.Encode(assess(*cmd)); err != nil {
				return err
			}
		} else if err := enc.Encode(analyze(*cmd)); err != nil {
			return err
		}
	}
	return scan.Err()
}

func main() {
	switch name := strings.TrimSuffix(filepath.Base(os.Args[0]), exe); {
	case cloudTools[name]:
		cloud(name, os.Args[1:])
	case name == "rm":
		rm.Main(name, os.Args[1:])
	case name == "git":
		git.Main(os.Args[1:])
	}
	var err error
	switch {
	case len(os.Args) == 1:
		err = run(os.Stdin, os.Stdout)
	case len(os.Args) == 2 && os.Args[1] == "--assess":
		err = stream(os.Stdin, os.Stdout, true)
	case len(os.Args) == 2 && os.Args[1] == "--decide":
		err = decisions(os.Stdin, os.Stdout)
	case len(os.Args) == 2 && (os.Args[1] == "--hook" || os.Args[1] == "--refuse" || os.Args[1] == "--session-start" || os.Args[1] == "--keep"):
		answer := func() error { return hook(os.Stdin, os.Stdout) }
		switch os.Args[1] {
		case "--refuse":
			answer = func() error { return hookFor(os.Stdin, os.Stdout, true) }
		case "--session-start":
			answer = func() error { return startSession(os.Stdin) }
		case "--keep":
			answer = func() error { return keepOnly(os.Stdin, os.Stdout) }
		}
		if err := answer(); err != nil {
			fmt.Fprintln(os.Stderr, "hov-guard:", err)
			os.Exit(1)
		}
		return
	case len(os.Args) == 4 && os.Args[1] == spare.Pack:
		spare.Commits(os.Args[2], os.Args[3])
		return
	case len(os.Args) == 2 && os.Args[1] == spare.Tidy:
		spare.Sweep()
		return
	default:
		fmt.Fprintln(os.Stderr, "usage: redirects [--assess | --decide | --hook | --refuse | --keep | --session-start]")
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "invalid input or I/O failure; discard this batch")
		os.Exit(1)
	}
}
