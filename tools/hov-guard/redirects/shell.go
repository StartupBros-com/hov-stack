package main

import "mvdan.cc/sh/v3/syntax"

type shellInput struct {
	Offset uint    `json:"offset"`
	Source string  `json:"source"`
	Body   *report `json:"body"`
}

// Distinguish data from a direct shell handoff. Never merge a second
// interpreter's offsets into the outer script's coordinate system.
func directShell(st *syntax.Stmt, descend bool, signals *assessment) (shellInput, bool) {
	call, ok := st.Cmd.(*syntax.CallExpr)
	if !ok || len(call.Args) == 0 {
		return shellInput{}, false
	}
	name, _ := literal(call.Args[0].Parts, false)
	var lang syntax.LangVariant
	switch name {
	case "bash", "/bin/bash", "/usr/bin/bash":
		lang = syntax.LangBash
	case "sh", "/bin/sh", "/usr/bin/sh":
		lang = syntax.LangPOSIX
	default:
		return shellInput{}, false
	}
	shell := shellInput{Offset: call.Pos().Offset(), Source: "unknown"}
	if !descend {
		return shell, true
	}
	args := call.Args[1:]
	var code, option string
	if len(args) > 0 {
		option = args[0].Lit()
		if signals != nil {
			// Recognize quoted flags without changing the legacy inventory.
			option, _ = literal(args[0].Parts, false)
		}
	}
	switch {
	case len(args) >= 2 && option == "-c":
		var fixed bool
		code, fixed = literal(args[1].Parts, false)
		if !fixed {
			return shell, true
		}
		shell.Source = "command"
	case len(args) == 0 || (len(args) == 1 && option == "-s"):
		if len(st.Redirs) != 1 {
			return shell, true
		}
		doc := st.Redirs[0]
		if doc.Op != syntax.Hdoc || doc.N != nil || len(doc.Word.Parts) != 1 {
			return shell, true
		}
		switch delim := doc.Word.Parts[0].(type) {
		case *syntax.SglQuoted:
			if delim.Dollar {
				return shell, true
			}
		case *syntax.DblQuoted:
			if delim.Dollar {
				return shell, true
			}
		default:
			return shell, true
		}
		if doc.Hdoc != nil {
			code = doc.Hdoc.Lit()
			if code == "" {
				return shell, true
			}
		}
		shell.Source = "heredoc"
	default:
		return shell, true
	}
	body := inspect(code, lang, false, signals)
	shell.Body = &body
	return shell, true
}
