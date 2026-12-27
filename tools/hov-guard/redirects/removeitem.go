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

// PowerShell has no PATH a stand-in could be first on: Remove-Item is a part of it. A function
// of that name goes before it, and the scripts a command runs find that function too.
//
//go:embed remove-item.ps1
var removeItem string

var (
	// What can get to Remove-Item: its names, a script, a module, and text that is run.
	winReaches = regexp.MustCompile(`(?i)\b(?:remove-item|ri|rm|rmdir|rd|del|erase|import-module|ipmo|invoke-expression|iex)\b|\.psm?1\b|^\s*[.&]|[;|{(]\s*[.&]\s`)
	winMeans   = regexp.MustCompile(`(?is)^\s*\$env:` + keep.Named + `\s*=\s*(.*)$`)
	// What PowerShell only takes as the first thing in a text.
	winFirst = regexp.MustCompile(`(?i)^\s*(?:using\s|param\s*\(|\[\s*cmdletbinding|(?:dynamicparam|begin|process|end|clean)\s*\{)`)
)

// withRemoveItem is the input of the PowerShell tool with that function in front of the command,
// nil when it is not needed. It goes in where permissions are bypassed and nowhere else: Claude
// Code asks about a command with such a line in it, and there it looks at what a Remove-Item
// names by itself.
func (ev event) withRemoveItem() map[string]any {
	if ev.Mode != "bypassPermissions" || !winReaches.MatchString(ev.Input.Command) || winFirst.MatchString(winPlain(ev.Input.Command)) {
		return nil
	}
	var asked struct {
		Input map[string]any `json:"tool_input"`
	}
	line := removeItemLine()
	if line == "" || json.Unmarshal(ev.raw, &asked) != nil {
		return nil
	}
	asked.Input["command"] = line + ev.Input.Command
	return asked.Input
}

// removeItemLine loads the function, which is in a file beside this program. It is read as text
// because a machine can refuse to run script files.
func removeItemLine() string {
	self, err := os.Executable()
	if err != nil || !host.Windows {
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
	for _, item := range filepath.SplitList(value) {
		d.purpose = append(append(d.purpose, item), onDrives(cwd, `"`+item+`"`)...)
	}
}

func winLiteral(text string) string { return "'" + strings.ReplaceAll(text, "'", "''") + "'" }

// removes judges the folder that Remove-Item was called for.
func (d *decider) removes(run running, folder string) {
	word := `"` + folder + `"` // which no name on Windows can hold
	if winDiskFile.MatchString(folder) || namesWhole(word) {
		d.wholesaleOnWindows()
		return
	}
	if placed := onDrives(run.cwd, word); len(placed) > 0 {
		d.jobs = append(d.jobs, job{unchecked: true, run: func() { d.judge(run, placed) }})
	}
}
