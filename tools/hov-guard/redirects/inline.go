package main

import (
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
)

// Code typed into a command for Python, Node, Ruby, Perl or PHP that deletes a folder by
// itself, where no rm runs that could be checked, or that hands a shell a command.

var interpreter = regexp.MustCompile(`^(?:python[\d.]*|node|nodejs|bun|tsx|ts-node|ruby|perl|php)$`)

var (
	treeDelete = regexp.MustCompile(`\b(?:rmtree|remove_tree|rm_rf|rm_r|rm(?:dir)?(?:Sync)?)\(`)
	wholeTree  = map[string]bool{"rmtree(": true, "remove_tree(": true, "rm_rf(": true, "rm_r(": true}
	shellCall  = regexp.MustCompile(`\b(?:os\.(?:system|popen)|subprocess\.\w+|system|shell_exec|passthru|(?:exec|spawn)(?:Sync)?|exec(?:File)?(?:Sync)?|popen)\(`)
	// Ruby and Perl need no brackets around what a call is given.
	bracketless  = regexp.MustCompile(`\b(rmtree|remove_tree|rm_rf|rm_r|system|exec)[ \t]+(["'][^"'\n]*["']|Dir\.home|ENV\[["']HOME["']\]|\$ENV\{["']?HOME["']?\})`)
	childProcess = regexp.MustCompile(`child_process|shelljs`)
	inList       = regexp.MustCompile(`["']((?:[^"'\\]|\\.)*)["']`)
	recursive    = regexp.MustCompile(`\brecursive["']?\s*:\s*true\b`)

	// The first argument of such a call, whole: the home folder by name, a path in
	// quotes, or either of them handed through Path, str or expanduser.
	homeByName = regexp.MustCompile(`^(?:(?:pathlib\.)?Path\.home\(\)|os\.(?:environ\[["']HOME["']\]|environ\.get\(["']HOME["']\)|getenv\(["']HOME["']\))|` +
		`(?:(?:os|require\(["'](?:node:)?os["']\))\.)?homedir\(\)|process\.env\.HOME|Dir\.home|ENV\[["']HOME["']\]|\$ENV\{["']?HOME["']?\}|getenv\(["']HOME["']\))$`)
	quotedPath = regexp.MustCompile("^[rRfFbBuU]{0,2}[\"'`]([^\"'`\\n]+)[\"'`]$")
	handedPath = regexp.MustCompile(`^(?:(.+)\.expanduser\(\)|(?:os\.path\.)?expanduser\((.+)\)|(?:pathlib\.Path|Path|str)\((.+)\))$`)
	pathNamed  = regexp.MustCompile(`^\s*path\s*=\s*`)
	// In a cell of omp, sh("...") and in JavaScript sh`...` hand a shell a command.
	cellShell    = regexp.MustCompile(`\bsh\(`)
	cellTemplate = regexp.MustCompile("\\bsh`")
	inBraces     = regexp.MustCompile("\\{([^{}]*\\bsh[(`][^{}]*)\\}") // code within a string: `${...}`, f"{...}"
	filledIn     = regexp.MustCompile(`\$\{[^}]*\}`)
	namedCommand = regexp.MustCompile(`^\s*command\s*=\s*`)

	// A path with one more written out behind it.
	pathJoined = regexp.MustCompile("^(.+?)(?:\\s*([/+])\\s*|\\.joinpath\\()([rRbBuU]{0,2}[\"'`][^\"'`\\n]+[\"'`])\\)?$")
	pathJoin   = regexp.MustCompile(`^(?:(?:os\.path|path|File|require\(["'](?:node:)?path["']\))\.)?(?:join|resolve)\(`)
)

// hashed reports a language whose comments start with #, not with //.
func hashed(language string) bool {
	return strings.HasPrefix(language, "python") || language == "ruby" || language == "perl"
}

// inline judges the folders such code deletes, when they are written out in the call.
// A folder in a variable is left alone.
func (d *decider) inline(st *syntax.Stmt, run running, sh *shell) {
	// Which of them start a comment with # and which with //.
	python := hashed(run.name)
	var folders []word
	code := d.code(st, run, sh, python)
	if run.name == "ruby" || run.name == "perl" {
		code = bracketless.ReplaceAllString(code, "$1($2)")
	}
	d.codeAsks(run, code)
	scripts := shellTexts(code, run.name)
	if d.cells {
		scripts = append(scripts, cellTexts(code, python)...)
	}
	for _, script := range scripts {
		in := shell{cwd: run.cwd, named: sh.named, skip: run.skip, depth: sh.depth + 1, env: sh.env}
		d.script(script, &in)
	}
	for _, args := range deletes(code, python) {
		if path, ok := d.folder(pathNamed.ReplaceAllString(args[0], ""), false, strings.HasPrefix(run.name, "python")); ok {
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
	valued := []string{"-W", "-X", "-r", "--require", "--import"}
	switch run.name {
	case "php":
		valued = []string{"-d", "-c"}
	case "perl": // where -W and -X are switches
		valued = nil
	}
	for args := d.spelled(run); len(args) > 0 && args[0] != "-"; {
		if _, rest, ok := valueOption(args, valued...); ok {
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
		if run.name == "php" {
			if !strings.HasSuffix(arg, "r") {
				continue
			}
		} else if run.name == "ruby" || run.name == "perl" {
			if strings.ContainsRune("MIxi", rune(arg[1])) || !strings.HasSuffix(strings.ToLower(arg), "e") {
				continue
			}
		} else if python {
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

// folder gives the path an argument names, when all of it is written out there. In Python an
// absolute part of a path starts it over; elsewhere it goes behind the ones before it.
func (d *decider) folder(arg string, expands, restarts bool) (string, bool) {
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
	if start := pathJoin.FindString(arg); start != "" && strings.HasSuffix(arg, ")") {
		parts := arguments(arg[len(start):], false)
		for i, part := range parts {
			text, ok := d.folder(part, expands, restarts)
			if !ok {
				return "", false
			}
			if parts[i] = text; i > 0 && !(filepath.IsAbs(text) && (restarts || strings.HasSuffix(start, "resolve("))) {
				parts[i] = filepath.Join(parts[i-1], text)
			}
		}
		if len(parts) > 0 {
			return parts[len(parts)-1], true
		}
	}
	if m := handedPath.FindStringSubmatch(arg); m != nil {
		return d.folder(m[1]+m[2]+m[3], expands || m[3] == "", restarts)
	}
	if m := pathJoined.FindStringSubmatch(arg); m != nil {
		front, ok := d.folder(m[1], expands, restarts)
		behind, plain := d.folder(m[3], false, restarts)
		switch {
		case !ok || !plain:
			return "", false
		case m[2] == "+":
			return front + behind, true
		case filepath.IsAbs(behind):
			return behind, true
		}
		return filepath.Join(front, behind), true
	}
	return "", false
}

// deletes finds the calls in code that delete a whole folder, and gives the arguments
// of each. A call in a comment, or in text the code only holds, is not one.
func deletes(code string, python bool) (found [][]string) {
	calls(code, python, treeDelete, func(name string, args []string) {
		if wholeTree[name] || recursive.MatchString(strings.Join(args[1:], ",")) {
			found = append(found, args)
		}
	})
	return found
}

// cellTexts gives the commands that a cell of omp hands its shell, when they are written out.
func cellTexts(code string, python bool) (scripts []string) {
	calls(code, python, cellShell, func(_ string, args []string) {
		text := strings.TrimSpace(namedCommand.ReplaceAllString(args[0], ""))
		if m := quotedText.FindStringSubmatch(text); m != nil && !(strings.ContainsAny(m[1], "fF") && strings.Contains(text, "{")) {
			scripts = append(scripts, escaped.Replace(m[2]+m[3]+m[4]+m[5]))
		}
	})
	if !python {
		outside(code, false, cellTemplate, func(_, end int) {
			if last := skipped(code, end-1, false); last > end {
				scripts = append(scripts, filledIn.ReplaceAllString(code[end:last-1], `"$$HOV_VALUE"`))
			}
		})
	}
	for _, m := range inBraces.FindAllStringSubmatch(code, -1) {
		scripts = append(scripts, cellTexts(m[1], python)...)
	}
	return scripts
}

// shellTexts gives the commands that code hands to a shell or starts a program with, when
// they are written out whole.
func shellTexts(code, language string) (scripts []string) {
	// Python's own exec is for Python, and in JavaScript every pattern has one.
	elsewise := strings.HasPrefix(language, "python") || !slices.Contains([]string{"ruby", "perl", "php"}, language) && !childProcess.MatchString(code)
	calls(code, hashed(language), shellCall, func(name string, args []string) {
		if elsewise && name == "exec(" {
			return
		}
		words := []string{strings.TrimSpace(args[0])}
		if strings.HasPrefix(words[0], "[") || len(args) > 1 && strings.HasPrefix(strings.TrimSpace(args[1]), "[") {
			// A program and its words, one by one.
			if !strings.HasPrefix(words[0], "[") {
				words = append(words, args[1])
			}
			var script []string
			for _, m := range inList.FindAllStringSubmatch(strings.Join(words, " "), -1) {
				script = append(script, "'"+strings.ReplaceAll(m[1], "'", "")+"'")
			}
			scripts = append(scripts, strings.Join(script, " "))
			return
		}
		text := words[0]
		if m := quotedText.FindStringSubmatch(text); m != nil && !(strings.ContainsAny(m[1], "fF") && strings.Contains(text, "{")) {
			scripts = append(scripts, escaped.Replace(m[2]+m[3]+m[4]+m[5]))
		}
	})
	return scripts
}

var (
	quotedText = regexp.MustCompile("^([rRfFbBuU]{0,2})(?:\"\"\"((?s:.*))\"\"\"|'''((?s:.*))'''|\"((?:[^\"\\\\]|\\\\.)*)\"|['`]((?:[^'`\\\\]|\\\\.)*)['`])$")
	escaped    = strings.NewReplacer(`\n`, "\n", `\"`, `"`, `\'`, "'", "\\`", "`", `\\`, `\`)
)

// calls finds what code calls by one of these names, outside comments and text, and gives
// the name with its bracket and the arguments.
func calls(code string, python bool, names *regexp.Regexp, each func(name string, args []string)) {
	outside(code, python, names, func(start, end int) {
		if args := arguments(code[end:], python); len(args) > 0 {
			each(code[start:end], args)
		}
	})
}

// outside gives each match that starts neither in a string nor in a comment.
func outside(code string, python bool, what *regexp.Regexp, each func(start, end int)) {
	found := what.FindAllStringIndex(code, -1)
	for i := 0; i < len(code) && len(found) > 0; {
		if end := skipped(code, i, python); end > i {
			i = end
			continue
		}
		for len(found) > 0 && found[0][0] < i {
			found = found[1:]
		}
		if len(found) > 0 && found[0][0] == i {
			each(found[0][0], found[0][1])
		}
		i++
	}
}

var quoteMark = regexp.MustCompile("^\\?\\\\?[\"'`](?:[\\s;,)\\]}]|$)")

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
	case python && q == '#' && !strings.HasPrefix(rest, "#{"), !python && strings.HasPrefix(rest, "//"):
		return until(i, "\n")
	case !python && strings.HasPrefix(rest, "/*"):
		return until(i+2, "*/")
	case python && q == '?' && i > 0 && strings.IndexByte(" (,=", code[i-1]) >= 0 && quoteMark.MatchString(rest): // Ruby's ?"
		return i + len(strings.TrimRight(quoteMark.FindString(rest), " \t\n;,)]}"))
	case q == '/':
		// After a value it divides. Anywhere else it starts a pattern, which can hold
		// what looks like a comment or a quote.
		before := strings.TrimRight(code[max(0, i-64):i], " \t\n")
		starts := "(,=:[!&|?{};>+"
		if python {
			starts = "(,=~[&|!{;" // in Ruby and Perl
		}
		if before == "" && python || before != "" && !strings.ContainsRune(starts, rune(before[len(before)-1])) && (python || !strings.HasSuffix(before, "return")) {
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
func arguments(code string, python bool) []string { return argumentsIn(code, python, 4096) }

// argumentsIn looks for that bracket in the first so many characters.
func argumentsIn(code string, python bool, most int) (args []string) {
	code = code[:min(len(code), most)]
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
