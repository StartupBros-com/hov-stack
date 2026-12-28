package main

import (
	"path"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"
)

// codeOptions come before code: sh -c, python3 -c, node -e, perl -E, php -r, powershell -Command.
var codeOptions = []string{"c", "lc", "ec", "ic", "e", "E", "r", "p", "pe", "ne", "eval", "print", "command", "Command"}

// runsUnseen reports a script that runs code which is not written in it: what another command
// prints or a file holds is piped into a shell, or put in the place of its code. It only keeps
// hov-guard from approving a command, so where it cannot tell it says yes. A script or project
// that the command names (python3 build.py, npm test) is not that: people know what they start.
// piped is whether the script as a whole reads what comes from elsewhere.
func runsUnseen(file *syntax.File, piped bool) (unseen bool) {
	fed := map[*syntax.Stmt]bool{} // reads what another command prints
	set := map[string]bool{}       // the variables with a value that is written out
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.BinaryCmd:
			if x.Op == syntax.Pipe || x.Op == syntax.PipeAll {
				syntax.Walk(x.Y, func(in syntax.Node) bool {
					if st, ok := in.(*syntax.Stmt); ok {
						fed[st] = true
					}
					return true
				})
			}
		case *syntax.Assign:
			if x.Name != nil && x.Value != nil && !substitutes(x.Value) {
				set[x.Name.Value] = true
			}
		case *syntax.Stmt:
			if c, ok := x.Cmd.(*syntax.CallExpr); ok && len(c.Args) > 0 {
				if by := filler(c.Args[0]); by != nil { // $command
					name, ok := by.(*syntax.ParamExp)
					unseen = unseen || !ok || !set[name.Param.Value]
				}
				unseen = unseen || callsUnseen(c.Args, x.Redirs, piped || fed[x])
			}
		}
		return !unseen
	})
	return unseen
}

func callsUnseen(args []*syntax.Word, redirs []*syntax.Redirect, fed bool) bool {
	at, name, starter := -1, "", "" // the last program that runs what it is given
	for i, w := range args {
		text, _ := literal(w.Parts, false)
		base := path.Base(text)
		if i == 0 {
			starter = base
		} else if !judged(starter) || filesOnly(starter) {
			break // grep python3, tee bash
		}
		if shells[base] || winShells[base] || interpreter.MatchString(base) || isSQLClient(base) || base == "ssh" ||
			i == 0 && slices.Contains([]string{"eval", "source", "."}, base) {
			at, name = i, base
		}
	}
	if at < 0 {
		return false
	}
	for _, r := range redirs {
		switch r.Op {
		case syntax.RdrIn:
			fed = true
		case syntax.Hdoc, syntax.DashHdoc:
			fed = fed || r.Hdoc != nil && substitutes(r.Hdoc)
		case syntax.WordHdoc:
			fed = fed || onlyFilledIn(r.Word) || substitutes(r.Word)
		}
	}
	rest := args[at+1:]
	if name == "ssh" {
		return sshUnseen(rest, fed)
	}
	given, coded, reads := false, false, false // a script to run, code, or the word to read it from the input
	for i, w := range rest {
		text, known := literal(w.Parts, false)
		option := known && len(text) > 1 && text[0] == '-'
		if winShells[name] && option && strings.HasPrefix(strings.ToLower(text), "-e") {
			return true // -EncodedCommand
		}
		before := ""
		if i > 0 {
			before, _ = literal(rest[i-1].Parts, false)
		}
		code := name == "eval" || given && name == "sqlite3" ||
			strings.HasPrefix(before, "-") && slices.Contains(codeOptions, strings.TrimLeft(before, "-"))
		if code && (onlyFilledIn(w) || substitutes(w) || w.Lit() == "{}") || !given && !option && opens(w) {
			return true
		}
		coded = coded || code
		reads = reads || !given && !coded && (text == "-" || text == "-s")
		given = given || !option && text != "-"
	}
	if !given && !coded && (starter == "xargs" || starter == "parallel") {
		return true // which add the code: xargs sh -c
	}
	return fed && (reads || !coded && (!given || isSQLClient(name)))
}

// sshUnseen reads the command for the other machine, which gets what ssh reads.
func sshUnseen(words []*syntax.Word, fed bool) bool {
	for len(words) > 0 {
		option := words[0].Lit()
		if !strings.HasPrefix(option, "-") {
			break
		}
		words = words[1:]
		if len(option) == 2 && strings.Contains("BbcDEeFIiJLlmOopQRSWw", option[1:]) && len(words) > 0 {
			words = words[1:]
		}
	}
	if len(words) < 2 { // the host
		return fed
	}
	var text []string
	for _, w := range words[1:] {
		if onlyFilledIn(w) && len(words) == 2 {
			return true
		}
		word, known := literal(w.Parts, false)
		if !known {
			word = "x"
		}
		text = append(text, word)
	}
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(strings.Join(text, " ")), "")
	return err != nil || runsUnseen(file, fed)
}

// onlyFilledIn reports a word that is nothing but what the shell puts there.
func onlyFilledIn(w *syntax.Word) bool { return filler(w) != nil }

// filler gives that part, nil for any other word.
func filler(w *syntax.Word) syntax.WordPart {
	parts := w.Parts
	if len(parts) == 1 {
		if q, ok := parts[0].(*syntax.DblQuoted); ok {
			parts = q.Parts
		}
	}
	if len(parts) == 1 {
		switch parts[0].(type) {
		case *syntax.ParamExp, *syntax.CmdSubst:
			return parts[0]
		}
	}
	return nil
}

func substitutes(w *syntax.Word) (is bool) {
	syntax.Walk(w, func(node syntax.Node) bool {
		if _, ok := node.(*syntax.CmdSubst); ok {
			is = true
		}
		return !is
	})
	return is
}

// opens reports a word that names what another command prints as a file: bash <(curl ...).
func opens(w *syntax.Word) bool {
	return slices.ContainsFunc(w.Parts, func(p syntax.WordPart) bool { _, ok := p.(*syntax.ProcSubst); return ok })
}
