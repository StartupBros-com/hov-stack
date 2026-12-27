package main

import (
	"cmp"
	_ "embed"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Remove-Item is a part of PowerShell, so no program could be first on PATH in its place. A
// function of that name goes before it, and the scripts a command runs find that function too.
//
//go:embed remove-item.ps1
var removeItem string

var (
	// What can get to Remove-Item: its names, a script, a module, and text that is run.
	winReaches = regexp.MustCompile(`(?im)\b(?:remove-item|ri|rm|rmdir|rd|del|erase|import-module|ipmo|invoke-expression|iex)\b|\.psm?1\b|^\s*[.&]|[;|{(]\s*[.&]\s`)
	winMeans   = regexp.MustCompile(`(?is)^\s*\$env:` + keep.Named + `\s*=\s*(.*)$`)
	// What can keep the PATH of this one shell for every later one, as installers do.
	winSaves = regexp.MustCompile(`(?i)\bSetEnvironmentVariable\b|\bsetx\b|\b(?:HKCU|HKEY_CURRENT_USER|HKLM|HKEY_LOCAL_MACHINE)\b`)
	// What PowerShell only takes as the first thing in a text.
	winFirst = regexp.MustCompile(`(?i)^\s*(?:using\s|param\s*\(|\[\s*cmdletbinding|(?:dynamicparam|begin|process|end|clean)\s*\{)`)
)

// unasked is a command of the PowerShell tool that runs without anybody being asked. Only such a
// one can have the stand-ins put in front of it: elsewhere Claude Code asks about a command with
// such a line in it, and looks at what a Remove-Item names by itself.
func (ev event) unasked() bool {
	return host.Windows && ev.Tool == powerShell && ev.Mode == "bypassPermissions"
}

// withStandIns is the input of the tool with that function and the folder of links in front of the
// command, nil when it does not need them. calls says that it runs a script that names a tool, and
// saves that one of its scripts could keep PATH for good, which then has to stay as it is.
func (ev event) withStandIns(calls, saves bool) map[string]any {
	if !ev.unasked() || !calls && !winReaches.MatchString(ev.Input.Command) || winFirst.MatchString(winPlain(ev.Input.Command)) {
		return nil
	}
	var asked struct {
		Input map[string]any `json:"tool_input"`
	}
	line := removeItemLine()
	if line != "" && !saves && !winSaves.MatchString(ev.Input.Command) {
		line = ev.winFront() + line
	}
	if line == "" || json.Unmarshal(ev.raw, &asked) != nil {
		return nil
	}
	asked.Input["command"] = line + ev.Input.Command
	return asked.Input
}

// winFront puts the folder of links first on PATH.
func (ev event) winFront() string {
	folder := sessionFolder(ev.Session)
	if _, err := os.Stat(filepath.Join(folder, links)); folder == "" || err != nil {
		return ""
	}
	return "$env:PATH = " + winLiteral(os.Native(filepath.Join(folder, links))+";") + " + $env:PATH; "
}

// removeItemLine loads the function, which is in a file beside this program. It is read as text
// because a machine can refuse to run script files.
func removeItemLine() string {
	self, err := os.Executable()
	if err != nil {
		return ""
	}
	file := filepath.Join(filepath.Dir(self), "remove-item.ps1")
	text := strings.ReplaceAll(removeItem, "'{program}'", winLiteral(os.Native(self)))
	if now, err := os.ReadFile(file); err != nil || string(now) != text {
		staged := fmt.Sprintf("%s.%d", file, os.Getpid())
		if os.WriteFile(staged, []byte(text), 0o600) != nil || os.Rename(staged, file) != nil {
			return ""
		}
	}
	return "Invoke-Expression ([System.IO.File]::ReadAllText(" + winLiteral(os.Native(file)) + "))\n"
}

// inPowerShell adds how that shell sets the variable a refusal speaks of.
func (a answer) inPowerShell() answer {
	if !a.Fixed && strings.Contains(a.Message, keep.Named+"=") {
		a.Message += "\nIn PowerShell, write this in front of it: $env:" + keep.Named + " = " + winLiteral(cmp.Or(a.Target, "<name>")) + ";"
	}
	return a
}

// winMeant gives what a statement puts in that variable, when it is written out there.
func winMeant(statement string) (values []string) {
	if m := winMeans.FindStringSubmatch(statement); m != nil {
		if texts, ok := winWritten(m[1]); ok {
			for _, text := range winWord.FindAllString(texts, -1) {
				values = append(values, strings.Trim(text, `"'`))
			}
		}
	}
	return values
}

// meantOnWindows takes in a value that variable has in PowerShell.
func (d *decider) meantOnWindows(cwd, value string) {
	items := filepath.SplitList(value)
	if !host.Windows && strings.ContainsAny(value, `\`) { // seen from WSL
		items = strings.Split(value, ";")
	}
	for _, item := range items {
		if strings.ContainsAny(item, "*?") { // it names the folders one by one
			continue
		}
		d.purpose = append(d.purpose, item)
		if strings.ContainsAny(item, `\/`) {
			d.purpose = append(d.purpose, onDrives(cwd, `"`+item+`"`)...)
		}
	}
}

func winLiteral(text string) string { return "'" + strings.ReplaceAll(text, "'", "''") + "'" }

// removes judges the folder that Remove-Item was called for.
func (d *decider) removes(run running, folder string) {
	for _, same := range winSame {
		folder = same.text.ReplaceAllString(folder, same.as)
	}
	word := `"` + folder + `"` // which no name on Windows can hold
	if winDiskFile.MatchString(folder) || namesWhole(word) {
		d.wholesaleOnWindows()
		return
	}
	if placed := onDrives(run.cwd, word); len(placed) > 0 {
		d.jobs = append(d.jobs, job{unchecked: true, run: func() { d.judge(run, placed) }})
	}
}
