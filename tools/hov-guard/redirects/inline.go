package main

import (
	"regexp"
	"strings"

	"mvdan.cc/sh/v3/syntax"
)

// Code typed into a command for Python or Node that deletes a folder by itself, where
// no rm runs that could be checked.

var interpreter = regexp.MustCompile(`^(?:python[\d.]*|node|nodejs|bun)$`)

var (
	treeDelete = regexp.MustCompile(`\b(?:rmtree|rm(?:dir)?(?:Sync)?)\(`)
	recursive  = regexp.MustCompile(`\brecursive["']?\s*:\s*true\b`)

	// The first argument of such a call, whole: the home folder by name, a path in
	// quotes, or either of them handed through Path, str or expanduser.
	homeByName = regexp.MustCompile(`^(?:(?:pathlib\.)?Path\.home\(\)|os\.(?:environ\[["']HOME["']\]|environ\.get\(["']HOME["']\)|getenv\(["']HOME["']\))|` +
		`(?:(?:os|require\(["'](?:node:)?os["']\))\.)?homedir\(\)|process\.env\.HOME)$`)
	quotedPath = regexp.MustCompile("^[rRfFbBuU]{0,2}[\"'`]([^\"'`\\n]+)[\"'`]$")
	handedPath = regexp.MustCompile(`^(?:(.+)\.expanduser\(\)|(?:os\.path\.)?expanduser\((.+)\)|(?:pathlib\.Path|Path|str)\((.+)\))$`)
	pathNamed  = regexp.MustCompile(`^\s*path\s*=\s*`)
)

// inline judges the folders such code deletes, when they are written out in the call.
// A folder in a variable, or one that is joined together, is left alone.
func (d *decider) inline(st *syntax.Stmt, run running, sh *shell) {
	python := strings.HasPrefix(run.name, "python")
	var folders []word
	for _, args := range deletes(d.code(st, run, sh, python), python) {
		if path, ok := d.folder(pathNamed.ReplaceAllString(args[0], ""), false); ok {
			folders = append(folders, word{text: path, known: true})
		}
	}
	if len(folders) == 0 {
		return
	}
	placed, _ := place(run, folders, true)
	d.jobs = append(d.jobs, job{unchecked: true, run: func() {
		d.judge(run, placed, "The "+run.name+" code in it deletes this folder itself, so nothing checks it when it runs.")
	}})
}

// code gives the program text an interpreter is handed in the command, "" when it runs
// a file or a module.
func (d *decider) code(st *syntax.Stmt, run running, sh *shell, python bool) string {
	for args := d.spelled(run); len(args) > 0 && args[0] != "-"; {
		if _, rest, ok := valueOption(args, "-W", "-X", "-r", "--require", "--import"); ok {
			args = rest
			continue
		}
		if text, _, ok := valueOption(args, "--eval", "--print"); ok {
			return text
		}
		arg := args[0]
		if len(arg) < 2 || arg[0] != '-' {
			return ""
		}
		args = args[1:]
		if arg[1] == '-' {
			continue
		}
		// The letter that brings the code ends a bundle of short options.
		if python {
			k := strings.IndexAny(arg, "cm")
			switch {
			case k < 0:
				continue
			case arg[k] == 'm':
				return ""
			case k+1 < len(arg):
				return arg[k+1:]
			}
		} else if strings.Trim(arg[1:], "pe") != "" {
			continue
		}
		if len(args) == 0 {
			return ""
		}
		return args[0]
	}
	r := stdinDocument(d.redirs(st, sh))
	switch {
	case r == nil:
		return ""
	case r.Op == syntax.WordHdoc:
		text, _ := d.handed(r.Word.Parts, "")
		return text
	case r.Hdoc == nil:
		return ""
	case bare(r.Word):
		text, _ := d.handed(r.Hdoc.Parts, "$`\\")
		return text
	}
	return r.Hdoc.Lit()
}

// folder gives the path an argument names, when all of it is written out there.
func (d *decider) folder(arg string, expands bool) (string, bool) {
	arg = strings.TrimSpace(arg)
	home := d.homeVar
	if d.homeless {
		home = ""
	}
	if homeByName.MatchString(arg) {
		return home, home != ""
	}
	if m := quotedPath.FindStringSubmatch(arg); m != nil {
		text := m[1]
		if rest, ok := strings.CutPrefix(text, "~"); ok {
			if !expands || home == "" || (rest != "" && rest[0] != '/') {
				return "", false
			}
			text = home + rest
		}
		return text, !strings.ContainsAny(text, "{$"+string(elsewhere))
	}
	if m := handedPath.FindStringSubmatch(arg); m != nil {
		return d.folder(m[1]+m[2]+m[3], expands || m[3] == "")
	}
	return "", false
}

// deletes finds the calls in code that delete a whole folder, and gives the arguments
// of each. A call in a comment, or in text the code only holds, is not one.
func deletes(code string, python bool) (calls [][]string) {
	found := treeDelete.FindAllStringIndex(code, -1)
	for i := 0; i < len(code) && len(found) > 0; {
		if end := skipped(code, i, python); end > i {
			i = end
			continue
		}
		for len(found) > 0 && found[0][0] < i {
			found = found[1:]
		}
		if len(found) > 0 && found[0][0] == i {
			name, args := code[i:found[0][1]], arguments(code[found[0][1]:], python)
			if len(args) > 0 && (name == "rmtree(" || recursive.MatchString(strings.Join(args[1:], ","))) {
				calls = append(calls, args)
			}
		}
		i++
	}
	return calls
}

// skipped gives the end of the comment, the quoted text or the JavaScript pattern that
// starts at i, or i when none does.
func skipped(code string, i int, python bool) int {
	until := func(from int, mark string) int {
		if k := strings.Index(code[min(from, len(code)):], mark); k >= 0 {
			return from + k + len(mark)
		}
		return len(code)
	}
	rest := code[i:]
	switch q := rest[0]; {
	case python && q == '#', !python && strings.HasPrefix(rest, "//"):
		return until(i, "\n")
	case !python && strings.HasPrefix(rest, "/*"):
		return until(i+2, "*/")
	case !python && q == '/':
		// After a value it divides. Anywhere else it starts a pattern, which can hold
		// what looks like a comment or a quote.
		before := strings.TrimRight(code[max(0, i-64):i], " \t\n")
		if before != "" && !strings.ContainsRune("(,=:[!&|?{};>+", rune(before[len(before)-1])) && !strings.HasSuffix(before, "return") {
			return i
		}
		for j, class := i+1, false; j < len(code) && code[j] != '\n'; j++ {
			switch {
			case code[j] == '\\':
				j++
			case code[j] == '[':
				class = true
			case code[j] == ']':
				class = false
			case code[j] == '/' && !class:
				return j + 1
			}
		}
	case python && (strings.HasPrefix(rest, `"""`) || strings.HasPrefix(rest, "'''")):
		return until(i+3, rest[:3])
	case q == '"' || q == '\'' || (q == '`' && !python):
		for j := i + 1; j < len(code); j++ {
			switch {
			case code[j] == '\\':
				j++
			case code[j] == q:
				return j + 1
			case code[j] == '\n' && q != '`':
				return j
			}
		}
		return len(code)
	}
	return i
}

// arguments splits what follows an opening bracket, up to the one that closes it. It
// gives nothing when that is not in the next few lines.
func arguments(code string, python bool) (args []string) {
	code = code[:min(len(code), 4096)]
	depth, from := 0, 0
	for i := 0; i < len(code); {
		if end := skipped(code, i, python); end > i {
			i = end
			continue
		}
		switch code[i] {
		case '(', '[', '{':
			depth++
		case ')', ']', '}':
			if depth == 0 {
				return append(args, code[from:i])
			}
			depth--
		case ',':
			if depth == 0 {
				args, from = append(args, code[from:i]), i+1
			}
		}
		i++
	}
	return nil
}
