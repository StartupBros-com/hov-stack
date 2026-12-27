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
)

// A session on Windows runs PowerShell, and one in WSL can start it. Windows holds the
// physical disks and the one file a whole WSL system lives in. What a Windows shell is handed
// is read as text, one statement at a time: there is no PowerShell or cmd parser here.

// Windows programs an agent can start by themselves that are judged like a statement.
var winTools = map[string]bool{"diskpart": true, "diskpart.exe": true, "vssadmin": true, "vssadmin.exe": true,
	"wbadmin": true, "wbadmin.exe": true, "wmic": true, "wmic.exe": true, "format.com": true}

var (
	// Where a statement starts, also in the text one shell hands to another (-Command, /c).
	winStart = `(?i)(?:=\s*|(?:^|[{(]|[\s"'][-/]c(?:ommand)?\s)[\s"'(&]*)`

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
	winListed   = regexp.MustCompile(`(?i)\b(?:get-childitem|gci|ls|dir)\s+([^|]*)\|\s*(?:remove-item|ri|rm|del)\b([^;\n]*)`)
	winNarrowed = regexp.MustCompile(`(?i)-(?:fi|inc|exc)`)
	winDiskFile = regexp.MustCompile(`(?i)\.vhdx?$`)
	winOption   = regexp.MustCompile(`(?i)^(?:-(?:c|command|commandwithargs)|/[ckr])$`)
	winDrive    = regexp.MustCompile(`^[A-Za-z]:/[^/]`)
	aDrive      = regexp.MustCompile(`^` + host.Drives + `[a-z](?:/|$)`)
	winStarts   = regexp.MustCompile(`(?i)^(?:~|\$home|\$\{home\}|\$env:(\w+)|%(\w+)%)(?:/|$)`)
	winOpens    = regexp.MustCompile(`^(?:[^"']*[{(]|\s*\$[\w:]+\s*=)\s*`)
	winJoined   = strings.NewReplacer("`\r\n", " ", "`\n", " ", "`", "", `\`, "/")
	winHands    = regexp.MustCompile(`(?i)[-/](?:c|k|command)\s*$`)
	winHanded   = regexp.MustCompile(`(?i)(?:^|\s)[-/](?:c|k|command)\s`)
	winScript   = regexp.MustCompile(`(?i)^-f(?:i(?:le?)?)?$`)
	winValued   = regexp.MustCompile(`(?i)^-(?:ex\w*|ep|w|wi\w*|inputformat|outputformat|of|if|version|v|psconsolefile|configurationname|workingdirectory|wd)$`)
)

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
	text = strings.ReplaceAll(text, `\"`, `"`)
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
	for _, m := range winListed.FindAllStringSubmatch(text, -1) {
		if winRecurse.MatchString(m[2]) && !winNarrowed.MatchString(m[1]) && !winDry.MatchString(m[2]) {
			if namesWhole(m[1]) {
				d.wholesaleOnWindows()
				return
			}
			placed = append(placed, onDrives(run.cwd, m[1])...)
		}
	}
	for _, statement := range winStatements(text) {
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
		if winRecurse.MatchString(rest) {
			placed = append(placed, onDrives(run.cwd, statement[at[1]:])...)
		}
	}
}

// onDrives gives the folders a statement names on a Windows drive as this system sees
// them, D:\old as /mnt/d/old. A path that starts from the folder the command runs in
// counts when that is on a drive.
func onDrives(cwd, text string) (paths []string) {
	for _, w := range winWord.FindAllString(text, -1) {
		w = inWindows(strings.ReplaceAll(strings.Trim(w, `"'`), `\`, "/"))
		w = strings.TrimSuffix(strings.TrimSuffix(w, "/*.*"), "/*")
		switch {
		case winDrive.MatchString(w):
			paths = append(paths, host.Drives+strings.ToLower(w[:1])+strings.TrimRight(w[2:], "/"))
		case w == "" || strings.ContainsAny(w[:1], "-/$%~*") || strings.ContainsAny(w, ":{}[]"):
		case aDrive.MatchString(cwd):
			paths = append(paths, path.Join(cwd, w))
		}
	}
	return paths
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

// forEveryShell gives the statements of a PowerShell command that read the same in Bash:
// `if ($x) { terraform destroy }` has one.
func forEveryShell(text string) string {
	var out []string
	for _, statement := range winStatements(winJoined.Replace(text)) {
		statement = strings.Trim(winOpens.ReplaceAllString(statement, ""), " \t\r})")
		if _, err := syntax.NewParser(syntax.Variant(syntax.LangBash)).Parse(strings.NewReader(statement), ""); err == nil {
			out = append(out, statement)
		}
	}
	return strings.Join(out, "\n")
}

// winStatements cuts the text at what separates statements. Quoted text is left whole,
// except a command for another shell, which is cut up as well.
func winStatements(text string) (out []string) {
	start := 0
	for i := 0; i < len(text); i++ {
		switch c := text[i]; c {
		case ';', '|', '&', '\n':
			out = append(out, text[start:i])
			start = i + 1
		case '"', '\'':
			n := strings.IndexByte(text[i+1:], c)
			if n < 0 {
				continue
			}
			inner := text[i+1 : i+1+n]
			if winHands.MatchString(text[max(start, i-12):i]) || winHanded.MatchString(inner) {
				out = append(out, winStatements(inner)...)
			}
			i += n + 1
		}
	}
	return append(out, text[start:])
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
