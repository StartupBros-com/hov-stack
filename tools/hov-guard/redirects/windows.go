package main

import (
	"cmp"
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// A session on Windows runs PowerShell, and one in WSL can start it. Windows holds the
// physical disks and the one file a whole WSL system lives in. What a Windows shell is handed
// is read as text, one statement at a time: there is no PowerShell or cmd parser here.

// Windows programs an agent can start by themselves that are judged like a statement.
var winTools = map[string]bool{"diskpart": true, "diskpart.exe": true, "vssadmin": true, "vssadmin.exe": true,
	"wbadmin": true, "wbadmin.exe": true, "wmic": true, "wmic.exe": true, "format.com": true}

var (
	// Where a statement starts, also in the text one shell hands to another (-Command, /c).
	winStart = `(?i)(?:=\s*|(?:^|[{(]|[\s"'][-/]c(?:ommand)?\s)[\s"'(&.]*)`

	winDisk = regexp.MustCompile(winStart + `(?:(?:clear-disk|format-volume|initialize-disk|remove-partition|remove-virtualdisk|reset-physicaldisk|diskpart(?:\.exe)?)\b` +
		`|format(?:\.com)?(?:\s+/\S+)*\s+[a-z]:|vssadmin(?:\.exe)?\s+delete\b|wbadmin(?:\.exe)?\s+delete\b|wmic(?:\.exe)?\s.*\bshadowcopy\b.*\bdelete\b)`)
	winDelete  = regexp.MustCompile(winStart + `(?:(?:remove-item|ri|rm|rmdir|rd|del|erase)(?:\s|/[sq]\b)|\[(?:system\.)?io\.(?:directory|file)\]::delete\()`)
	winRecurse = regexp.MustCompile(`(?i)\s-r(?:e(?:c(?:u(?:r(?:se?)?)?)?)?)?(?:[\s"'})]|:\$true|:?$)|(?:\s|\b(?:rmdir|rd|del|erase))(?:/[a-z](?::\w+)?)*/s\b|directory\]::delete\(.*\$true`)
	// -WhatIf:$false is the real thing.
	winDry  = regexp.MustCompile(`(?i)\s-whatif(?::\$true)?(?:[\s"'})]|$)`)
	winWord = regexp.MustCompile(`"[^"]*"|'[^']*'|[^\s,()"']+`)
	// A drive, Windows itself, a user's folder, or a WSL system's home seen from outside.
	winWhole = regexp.MustCompile(`(?i)^(?:(?:[a-z]:|%systemdrive%|\$env:systemdrive)(?:[\\/]+(?:windows|users(?:[\\/]+[^\\/]+)?|programdata|program(?: files(?: \(x86\))?)?))?` +
		`|~|\$home|\$env:(?:userprofile|systemroot|windir)|%(?:userprofile|systemroot|windir)%` +
		`|\\\\wsl(?:\$|\.localhost)\\[^\\]+(?:\\home(?:\\[^\\]+)?)?)[\\/]*(?:\*(?:\.\*)?)?$`)
	// Everything in a folder, listed into a delete that names nothing itself.
	winListed   = regexp.MustCompile(`(?s)` + winStart + `(?:get-childitem|gci|ls|dir|get-item|gi|resolve-path)(?:\s+(.*))?$`)
	winGoes     = regexp.MustCompile(`(?is)^[\s"'&.]*(?:cd|chdir|sl|set-location|pushd|push-location)\s+(.*)$`)
	winReturns  = regexp.MustCompile(`(?i)^[\s"'&.]*(?:popd|pop-location)\b`)
	winRoot     = regexp.MustCompile(`^(?:([A-Za-z]):)?/*$`)
	winNarrowed = regexp.MustCompile(`(?i)-(?:fi|inc|exc)`)
	winDiskFile = regexp.MustCompile(`(?i)\.vhdx?$`)
	winOption   = regexp.MustCompile(`(?i)^(?:-(?:c|command|commandwithargs)|/[ckr])$`)
	winDrive    = regexp.MustCompile(`^[A-Za-z]:/[^/]`)
	aDrive      = regexp.MustCompile(`^` + host.Drives + `[a-z](?:/|$)`)
	winBeside   = regexp.MustCompile(`(?i)\s-(?:fi\w*|inc\w*|exc\w*|e\w*a\w*|ea)[\s:]+(?:"[^"]*"|'[^']*'|[^\s;|]+)|\s[\d*]?>\S+`) // options with a value that is no folder
	winTold     = regexp.MustCompile(`(?i)^(?:[\s,@()]|"[^"]*"|'[^']*'|\$(?:_|psitem)\b(?:\.\w+)?)*$`)                            // in brackets, and not worked out there
	winSplat    = regexp.MustCompile(`(?i)\s@[a-z_]|\s-r[a-z]*:\s*(?:\(|\$(?:[^ft\s]|[ft][^ar]))`)                                // whether it is recursive only shows then
	winSpoken   = regexp.MustCompile(`"[^"]*"|'[^']*'`)
	winBraced   = regexp.MustCompile(`\$\{([\w:]+)\}`)
	winConstant = regexp.MustCompile(`(?i)^\$(?:true|false|null|(?:_|psitem)(?:\.(?:fullname|pspath))?)$`) // the last is what a pipe feeds
	winStarts   = regexp.MustCompile(`(?i)^(?:~|\$home|\$\{home\}|\$env:(\w+)|%(\w+)%)(?:/|$)`)
	winAssigns  = regexp.MustCompile(`^\s*\$[\w:]+\s*=\s*`)
	winGroup    = regexp.MustCompile(`[({][^(){}]*[)}]`)
	winTyped    = strings.NewReplacer("“", `"`, "”", `"`, "„", `"`, "‘", "'", "’", "'", "‚", "'", "‛", "'", "–", "-", "—", "-", "―", "-") // the same to PowerShell
	winHere     = regexp.MustCompile(`^[ \t]*\r?\n`)
	winHands    = regexp.MustCompile(`(?i)[-/](?:c|k|command)\s*$`)
	winHanded   = regexp.MustCompile(`(?i)(?:^|\s)[-/](?:c|k|command)\s`)
	winScript   = regexp.MustCompile(`(?i)^-f(?:i(?:le?)?)?$`)
	winValued   = regexp.MustCompile(`(?i)^-(?:ex\w*|ep|w|wi\w*|inputformat|outputformat|of|if|version|v|psconsolefile|configurationname|workingdirectory|wd)$`)
)

// Other ways to write what the patterns above look for.
var winSame = []struct {
	text *regexp.Regexp
	as   string
}{
	{regexp.MustCompile(`(?i)\$\{(env:\w+|home)\}`), `$$$1`},                                     // ${env:USERPROFILE}
	{regexp.MustCompile(`(?i)(\s-(?:p(?:a(?:th?)?)?|pspath|l(?:i\w*|p))):`), `$1 `},              // -LiteralPath:C:\a
	{regexp.MustCompile(`(?i)\\\\(?:localhost|127\.0\.0\.1|[.?])\\([a-z])[$:]`), `$1:`},          // \\?\C:\a, \\localhost\c$\a
	{regexp.MustCompile(`(?i)\b(?:microsoft\.powershell\.management|storage)\\([a-z]+-)`), `$1`}, // Storage\Clear-Disk
	{regexp.MustCompile(`(?i)([\\/][^\\/\s"';|&.]+)\.+(["'\s;|&\\/]|$)`), `$1$2`},                // C:\Users.
}

// handedToWindows gives the text a Windows shell runs: what follows its own options. A
// script file is not read.
func handedToWindows(text []string) string {
	for len(text) > 0 && (strings.HasPrefix(text[0], "-") || strings.HasPrefix(text[0], "/")) {
		option := text[0]
		text = text[1:]
		switch {
		case winOption.MatchString(option):
			return strings.Join(text, " ")
		case winScript.MatchString(option):
			return ""
		case winValued.MatchString(option) && len(text) > 0:
			text = text[1:]
		}
	}
	return strings.Join(text, " ")
}

// windows refuses erasing a disk, a volume or the backups on the Windows side, and
// deleting a drive, Windows, a user's folder or the disk file of a virtual machine.
func (d *decider) windows(run running) {
	text := handedToWindows(d.spelled(run))
	if winTools[run.name] {
		text = run.name + " " + strings.Join(d.spelled(run), " ")
	}
	// A quote written \" for the shell in between is a quote to the one that reads it.
	if !d.native {
		text = strings.ReplaceAll(text, `\"`, `"`)
	}
	if strings.HasPrefix(run.name, "powershell") || strings.HasPrefix(run.name, "pwsh") {
		text = winPlain(text)
	}
	for _, same := range winSame {
		text = same.text.ReplaceAllString(text, same.as)
	}
	from := []string{"It would be deleted from the Windows side."}
	if host.Windows {
		from = nil
	}
	var placed []string
	defer func() {
		if len(placed) > 0 {
			d.jobs = append(d.jobs, job{unchecked: true, run: func() { d.judge(run, placed, from...) }})
		}
	}()
	for _, s := range winStatements(run.cwd, text) {
		statement := s.text
		for _, value := range winMeant(statement) {
			d.meantOnWindows(s.cwd, value)
		}
		if winDry.MatchString(statement) {
			continue
		}
		if winDisk.MatchString(statement) {
			d.refuse(answer{Rule: ruleWindows, Fixed: true}, refused,
				"This erases a disk, a volume or the backups of Windows, and nothing on this machine keeps a copy.", askFirst)
			return
		}
		at := winDelete.FindStringIndex(statement)
		if at == nil {
			continue
		}
		rest := statement[at[0]:]
		if winRecurse.MatchString(rest) && namesWhole(rest) || slices.ContainsFunc(winWord.FindAllString(rest, -1), func(w string) bool {
			return winDiskFile.MatchString(strings.Trim(w, `"'`))
		}) {
			d.wholesaleOnWindows()
			return
		}
		m := winListed.FindStringSubmatch(s.piped)
		if texts, ok := winWritten(s.piped); m == nil && ok { // 'C:\a' | Remove-Item
			m = []string{"", texts}
		}
		if winSplat.MatchString(winSpoken.ReplaceAllString(rest, "")) {
			d.unsure.Store(true)
		}
		if !winRecurse.MatchString(rest) && (m == nil || !winRecurse.MatchString(m[0])) {
			continue
		}
		named, told := tells(s.cwd, statement[at[1]:])
		if told && !named { // it takes what it is fed
			if told = m != nil && !winNarrowed.MatchString(m[1]); told {
				_, told = tells(s.cwd, m[1])
			}
		}
		if !told {
			d.unsure.Store(true)
		}
		placed = append(placed, onDrives(s.cwd, statement[at[1]:])...)
		if m != nil && !winNarrowed.MatchString(m[1]) {
			if namesWhole(m[1]) {
				d.wholesaleOnWindows()
				return
			}
			if !slices.ContainsFunc(winWord.FindAllString(m[1], -1), func(w string) bool { return w[0] != '-' }) {
				m[1] = "*"
			}
			placed = append(placed, onDrives(s.cwd, m[1])...)
		}
	}
}

// onDrives gives the folders a statement names on a Windows drive as this system sees
// them, D:\old as /mnt/d/old. A path that starts from the folder the command runs in
// counts when that is on a drive, and a lone * is what the folder holds.
func onDrives(cwd, text string) (paths []string) {
	for _, w := range winWord.FindAllString(text, -1) {
		w = inWindows(strings.ReplaceAll(strings.Trim(w, `"'`), `\`, "/"))
		w = strings.TrimSuffix(strings.TrimSuffix(w, "/*.*"), "/*")
		switch {
		case (w == "*" || w == "*.*") && aDrive.MatchString(cwd):
			paths = append(paths, matching(cwd, "*")...)
		case winDrive.MatchString(w):
			paths = append(paths, host.Drives+strings.ToLower(w[:1])+strings.TrimRight(w[2:], "/"))
		case w == "" || strings.ContainsAny(w[:1], "-/$%~*") || strings.ContainsAny(w, ":{}[]"):
		case aDrive.MatchString(cwd):
			paths = append(paths, path.Join(cwd, w))
		}
	}
	return paths
}

// tells says of what a delete or a list is handed whether it names a folder, and whether the text
// tells which ones.
func tells(cwd, text string) (named, told bool) {
	text = winBeside.ReplaceAllString(winBraced.ReplaceAllString(text, "$$$1"), " ")
	var open []int
	for i := 0; i < len(text); i++ {
		switch c := text[i]; {
		case c == '"' || c == '\'':
			i += max(0, strings.IndexByte(text[i+1:], c)+1)
		case c == '(':
			open = append(open, i)
		case c == ')' && len(open) > 0:
			if len(open) == 1 && (!winTold.MatchString(text[open[0]:i]) || i+1 < len(text) && strings.IndexByte(".[", text[i+1]) >= 0) {
				return true, false
			}
			open = open[:len(open)-1]
		case c == ')' || c == '}': // what comes behind the block it is in is not handed to it
			text = text[:i]
		}
	}
	if len(open) > 0 {
		return true, false
	}
	for _, w := range winWord.FindAllString(text, -1) {
		if w = inWindows(strings.ReplaceAll(strings.Trim(w, `"'`), `\`, "/")); w == "" || w[0] == '-' || winConstant.MatchString(w) {
			continue
		}
		if named = true; strings.ContainsAny(w, "$%") || w != "*" && len(onDrives(cwd, `"`+w+`"`)) == 0 {
			return true, false
		}
	}
	return named, true
}

// goes gives the folder a Windows shell is in after a statement, "" when the text does not
// tell. first is where it began, which is where a popd leads back to.
func goes(first, cwd, statement string) string {
	parts := winParts(statement) // if ($there) { cd $there }
	for _, part := range parts {
		if winReturns.MatchString(part) {
			cwd = first
		} else if m := winGoes.FindStringSubmatch(part); m != nil {
			words := winWord.FindAllString(m[1], -1)
			at := slices.IndexFunc(words, func(w string) bool { return w[0] != '-' && !strings.EqualFold(w, "/d") })
			switch {
			case at >= 0:
				cwd = into(cwd, words[at])
			case len(parts) > 1: // cd (Split-Path $there)
				cwd = ""
			}
		}
	}
	return cwd
}

// into gives the folder that a cd to a name leads to.
func into(cwd, name string) string {
	name = inWindows(strings.ReplaceAll(strings.Trim(name, `"'`), `\`, "/"))
	if m := winRoot.FindStringSubmatch(name); m != nil && m[1] != "" {
		return host.Drives + strings.ToLower(m[1])
	}
	if strings.HasPrefix(name, "/") && aDrive.MatchString(cwd) {
		return path.Join(cwd[:len(host.Drives)+1], name)
	}
	if to := onDrives(cwd, `"`+name+`"`); len(to) == 1 && !strings.Contains(name, "*") {
		return to[0]
	}
	return ""
}

// inWindows writes out the home folder or a variable that a path starts with. In WSL these
// have other values here than they have on the Windows side.
func inWindows(name string) string {
	at := winStarts.FindStringSubmatch(name)
	if at == nil || !host.Windows {
		return name
	}
	value := os.Getenv(cmp.Or(at[1], at[2], "HOME"))
	if value == "" {
		return name
	}
	return strings.ReplaceAll(os.Native(value), `\`, "/") + "/" + name[len(at[0]):]
}

// winParts cuts a statement at its brackets, except the ones in quotes.
func winParts(statement string) (parts []string) {
	start := 0
	for i := 0; i < len(statement); i++ {
		switch c := statement[i]; c {
		case '(', ')', '{', '}':
			if strings.TrimSpace(statement[start:i]) != "" {
				parts = append(parts, statement[start:i])
			}
			start = i + 1
		case '"', '\'':
			if n := strings.IndexByte(statement[i+1:], c); n >= 0 {
				i += n + 1
			}
		}
	}
	return append(parts, statement[start:])
}

// forEveryShell gives what reads the same in Bash of a PowerShell command. The part in the
// brackets of `if ($x) { terraform destroy }` does, and `gh repo delete (gh repo view) --yes`
// does with something unknown in the place of its brackets.
func forEveryShell(text string) string {
	var out []string
	meant := ""
	for _, s := range winStatements("", strings.ReplaceAll(winPlain(text), `\`, "/")) {
		if values := winMeant(s.text); values != nil {
			meant = keep.Named + "=" + quoted(strings.Join(values, ":")) + " "
			continue
		}
		text := strings.ReplaceAll(s.text, `\`, "/")
		parts := winParts(text)
		if whole := text; len(parts) > 1 || strings.ContainsAny(whole, "(){}") {
			for before := ""; whole != before; {
				before, whole = whole, winGroup.ReplaceAllString(whole, `"$$unknown"`)
			}
			parts = append(parts, whole)
		}
		for _, part := range parts {
			part = strings.TrimSpace(winAssigns.ReplaceAllString(part, ""))
			if _, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(part), ""); err == nil {
				out = append(out, meant+part)
			}
		}
	}
	return strings.Join(out, "\n")
}

// winPlain writes PowerShell out for the patterns above: no comments, no backticks (they
// continue a line, or go before a letter that stands for itself), and no quote inside quoted
// text, or an apostrophe in a comment would pair with a later one and hide what is between.
func winPlain(text string) string {
	text = winTyped.Replace(text)
	var out strings.Builder
	for i := 0; i < len(text); i++ {
		c, rest := text[i], text[i:]
		starts := i == 0 || strings.IndexByte(" \t\r\n;|&(){},", text[i-1]) >= 0
		switch {
		case c == '`':
			switch next := strings.TrimPrefix(rest[1:], "\r"); {
			case strings.HasPrefix(next, "\n"):
				out.WriteByte(' ')
				i = len(text) - len(next)
			case next != "":
				i++
				if text[i] != '"' && text[i] != '\'' {
					out.WriteByte(text[i])
				}
			}
		case c == '#' && starts:
			n := strings.IndexByte(rest, '\n')
			if n < 0 {
				return out.String()
			}
			i += n - 1
		case strings.HasPrefix(rest, "<#") && starts && strings.Contains(rest, "#>"):
			out.WriteByte(' ')
			i += strings.Index(rest, "#>") + 1
		case c == '"' || c == '\'':
			inner, n := winQuoted(text, i)
			out.WriteByte(c)
			if n > 0 {
				out.WriteString(inner)
				out.WriteByte(c)
				i += n - 1
			}
		default:
			out.WriteByte(c)
		}
	}
	return out.String()
}

// winQuoted gives the text in the quotes that open at a place, and how long it is with them,
// 0 when they are never closed. The $( ) in a text can hold quotes of its own.
func winQuoted(text string, at int) (inner string, length int) {
	c, rest := text[at:at+1], text[at+1:]
	if at > 0 && text[at-1] == '@' && winHere.MatchString(rest) { // @" to a line that starts with "@
		if n := strings.Index(rest, "\n"+c+"@"); n >= 0 {
			return strings.ReplaceAll(rest[:n], c, ""), n + 3
		}
	}
	var out strings.Builder
	depth := 0
	for i := 0; i < len(rest); i++ {
		switch {
		case rest[i] == c[0] && depth == 0:
			return out.String(), i + 2
		case depth > 0 && (rest[i] == '"' || rest[i] == '\''):
			inner, n := winQuoted(rest, i)
			if n == 0 {
				return "", 0
			}
			out.WriteString(strings.ReplaceAll(inner, c, ""))
			i += n - 1
		case c == `"` && rest[i] == '(' && (depth > 0 || i > 0 && rest[i-1] == '$' && (i < 2 || rest[i-2] != '`')):
			depth++
			out.WriteByte('(')
		case depth > 0 && rest[i] == ')':
			depth--
			out.WriteByte(')')
		case rest[i] == '`' && c == `"` && i+1 < len(rest):
			i++
			if strings.IndexByte("nrt\r\n", rest[i]) >= 0 {
				out.WriteByte(' ')
			} else if rest[i] != '"' {
				out.WriteByte(rest[i])
			}
		default:
			out.WriteByte(rest[i])
		}
	}
	return "", 0
}

// winStatement is one statement, the folder it runs in and the one whose output it is fed.
type winStatement struct {
	cwd, text, piped string
	called           bool // an & stands in front of it
}

// winStatements cuts the text at what separates statements. Quoted text is left whole,
// except a command for another shell, which is cut up as well.
func winStatements(cwd, text string) (out []winStatement) {
	text = winRows(text)
	first, start, piped, called, values := cwd, 0, "", false, winValues{map[string][]string{}, text, map[string]bool{}}
	for i := 0; i < len(text); i++ {
		switch c := text[i]; c {
		case ';', '|', '&', '\n':
			if c == '&' && i > 0 && text[i-1] == '>' { // 2>&1
				continue
			}
			statement := values.in(text[start:i], c == '|')
			start = i + 1
			if c == '\n' && strings.TrimSpace(statement) == "" {
				continue
			}
			out = append(out, winStatement{cwd, statement, piped, called})
			called = c == '&'
			cwd, piped = goes(first, cwd, statement), ""
			if c == '|' {
				piped = statement
			}
		case '"', '\'':
			n := strings.IndexByte(text[i+1:], c)
			if n < 0 {
				continue
			}
			inner := text[i+1 : i+1+n]
			if winHands.MatchString(text[max(start, i-12):i]) || winHanded.MatchString(inner) {
				out = append(out, winStatements(cwd, inner)...)
			}
			i += n + 1
		}
	}
	return append(out, winStatement{cwd, values.in(text[start:], false), piped, called})
}

func namesWhole(text string) bool {
	return slices.ContainsFunc(winWord.FindAllString(text, -1), func(w string) bool {
		return winWhole.MatchString(strings.Trim(w, `"'`))
	})
}

func (d *decider) wholesaleOnWindows() {
	what := "This deletes a drive, Windows itself, a user's folder or the disk file of a virtual machine"
	if !host.Windows {
		what += " on the Windows side. This WSL system is one such file"
	}
	d.refuse(answer{Rule: ruleWindows, Fixed: true}, refused, what+".",
		"If a path came out shorter than you meant, name the folder inside it.", askFirst)
}
