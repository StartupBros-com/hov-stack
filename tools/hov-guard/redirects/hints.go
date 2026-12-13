package main

import (
	"strings"

	"mvdan.cc/sh/v3/syntax"
)

// This describes the source, not the values at runtime. Keep the target
// dynamic: e.g. even a simple call can change a variable during expansion.
func noteLoop(loop *syntax.ForClause, hints map[*syntax.Redirect]string) {
	it, ok := loop.Loop.(*syntax.WordIter)
	if !ok || loop.Select || it.Name == nil || len(it.Items) == 0 || len(loop.Do) == 0 {
		return
	}
	for _, item := range it.Items {
		s, fixed := literal(item.Parts, false)
		if !fixed || s == "" || s == "." || s == ".." || strings.ContainsAny(s, "/ \t\r\n*?[]") {
			return
		}
	}
	// Inspect the first simple call only. Don't carry a binding across even
	// one intervening command, branch, pipeline or nested shell.
	first := loop.Do[0]
	call, ok := first.Cmd.(*syntax.CallExpr)
	if !ok || first.Background || len(call.Assigns) != 0 {
		return
	}
	for _, r := range first.Redirs {
		if prefix, ok := loopLeaf(r.Word.Parts, it.Name.Value); ok {
			hints[r] = "loop_leaf"
			if target(prefix, true) == "tmp_spelling" {
				hints[r] = "tmp_loop_leaf"
			}
		}
	}
}

// Exactly one plain $name or ${name} in the last component, with the
// entire word optionally in double quotes. Other expansions stay unmarked.
func loopLeaf(parts []syntax.WordPart, name string) (string, bool) {
	quoted := false
	if len(parts) == 1 {
		if q, ok := parts[0].(*syntax.DblQuoted); ok && !q.Dollar {
			parts, quoted = q.Parts, true
		}
	}
	for i, part := range parts {
		p, ok := part.(*syntax.ParamExp)
		if !ok {
			continue
		}
		if p.Param == nil || p.Param.Value != name {
			return "", false
		}
		// Longer forms (index, default, replacement, indirection, etc.)
		// aren't a plain reference, even when the parameter name matches.
		width := len(name) + 1
		if !p.Short {
			width += 2
		}
		if int(p.End().Offset()-p.Pos().Offset()) != width {
			return "", false
		}
		prefix, before := literal(parts[:i], quoted)
		suffix, after := literal(parts[i+1:], quoted)
		return prefix, before && after && !strings.Contains(suffix, "/")
	}
	return "", false
}
