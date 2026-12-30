package main

import (
	"maps"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// A variable the command sets to plain text and then uses (`B=/tmp/x; rm -r "$B/old"`)
// is read as that text, so the folder is judged and not called unknown. Anything that
// could give the variable another value on the way there leaves it unknown.

// plainValue is text that means the same in quotes and out of them.
var plainValue = regexp.MustCompile(`^[A-Za-z0-9_./+:@%,=~-]+$`)

// ownNames are variables the shell or another part of this check gives a meaning to.
var ownNames = regexp.MustCompile(`^(?:HOME|PATH|PWD|OLDPWD|IFS|CDPATH|RANDOM|SRANDOM|SECONDS|LINENO|U?ID|EUID|PPID|GROUPS|SHLVL|REPLY|MAPFILE|COPROC|OPT(?:ARG|IND|ERR)|HOV_.*|BASH.*|EPOCH.*)$`)

// handedDown are variables whose value the command gets from the agent that runs it, the
// same one this check was started with.
var handedDown = []string{"CLAUDE_JOB_DIR", "CLAUDE_PROJECT_DIR"}

func init() {
	if host.Windows {
		handedDown = append(handedDown, "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "SYSTEMROOT", "WINDIR", "PUBLIC", "OneDrive", "ProgramData")
	}
}

// steady reports a variable that only plain assignments give a value.
func (d *decider) steady(name string) bool {
	return !d.adrift && !d.unsteady[name] && !ownNames.MatchString(name)
}

// binds are the builtins that give a variable a value of their own making.
var binds = map[string]bool{"read": true, "mapfile": true, "readarray": true, "getopts": true, "printf": true, "unset": true, "let": true, "wait": true}

// settle notes, before a script is judged, which variables it sets in another way than by
// a plain assignment, or inside a function, which may be called at any time.
func (d *decider) settle(file *syntax.File) {
	if d.unsteady == nil {
		d.unsteady = map[string]bool{}
	}
	given := map[string][]string{} // the values of plain assignments, "" for one not written out
	syntax.Walk(file, func(node syntax.Node) bool {
		if a, ok := node.(*syntax.Assign); ok && a.Name != nil {
			text := ""
			if a.Value != nil {
				if text, ok = literal(a.Value.Parts, false); !ok {
					text = lookedUp(a.Value)
				}
			}
			given[a.Name.Value] = append(given[a.Name.Value], text)
		}
		return true
	})
	otherwise := map[string]bool{} // what gets a value in another way
	bind := func(name string) { d.unsteady[name], otherwise[name] = true, true }
	var programs []string // the variables that name a program
	var look func(node syntax.Node, called bool)
	look = func(top syntax.Node, called bool) {
		syntax.Walk(top, func(node syntax.Node) bool {
			switch x := node.(type) {
			case *syntax.FuncDecl:
				if !called {
					look(x.Body, true)
					return false
				}
			case *syntax.CallExpr:
				if len(x.Args) == 0 {
					// IFS decides how a variable outside quotes is cut into words.
					d.adrift = d.adrift || slices.ContainsFunc(x.Assigns, func(a *syntax.Assign) bool { return a.Name != nil && a.Name.Value == "IFS" })
					break
				}
				program := x.Args[0]
				name, ok := literal(unslashed(program.Parts), false)
				if name == "command" || name == "builtin" {
					for _, program = range x.Args[1:] {
						if name, ok = literal(unslashed(program.Parts), false); !strings.HasPrefix(name, "-") {
							break
						}
					}
				}
				switch {
				case !ok && !harmless(program, given, &programs):
					d.adrift = true
				case name == "printf" && namesAnother(x.Args[1:]):
					d.adrift = true
				case binds[name]:
					for _, w := range x.Args[1:] {
						if text, ok := literal(w.Parts, false); ok {
							text, _, _ = strings.Cut(text, "=")
							bind(strings.TrimPrefix(text, "-v"))
						} else if name != "printf" {
							d.adrift = true
						}
					}
				case called && (name == "." || name == "source" || name == "eval"), name == "alias", name == "enable", name == "trap" && sets(x):
					d.adrift = true
				}
			case *syntax.DeclClause:
				// `declare -i x`: an option changes what an assignment does. And `local -n y=x`
				// makes y a second name for x.
				for _, a := range x.Args {
					if a.Name != nil || a.Value == nil {
						continue
					}
					if option, ok := literal(a.Value.Parts, false); ok && option != "" && (option[0] == '-' || option[0] == '+') {
						d.adrift = d.adrift || option[0] == '-' && strings.Contains(option, "n")
						for _, b := range x.Args {
							if b.Name != nil {
								bind(b.Name.Value)
							}
						}
					} else if name, _, ok := assignment(a.Value); ok { // export "B=$HOME"
						bind(name)
					} else {
						d.adrift = true
					}
				}
			case *syntax.ForClause:
				d.adrift = d.adrift || readsMore(x)
			case *syntax.WhileClause:
				d.adrift = d.adrift || readsMore(x)
			case *syntax.Assign:
				if x.Name != nil && (x.Append || x.Index != nil || x.Array != nil) {
					bind(x.Name.Value)
				} else if x.Name != nil && called {
					d.unsteady[x.Name.Value] = true
				}
			case *syntax.WordIter:
				if x.Name != nil {
					bind(x.Name.Value)
				}
			case *syntax.BinaryArithm:
				d.counted(x)
			case *syntax.UnaryArithm:
				d.counted(x)
			case *syntax.CoprocClause:
				d.adrift = true
			case *syntax.Redirect:
				if x.N != nil && strings.HasPrefix(x.N.Value, "{") { // {fd}>file
					bind(strings.Trim(x.N.Value, "{}"))
				}
			case *syntax.ParamExp:
				if x.Param != nil && x.Exp != nil && (x.Exp.Op == syntax.AssignUnset || x.Exp.Op == syntax.AssignUnsetOrNull) {
					bind(x.Param.Value)
				}
			}
			return true
		})
	}
	look(file, false)
	d.adrift = d.adrift || slices.ContainsFunc(programs, func(name string) bool { return otherwise[name] })
}

// lookedUp gives the name that $(command -v python3) or $(which python3) looks up, "" for
// anything else.
func lookedUp(w *syntax.Word) string {
	call := substituted(w)
	if call == nil {
		return ""
	}
	var words []string
	for _, arg := range call.Args {
		text, ok := literal(unslashed(arg.Parts), false)
		if !ok {
			return ""
		}
		words = append(words, text)
	}
	if len(words) == 3 && words[0] == "command" && words[1] == "-v" || len(words) == 2 && words[0] == "which" {
		return words[len(words)-1]
	}
	return ""
}

// harmless reports a program in a variable that cannot be one of the shell's own, which could
// set any variable (r=read; $r B): it is a path, or every value the script gives it is another
// program. One the script gives no value has the one it was started with. The name of the
// variable goes to programs.
func harmless(program *syntax.Word, given map[string][]string, programs *[]string) bool {
	parts, quoted := program.Parts, false
	if len(parts) == 1 {
		if q, ok := parts[0].(*syntax.DblQuoted); ok {
			parts, quoted = q.Parts, true
		}
	}
	for _, part := range parts {
		if lit, ok := part.(*syntax.Lit); ok && (strings.Contains(lit.Value, "/") || len(parts) == 1) { // or "["
			return true
		}
	}
	if len(parts) != 1 {
		return false
	}
	from, ok := parts[0].(*syntax.ParamExp)
	if !ok || from.Param == nil || !plainParam(from, from.Param.Value) || !syntax.ValidName(from.Param.Value) {
		return false
	}
	*programs = append(*programs, from.Param.Value)
	values := given[from.Param.Value]
	if len(values) == 0 {
		value := os.Getenv(from.Param.Value)
		if value == "" {
			return quoted // out of quotes the next word is the program
		}
		values = []string{value}
	}
	return !slices.ContainsFunc(values, func(value string) bool {
		words := strings.Fields(value)
		return len(words) == 0 || binds[words[0]] || slices.Contains([]string{"eval", ".", "source", "command", "builtin", "export", "declare",
			"typeset", "local", "readonly", "alias", "enable", "trap", "set"}, words[0])
	})
}

// namesAnother reports printf -v with a name nobody can read.
func namesAnother(args []*syntax.Word) bool {
	if len(args) == 0 {
		return false
	}
	option, ok := literal(args[0].Parts, false)
	if ok && option == "-v" && len(args) > 1 {
		_, ok = literal(args[1].Parts, false)
		return !ok
	}
	var start strings.Builder
	lead(args[0].Parts, &start)
	return !ok && strings.HasPrefix(start.String(), "-v")
}

// readsMore reports a loop with an eval or a source in it. What that sets holds in the next
// pass, for the commands before it too.
func readsMore(loop syntax.Node) (found bool) {
	syntax.Walk(loop, func(node syntax.Node) bool {
		if call, ok := node.(*syntax.CallExpr); ok {
			for _, w := range call.Args[:min(len(call.Args), 2)] { // command eval, builtin .
				name, _ := literal(unslashed(w.Parts), false)
				found = found || name == "eval" || name == "source" || name == "."
			}
		}
		return !found
	})
	return found
}

// sets reports a trap whose text gives a variable a value, at a moment nobody can name.
func sets(trap *syntax.CallExpr) (found bool) {
	syntax.Walk(trap, func(node syntax.Node) bool {
		text := ""
		switch x := node.(type) {
		case *syntax.Lit:
			text = x.Value
		case *syntax.SglQuoted:
			text = x.Value
		}
		found = found || strings.Contains(text, "=") || strings.Contains(text, "read ")
		return true
	})
	return found
}

// counted notes the variables of an arithmetic expression, which can set them.
func (d *decider) counted(node syntax.Node) {
	syntax.Walk(node, func(node syntax.Node) bool {
		if lit, ok := node.(*syntax.Lit); ok {
			d.unsteady[lit.Value] = true
		}
		return true
	})
}

// madeHere is the value of a variable that holds a folder mktemp has just made. Its name
// is not known, only that nothing was in it. A removal still counts it as unknown: when
// mktemp fails the variable is empty, and "$T/home" is /home.
const madeHere = "\x00"

// substituted gives the command of a word that is $(command) and nothing else.
func substituted(w *syntax.Word) *syntax.CallExpr {
	parts := w.Parts
	if len(parts) == 1 {
		if q, ok := parts[0].(*syntax.DblQuoted); ok {
			parts = q.Parts
		}
	}
	if len(parts) != 1 {
		return nil
	}
	made, ok := parts[0].(*syntax.CmdSubst)
	if !ok || len(made.Stmts) != 1 {
		return nil
	}
	call, _ := made.Stmts[0].Cmd.(*syntax.CallExpr)
	return call
}

// makesFolder reports $(mktemp -d ...) as the whole value.
func makesFolder(w *syntax.Word) bool {
	call := substituted(w)
	if call == nil || len(call.Args) < 2 {
		return false
	}
	name, _ := literal(call.Args[0].Parts, false)
	return name == "mktemp" && slices.ContainsFunc(call.Args[1:], func(arg *syntax.Word) bool {
		text, _ := literal(arg.Parts, false)
		return text == "--directory" || len(text) > 1 && text[0] == '-' && text[1] != '-' && strings.Contains(text, "d")
	})
}

// within gives where a path leads from a folder in one the script made, "" when it leads
// out of that or there is none.
func within(fresh, path string) string {
	if fresh == "" || filepath.IsAbs(path) {
		return ""
	}
	if to := filepath.Join(fresh, path); to == "new" || strings.HasPrefix(to, "new/") {
		return to
	}
	return ""
}

// freshAt gives where in a folder the script made itself a path leads, "" when in none.
// sure is false when it may not be there.
func (d *decider) freshAt(sh *shell, cwd string, to word, raw *syntax.Word) (at string, sure bool) {
	if !to.known {
		for name, value := range sh.vars {
			if value == madeHere && raw != nil && d.steady(name) {
				if rest, ok := leadingParamSuffix(raw.Parts, name); ok && (rest == "" || rest[0] == '/') {
					at = within("new", "."+rest)
				}
			}
		}
		return at, sh.has(at)
	}
	if to.all || to.text == "" || to.text == "-" || d.away {
		return "", false
	}
	if cwd == "" && !filepath.IsAbs(to.text) {
		at = within(sh.fresh, to.text)
		return at, sh.has(at)
	}
	full, ok := spot(cwd, to.text)
	if full = filepath.Clean(full); !ok || d.cdpath {
		return "", false
	}
	if _, err := os.Lstat(full); os.IsNotExist(err) && sh.has(full) {
		return "new", true
	}
	return "", false
}

// has reports a folder that is there because the script made it, or one below it, or is in
// it.
func (sh *shell) has(folder string) bool {
	return folder == "new" || folder != "" && (strings.HasPrefix(sh.fresh+"/", folder+"/") ||
		slices.ContainsFunc(sh.made, func(made string) bool { return strings.HasPrefix(made+"/", folder+"/") }))
}

// worked says that the script goes on only because its last cd did.
func (sh *shell) worked() {
	if sh.maybe != "" {
		sh.fresh, sh.maybe = sh.maybe, ""
	}
}

// ends reports a statement that leaves the script: exit, or { echo no; exit 1; }.
func ends(st *syntax.Stmt) bool {
	switch c := st.Cmd.(type) {
	case *syntax.Block:
		return len(c.Stmts) > 0 && ends(c.Stmts[len(c.Stmts)-1])
	case *syntax.CallExpr:
		if len(c.Args) > 0 {
			name, _ := literal(c.Args[0].Parts, false)
			return name == "exit" || name == "return"
		}
	}
	return false
}

// set takes in assignments that hold for the rest of this shell.
func (d *decider) set(assigns []*syntax.Assign, sh *shell) {
	for _, a := range assigns {
		if a.Name == nil || a.Naked {
			continue
		}
		if a.Name.Value == keep.Named && a.Value != nil {
			d.meant(d.filled(a.Value, sh))
			continue
		}
		name, value, line := a.Name.Value, "", ""
		if d.steady(name) && a.Value != nil {
			if text, ok := d.path(unslashed(d.filled(a.Value, sh).Parts)); ok && plainValue.MatchString(text) {
				value = text
			} else if ok && plainLine.MatchString(text) {
				line = text
			} else if makesFolder(a.Value) {
				value = madeHere
			}
		}
		if held, ok := sh.vars[name]; ok && held == value && line == sh.vars["$"+name] {
			continue
		}
		sh.vars = maps.Clone(sh.vars) // a subshell shares it until it sets one of its own
		if sh.vars == nil {
			sh.vars = map[string]string{}
		}
		sh.vars[name] = value // "" is a value nobody knows
		if line != "" || sh.vars["$"+name] != "" {
			sh.vars["$"+name] = line // several words, for spread
		}
	}
}

// plainLine is a program with its first options, as in P='psql -h db.example.com'; $P -c ...
var plainLine = regexp.MustCompile(`^[A-Za-z0-9_./-]+(?: [A-Za-z0-9_./+:@%,=-]+)+$`)

// spread puts such a line where its variable starts a command: outside quotes, the shell
// makes words of it.
func (d *decider) spread(args []*syntax.Word, sh *shell) []*syntax.Word {
	if len(args) == 0 || len(args[0].Parts) != 1 {
		return args
	}
	p, ok := args[0].Parts[0].(*syntax.ParamExp)
	if !ok || !plainParam(p, p.Param.Value) || !d.steady(p.Param.Value) || sh.vars["$"+p.Param.Value] == "" {
		return args
	}
	var words []*syntax.Word
	for _, text := range strings.Fields(sh.vars["$"+p.Param.Value]) {
		words = append(words, &syntax.Word{Parts: []syntax.WordPart{&syntax.Lit{ValuePos: args[0].Pos(), ValueEnd: args[0].End(), Value: text}}})
	}
	return append(words, args[1:]...)
}

// agreed gives what is still known after a part of the script that may not have run.
func agreed(before, after map[string]string) map[string]string {
	if after == nil {
		return nil
	}
	out := maps.Clone(after)
	for name, value := range after {
		if before[name] != value {
			out[name] = ""
		}
	}
	return out
}

// forget leaves unknown what a part of the script sets that may run again, or not at all.
func (sh *shell) forget(part syntax.Node) {
	syntax.Walk(part, func(node syntax.Node) bool {
		if a, ok := node.(*syntax.Assign); ok && a.Name != nil && sh.vars[a.Name.Value] != "" {
			sh.vars = maps.Clone(sh.vars)
			sh.vars[a.Name.Value] = ""
		}
		if a, ok := node.(*syntax.Assign); ok && a.Name != nil && sh.vars["$"+a.Name.Value] != "" {
			sh.vars = maps.Clone(sh.vars)
			sh.vars["$"+a.Name.Value] = ""
		}
		return true
	})
}

// value gives what $name stands for where the script is, "" when that is not known.
func (d *decider) value(name string, sh *shell) string {
	if !d.steady(name) {
		return ""
	}
	value, known := sh.vars[name]
	if !known && !d.away && sh.depth == 0 && slices.Contains(handedDown, name) {
		if value = os.Getenv(name); !filepath.IsAbs(value) || !plainValue.MatchString(value) {
			return ""
		}
	}
	if value == madeHere {
		return ""
	}
	return value
}

// filled gives a word with the variables that are known written out in it.
func (d *decider) filled(w *syntax.Word, sh *shell) *syntax.Word {
	parts, changed := d.fill(w.Parts, sh, false)
	if !changed {
		return w
	}
	return &syntax.Word{Parts: parts}
}

func (d *decider) fill(parts []syntax.WordPart, sh *shell, quoted bool) (out []syntax.WordPart, changed bool) {
	for i, part := range parts {
		var with syntax.WordPart
		switch p := part.(type) {
		case *syntax.DblQuoted:
			if inner, ok := d.fill(p.Parts, sh, true); ok {
				held := *p
				held.Parts = inner
				with = &held
			}
		case *syntax.ParamExp:
			if p.Param == nil || !plainUse(p) {
				break
			}
			value := d.value(p.Param.Value, sh)
			switch from, to := p.Pos(), p.End(); {
			case value == "":
			case quoted:
				with = &syntax.Lit{ValuePos: from, ValueEnd: to, Value: value}
			default:
				with = &syntax.SglQuoted{Left: from, Right: syntax.NewPos(to.Offset()-1, to.Line(), to.Col()-1), Value: value}
			}
		}
		if with == nil {
			continue
		}
		if out == nil {
			out = slices.Clone(parts)
		}
		out[i] = with
	}
	return out, out != nil
}

// plainUse reports $x, ${x}, ${x:?text} or ${x:-text}: the value itself, when there is one.
func plainUse(p *syntax.ParamExp) bool {
	if plainParam(p, p.Param.Value) {
		return true
	}
	if p.Exp == nil || p.Excl || p.Length || p.Width || p.IsSet || p.Index != nil || p.Slice != nil || p.Repl != nil || p.Flags != nil {
		return false
	}
	switch p.Exp.Op {
	case syntax.ErrorUnset, syntax.ErrorUnsetOrNull, syntax.DefaultUnset, syntax.DefaultUnsetOrNull:
		return true
	}
	return false
}

func (d *decider) filledAll(words []*syntax.Word, sh *shell) []*syntax.Word {
	if len(sh.vars) == 0 && (d.away || sh.depth > 0) {
		return words
	}
	out := make([]*syntax.Word, len(words))
	for i, w := range words {
		out[i] = d.filled(w, sh)
	}
	return out
}

func (d *decider) filledRedirs(redirs []*syntax.Redirect, sh *shell) []*syntax.Redirect {
	out := slices.Clone(redirs)
	for i, r := range out {
		if r.Word == nil {
			continue
		}
		if w := d.filled(r.Word, sh); w != r.Word {
			held := *r
			held.Word = w
			out[i] = &held
		}
	}
	return out
}
